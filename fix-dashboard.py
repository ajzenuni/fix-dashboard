#!/usr/bin/env python3
"""
Dynatrace Document API - Fix 'interval' in dataMapping.displayedFields
=======================================================================
Fetches all dashboards and notebooks from a Dynatrace environment, identifies
any tiles where "interval" appears in visualizationSettings.dataMapping.displayedFields,
removes the offending key, and saves both the original and fixed versions to disk.

Required OAuth scopes:
  - document:documents:read
  - document:documents:write

Usage:
  python fix_dynatrace_interval.py

  Environment variables (or edit CONFIG below):
    DT_ENV_URL        e.g. https://wkf10640.apps.dynatrace.com
    DT_ACCOUNT_URN    e.g. urn:dtaccount:12a34567-0000-0000-0000-000000000000
    DT_CLIENT_ID      e.g. dt0s02.XXXXXXXXXXXX
    DT_CLIENT_SECRET  e.g. dt0s02.XXXXXXXXXXXX.YYYYYYYY...
"""

import os
import json
import copy
import time
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# ---------------------------------------------------------------------------
# Configuration — edit here or set the matching environment variables
# ---------------------------------------------------------------------------
CONFIG = {
    "env_url":       os.getenv("DT_ENV_URL",       "https://<YOUR-ENV>.apps.dynatrace.com"),
    "account_urn":   os.getenv("DT_ACCOUNT_URN",   "urn:dtaccount:<YOUR-ACCOUNT-URN>"),
    "client_id":     os.getenv("DT_CLIENT_ID",     "<YOUR-CLIENT-ID>"),
    "client_secret": os.getenv("DT_CLIENT_SECRET", "<YOUR-CLIENT-SECRET>"),
    # Where to save originals and fixed copies
    "output_dir":    os.getenv("DT_OUTPUT_DIR",    "./dynatrace_fixes"),
    # Document types to scan  — add/remove as needed
    "doc_types":     ["dashboard", "notebook"],
    # Page size for list API
    "page_size":     1000,
    # Number of parallel workers for fetching document content
    "parallel_workers": int(os.getenv("DT_PARALLEL_WORKERS", "10")),
    # Dry-run: set to True to scan and report without writing back to Dynatrace
    "dry_run":       os.getenv("DT_DRY_RUN", "true").lower() == "true",
}


SSO_TOKEN_URL = "https://sso.dynatrace.com/sso/oauth2/token"
DOCUMENT_API  = "{env_url}/platform/document/v1/documents"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# OAuth helpers
# ---------------------------------------------------------------------------

class TokenManager:
    """Fetches and auto-refreshes an OAuth bearer token."""

    def __init__(self, client_id: str, client_secret: str, account_urn: str):
        self._client_id     = client_id
        self._client_secret = client_secret
        self._account_urn   = account_urn
        self._token: Optional[str] = None
        self._expires_at: float = 0.0
        self._lock = threading.Lock()

    def get_token(self) -> str:
        # Thread-safe: only one thread refreshes at a time
        with self._lock:
            if self._token and time.time() < self._expires_at - 30:
                return self._token
            self._refresh()
            return self._token  # type: ignore[return-value]

    def _refresh(self) -> None:
        log.info("Requesting new OAuth token …")
        resp = requests.post(
            SSO_TOKEN_URL,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type":    "client_credentials",
                "client_id":     self._client_id,
                "client_secret": self._client_secret,
                "resource":      self._account_urn,
                "scope":         "document:documents:read document:documents:write document:documents:admin",
            },
            timeout=15,
        )
        if not resp.ok:
            raise RuntimeError(
                f"OAuth token request failed [{resp.status_code}]: {resp.text}"
            )
        data = resp.json()
        self._token      = data["access_token"]
        self._expires_at = time.time() + int(data.get("expires_in", 300))
        log.info("Token acquired (expires in %ds)", data.get("expires_in", 300))


# ---------------------------------------------------------------------------
# Document API helpers
# ---------------------------------------------------------------------------

def list_documents(token_mgr: TokenManager, env_url: str, doc_types: list[str], page_size: int):
    """Generator that yields all document metadata objects for the given types."""
    url          = DOCUMENT_API.format(env_url=env_url)
    next_key     = None
    total_seen   = 0
    seen_ids:  set[str] = set()   # dedup guard
    seen_keys: set[str] = set()   # page-key loop guard
    page_num     = 0

    while True:
        params: dict = {
            "filter":       "type in (" + ", ".join(f"'{t}'" for t in doc_types) + ")",
            "page-size":    page_size,
            "admin-access": "true",
        }
        if next_key:
            params["page-key"] = next_key

        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token_mgr.get_token()}"},
            params=params,
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(
                f"Failed to list documents [{resp.status_code}]: {resp.text}"
            )

        payload   = resp.json()
        docs      = payload.get("documents", [])
        page_num += 1

        # Filter to only documents we haven't seen before
        new_docs = [d for d in docs if d.get("id") not in seen_ids]
        total_seen += len(new_docs)

        log.info("  → page %d: %d document(s) returned, %d new (total unique: %d)",
                 page_num, len(docs), len(new_docs), total_seen)

        if len(new_docs) < len(docs):
            log.warning("  → page %d: skipped %d duplicate(s) — API may be looping",
                         page_num, len(docs) - len(new_docs))

        for doc in new_docs:
            doc_id   = doc.get("id", "unknown")
            doc_name = doc.get("name", "unnamed")
            seen_ids.add(doc_id)
            log.info("    [LIST] id=%-40s  name=%s", doc_id, doc_name)
            yield doc

        # Stop if no new documents were returned — pagination is exhausted or looping
        if not new_docs:
            log.warning("  → no new documents on page %d — stopping pagination", page_num)
            break

        next_key = payload.get("nextPageKey")
        if not next_key:
            log.info("  → no nextPageKey — pagination complete")
            break

        # Stop if we've seen this page key before (infinite loop guard)
        if next_key in seen_keys:
            log.warning("  → nextPageKey %r already seen — stopping to avoid infinite loop",
                        next_key)
            break
        seen_keys.add(next_key)
        log.info("  → fetching next page …")

    log.info("  → fetched %d unique document(s) total", total_seen)


def get_document_content_with_version(
    token_mgr: TokenManager, env_url: str, doc_id: str
) -> tuple[dict, int]:
    """
    Fetch dashboard/notebook content and its optimistic-locking version.

    Uses two dedicated endpoints to avoid multipart parsing ambiguity:
      GET /documents/{id}/content  -> raw dashboard JSON (tiles, variables, etc.)
      GET /documents/{id}          -> metadata envelope containing the version number

    The previous approach of parsing the multipart response was returning the
    metadata envelope (first JSON part) instead of the dashboard content (second
    part), which meant tiles was always empty and nothing was ever scanned.
    """
    base_url = DOCUMENT_API.format(env_url=env_url)
    auth     = {"Authorization": f"Bearer {token_mgr.get_token()}"}

    # ── Step 1: fetch the dashboard content directly ─────────────────────────
    content_resp = requests.get(
        f"{base_url}/{doc_id}/content",
        headers={**auth, "Accept": "application/json"},
        timeout=30,
    )
    if not content_resp.ok:
        raise RuntimeError(
            f"Failed to fetch content for {doc_id} "
            f"[{content_resp.status_code}]: {content_resp.text}"
        )
    content = content_resp.json()

    # ── Step 2: fetch metadata to get the optimistic-locking version ─────────
    meta_resp = requests.get(
        f"{base_url}/{doc_id}",
        headers={**auth, "Accept": "application/json"},
        timeout=30,
    )
    version = 0
    if meta_resp.ok:
        # Version may come back as an ETag header or in the JSON body
        version_header = (
            meta_resp.headers.get("ETag")
            or meta_resp.headers.get("X-Document-Version")
        )
        try:
            version = int(version_header.strip('"')) if version_header else 0
        except (ValueError, AttributeError):
            pass
        if version == 0:
            try:
                version = int(meta_resp.json().get("version", 0))
            except (ValueError, TypeError):
                pass

    return content


def update_document(
    token_mgr: TokenManager,
    env_url:   str,
    doc_id:    str,
    content:   dict,
    version:   int,
) -> None:
    """
    PUT the fixed document back to Dynatrace.

    Matches the working curl:
      PUT /documents/{id}/content
        ?optimistic-locking-version={version}
        &admin-access=true
      Content-Type: multipart/form-data  (set automatically by requests)
      -F 'content=@file.json;type=application/json'

    Note: do NOT set Content-Type manually — requests must set it so the
    multipart boundary is included correctly.
    """
    url = f"{DOCUMENT_API.format(env_url=env_url)}/{doc_id}/content"
    params = {
        "optimistic-locking-version": version,
        "admin-access":               "true",
    }
    # Include a filename to match curl's -F 'content=@file.json;type=application/json'
    # The API requires the part to have a filename — (None, ...) omits it and causes a 400
    multipart = {
        "content": ("content.json", json.dumps(content), "application/json"),
    }
    resp = requests.put(
        url,
        headers={"Authorization": f"Bearer {token_mgr.get_token()}"},
        params=params,
        files=multipart,
        timeout=30,
    )
    if not resp.ok:
        raise RuntimeError(
            f"Failed to update document {doc_id} [{resp.status_code}]: {resp.text}"
        )




# ---------------------------------------------------------------------------
# Core fix logic
# ---------------------------------------------------------------------------

def _remove_interval_from_viz_settings(viz_settings: dict) -> bool:
    """
    Mutates viz_settings in-place, removing 'interval' from
    dataMapping.displayedFields if present. Returns True if changed.
    """
    data_mapping = viz_settings.get("dataMapping", {})
    displayed    = data_mapping.get("displayedFields")
    if isinstance(displayed, list) and "interval" in displayed:
        data_mapping["displayedFields"] = [f for f in displayed if f != "interval"]
        return True
    return False


def find_and_remove_interval(content: dict, doc_type: str) -> tuple[bool, dict, list[str]]:
    """
    Scan *content* for any dataMapping.displayedFields containing "interval"
    and remove it. Handles the different structures of dashboards and notebooks.

    Dashboard structure:
      content.tiles                        <- dict keyed by tile ID
        .<tile_id>.visualizationSettings.dataMapping.displayedFields

    Notebook structure:
      content.sections                     <- list
        [i].state.visualizationSettings.dataMapping.displayedFields

    Returns: (was_modified, fixed_copy, list_of_location_ids_that_were_fixed)
    """
    fixed   = copy.deepcopy(content)
    changed = False
    touched: list[str] = []

    if doc_type == "dashboard":
        tiles = fixed.get("tiles", {})
        if not isinstance(tiles, dict):
            log.warning("    Dashboard has no 'tiles' dict — skipping")
            return False, fixed, []

        for tile_id, tile in tiles.items():
            viz_settings = tile.get("visualizationSettings", {})
            if _remove_interval_from_viz_settings(viz_settings):
                changed = True
                touched.append(f"tile:{tile_id}")

    elif doc_type == "notebook":
        sections = fixed.get("sections", [])
        if not isinstance(sections, list):
            log.warning("    Notebook has no 'sections' list — skipping")
            return False, fixed, []

        for i, section in enumerate(sections):
            section_id   = section.get("id", str(i))
            viz_settings = section.get("state", {}).get("visualizationSettings", {})
            if _remove_interval_from_viz_settings(viz_settings):
                changed = True
                touched.append(f"section:{section_id}")

    else:
        log.warning("    Unknown doc_type '%s' — skipping", doc_type)

    return changed, fixed, touched



# ---------------------------------------------------------------------------
# File persistence
# ---------------------------------------------------------------------------

def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("    Saved → %s", path)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    cfg        = CONFIG
    output_dir = Path(cfg["output_dir"])
    dry_run    = cfg["dry_run"]
    timestamp  = datetime.now().strftime("%Y%m%d_%H%M%S")

    if dry_run:
        log.warning("*** DRY-RUN MODE — no changes will be written to Dynatrace ***")

    token_mgr = TokenManager(
        client_id=cfg["client_id"],
        client_secret=cfg["client_secret"],
        account_urn=cfg["account_urn"],
    )

    flagged_summary: list[dict] = []

    log.info("=" * 60)
    log.info("Scanning types: %s", cfg["doc_types"])
    log.info("=" * 60)
    print(f"Bearer {token_mgr.get_token()}")
    # return
    # ── Collect full document list first, then fan-out in parallel ───────────
    log.info("Fetching document list from %s (page-size=%d, admin-access=true) …",
             cfg["env_url"], cfg["page_size"])
    all_meta = list(
        list_documents(token_mgr, cfg["env_url"], cfg["doc_types"], cfg["page_size"])
    )
    doc_count = len(all_meta)
    log.info("Queuing %d document(s) across %d worker(s) …",
             doc_count, cfg["parallel_workers"])

    # Counter shared across threads for progress numbering
    counter      = {"n": 0}
    counter_lock = threading.Lock()

    def process_document(meta: dict) -> dict | None:
        """
        Worker function: fetch → scan → (optionally) fix one document.
        Returns a flagged-summary dict if the document needed fixing, else None.
        """
        doc_id   = meta["id"]
        doc_name = meta.get("name", doc_id)
        doc_type = meta.get("type", "unknown")
        version = meta["version"]
        with counter_lock:
            counter["n"] += 1
            index = counter["n"]

        log.info("  [%d/%d] Querying %-45s  id=%s",
                 index, doc_count, doc_name, doc_id)

        # ── Fetch ────────────────────────────────────────────────────────
        try:
            t_start          = time.time()
            content= get_document_content_with_version(
                token_mgr, cfg["env_url"], doc_id
            )
            elapsed = time.time() - t_start
            log.info("          [%d] └─ received in %.2fs  (version=%s)",
                     index, elapsed, version or "n/a")
        except Exception as exc:
            log.warning("  [SKIP]  %s (%s) — could not fetch content: %s",
                        doc_name, doc_id, exc)
            return None

        # ── Scan ─────────────────────────────────────────────────────────
        tile_count = len(content.get("tiles", {}))
        log.info("          [%d] └─ scanning %d tile(s) …", index, tile_count)
        changed, fixed_content, touched_tiles = find_and_remove_interval(content, doc_type)

        if not changed:
            log.info("          [%d] └─ [OK] no 'interval' found", index)
            return None

        # ── Flag ─────────────────────────────────────────────────────────
        log.warning("  [FLAG]  [%d] %-46s  id=%s  tiles=%s",
                    index, doc_name, doc_id, touched_tiles)

        safe_name = "".join(
            c if c.isalnum() or c in "-_" else "_" for c in doc_name
        )
        prefix        = f"{timestamp}_{doc_type}_{safe_name}_{doc_id[:8]}"
        original_path = output_dir / "originals" / f"{prefix}_ORIGINAL.json"
        fixed_path    = output_dir / "fixed"     / f"{prefix}_FIXED.json"

        save_json(original_path, content)
        save_json(fixed_path,    fixed_content)

        result = {
            "id":            doc_id,
            "name":          doc_name,
            "type":          doc_type,
            "version":       version,
            "tiles_fixed":   touched_tiles,
            "original_file": str(original_path),
            "fixed_file":    str(fixed_path),
            "applied":       False,
        }

        # ── Fix (write-back) ─────────────────────────────────────────────
        if not dry_run:
            try:
                update_document(
                    token_mgr=token_mgr,
                    env_url=cfg["env_url"],
                    doc_id=doc_id,
                    content=fixed_content,
                    version=version,
                )
                log.info("          [%d] └─ [UPDATED] fix written back to Dynatrace", index)
                result["applied"] = True
            except Exception as exc:
                log.error("          [%d] └─ [ERROR] failed to write fix: %s", index, exc)
        else:
            log.info("          [%d] └─ [DRY-RUN] skipping PUT, fix saved locally only",
                     index)

        return result

    # ── Fan-out ───────────────────────────────────────────────────────────
    with ThreadPoolExecutor(max_workers=cfg["parallel_workers"]) as pool:
        futures = {pool.submit(process_document, m): m for m in all_meta}
        for future in as_completed(futures):
            try:
                result = future.result()
                if result:
                    flagged_summary.append(result)
            except Exception as exc:
                meta = futures[future]
                log.error("  [UNHANDLED] %s (%s): %s",
                          meta.get("name", "?"), meta.get("id", "?"), exc)

    log.info("-" * 60)
    log.info("Finished scanning %d document(s)", doc_count)

    # --- Summary report ---
    log.info("")
    log.info("=" * 60)
    log.info("SUMMARY")
    log.info("=" * 60)

    if not flagged_summary:
        log.info("No documents with 'interval' in dataMapping.displayedFields found.")
    else:
        log.info("Flagged %d document(s):", len(flagged_summary))
        for item in flagged_summary:
            status = "APPLIED" if item["applied"] else "DRY-RUN"
            log.info(
                "  [%s] %s (%s)  tiles=%s",
                status, item["name"], item["id"], item["tiles_fixed"],
            )

        report_path = output_dir / f"{timestamp}_report.json"
        save_json(report_path, {"timestamp": timestamp, "results": flagged_summary})
        log.info("")
        log.info("Full report saved to: %s", report_path)

    log.info("Done.")


if __name__ == "__main__":
    main()