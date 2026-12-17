# DataBridge Installation Guide

## 1. Prerequisites
- **OS:** Windows 10/11 (tested locally on Windows with Python `3.14.6`) or Linux container (`python:3.14-slim`).
- **Python:** `3.14.x` (verified on `3.14.6`).
- **Optional:** Docker Engine + Docker Compose for local containerized deployment (not required for local Python execution).

---

## 2. Local Setup & Dependency Installation

```powershell
# 1. Clone or open the workspace
cd D:\DataBridge

# 2. Install pinned production & test dependencies
pip install -r requirements.txt
```

Core dependencies from [requirements.txt](file:///d:/DataBridge/requirements.txt):
- `pandas>=3.0.0,<4.0.0`
- `numpy>=2.0.0,<3.0.0`
- `streamlit>=1.50.0,<2.0.0`
- `plotly>=6.0.0,<8.0.0`
- `openpyxl>=3.1.5,<4.0.0`
- `xlrd>=2.0.1,<3.0.0`
- `scikit-learn>=1.8.0,<2.0.0`
- `fpdf2>=2.8.0,<3.0.0`
- `pytest>=8.0.0,<10.0.0`

---

## 3. Environment Configuration

Copy `.env.example` to `.env` or export environment variables in your shell:

```powershell
copy .env.example .env
```

Key environment variables ([core/settings.py](file:///d:/DataBridge/core/settings.py)):
- `DATABRIDGE_ENV`: `development` | `testing` | `production`
- `DATABRIDGE_DB_PATH`: SQLite path (defaults to `data/databridge.db`)
- `DATABRIDGE_UPLOADS_DIR`: Immutable upload folder (defaults to `data/raw_uploads`)
- `DATABRIDGE_BACKUPS_DIR`: Backup snapshot folder (defaults to `data/backups`)
- `DATABRIDGE_LOGS_DIR`: Rotating application/error log folder (defaults to `logs`)
- `DATABRIDGE_ENABLE_DEMO_WORKSPACE`: `true` in dev, `false` in strict production
- `DATABRIDGE_SESSION_TIMEOUT_MINUTES`: Inactivity logout limit (`480` default)

---

## 4. Database Initialization & Credential Setup

DataBridge does **not** ship hardcoded default passwords. Before first initialization, export strong setup passwords (`>= 12` characters with uppercase, lowercase, and numeric characters):

```powershell
$env:DATABRIDGE_ADMIN_PASSWORD   = "<StrongAdminPass1>"
$env:DATABRIDGE_STEWARD_PASSWORD = "<StrongStewardPass1>"
$env:DATABRIDGE_ANALYST_PASSWORD = "<StrongAnalystPass1>"
$env:DATABRIDGE_VIEWER_PASSWORD  = "<StrongViewerPass1>"

python -m scripts.init_db
```

Re-running `python -m scripts.init_db` on an existing database is idempotent: it applies schema migrations safely without requiring env passwords or overwriting existing accounts/records.

To rotate passwords later without deleting audit or governance history:

```powershell
python -m scripts.manage_users --rotate-interactive
```

---

## 5. Launching DataBridge

- **Standard local Streamlit launch:**
  ```powershell
  python -m streamlit run app/main.py
  ```
- **Launcher with HTTP JSON `/healthz` and `/?healthz=1` endpoints (port 8501):**
  ```powershell
  python -m scripts.serve
  ```

---

## 6. Streamlit Community Cloud Deployment Notes (Ephemeral SQLite)

When deploying directly via `streamlit run app/main.py` on **Streamlit Community Cloud**:
1. Add the four required initial RBAC password keys in **App Settings -> Secrets** (TOML):
   ```toml
   DATABRIDGE_ADMIN_PASSWORD   = "<StrongAdminPass1>"
   DATABRIDGE_STEWARD_PASSWORD = "<StrongStewardPass1>"
   DATABRIDGE_ANALYST_PASSWORD = "<StrongAnalystPass1>"
   DATABRIDGE_VIEWER_PASSWORD  = "<StrongViewerPass1>"
   ```
2. On first startup, `app/main.py` automatically runs `init_database()` using those Streamlit Secrets if the SQLite schema or `users` table does not exist yet (and skips account creation on subsequent runs so existing accounts are never reset or overwritten).

> **Important Ephemeral Storage Limitation:** Streamlit Community Cloud containers do **not** provide persistent disk storage. Any uploaded files, backups, logs, or SQLite records created during a session on Streamlit Community Cloud are ephemeral and will be wiped when the app container sleeps, restarts, or redeploys. For persistent SQLite storage across restarts, deploy with a mounted persistent disk (for example, Render `/var/data` as documented in [docs/RENDER_DEPLOYMENT.md](file:///d:/DataBridge/docs/RENDER_DEPLOYMENT.md)).

---

## 7. Containerized Configuration (Unverified on Host Without Docker Engine)
[Dockerfile](file:///d:/DataBridge/Dockerfile) and [docker-compose.yml](file:///d:/DataBridge/docker-compose.yml) define a non-root `python:3.14-slim` container mounting `./data` and `./logs` with `HEALTHCHECK` calling `python -m scripts.healthcheck`. Note: Docker Engine was not installed on the verification host, so container build/startup remains unverified at runtime.
