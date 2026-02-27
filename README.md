# Python Setup & Configuration Guide

## Prerequisites

- Python 3.9+
- pip
- Dynatrace OAuth Client with

## 1. Create a Dynatrace OAuth Client

https://docs.dynatrace.com/docs/shortlink/oauth#create-an-oauth2-client

Permissions:

- document:documents:read
- document:documents:write
- document:documents:admin

## 2. Create and activate a virtual environment

### macOS / Linux

python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip

### Windows (PowerShell)

py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip

## 3. Install dependencies

pip install -r requirements.txt

## 4. Configuration

### Option 1: Manually edit configuration inside fix-dashboard.py

CONFIG = {
"env_url": os.getenv("DT_ENV_URL", "https://<YOUR-ENV>.apps.dynatrace.com"),
"account_urn": os.getenv("DT_ACCOUNT_URN", "urn:dtaccount:<YOUR-ACCOUNT-URN>"),
"client_id": os.getenv("DT_CLIENT_ID", "<YOUR-CLIENT-ID>"),
"client_secret": os.getenv("DT_CLIENT_SECRET", "<YOUR-CLIENT-SECRET>"),
"output_dir": os.getenv("DT_OUTPUT_DIR", "./dynatrace_fixes"),
"doc_types": ["dashboard", "notebook"],
"page_size": 1000,
"parallel_workers": int(os.getenv("DT_PARALLEL_WORKERS", "10")),
"dry_run": os.getenv("DT_DRY_RUN", "true").lower() == "true",
}

SSO_TOKEN_URL = "https://sso.dynatrace.com/sso/oauth2/token"
DOCUMENT_API = "{env_url}/platform/document/v1/documents"

### Option 2: Set required environment variables

### macOS / Linux

export DT_ENV_URL="https://<YOUR-ENV>.apps.dynatrace.com"
export DT_ACCOUNT_URN="urn:dtaccount:<YOUR-ACCOUNT-URN>"
export DT_CLIENT_ID="<YOUR-CLIENT-ID>"
export DT_CLIENT_SECRET="<YOUR-CLIENT-SECRET>"

# Optional

export DT_OUTPUT_DIR="./dynatrace_fixes"
export DT_PARALLEL_WORKERS="10"
export DT_DRY_RUN="true"

### Windows PowerShell

$env:DT_ENV_URL="https://<YOUR-ENV>.apps.dynatrace.com"
$env:DT_ACCOUNT_URN="urn:dtaccount:<YOUR-ACCOUNT-URN>"
$env:DT_CLIENT_ID="<YOUR-CLIENT-ID>"
$env:DT_CLIENT_SECRET="<YOUR-CLIENT-SECRET>"

# Optional

$env:DT_OUTPUT_DIR=".\dynatrace_fixes"
$env:DT_PARALLEL_WORKERS="10"
$env:DT_DRY_RUN="true"

## 5. Run the script

python fix-dashboard.py

## Notes

- DT_DRY_RUN defaults to true (scan/report only).
- Set DT_DRY_RUN=false to write changes back to Dynatrace.
- Do not commit .venv/, .env, or output directories to source control.
