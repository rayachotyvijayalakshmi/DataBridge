# DataBridge — Render Production Deployment Guide (Persistent SQLite)

This guide explains how to deploy **DataBridge** on [Render](https://render.com) as a persistent Python Web Service backed by SQLite WAL on a Render Persistent Disk (`/var/data`), while keeping repository source code and SnackSphere synthetic sample datasets inside the application bundle.

---

## 1. Storage Architecture on Render

| Artifact | Location on Render | Lifecycle |
|---|---|---|
| Application source code | `/opt/render/project/src/` | Ephemeral repo checkout on deploy |
| Synthetic sample datasets (`data/sample_datasets/`, `expected_issues.json`) | `/opt/render/project/src/data/` | Read-only repo assets (NOT stored on `/var/data`) |
| Production SQLite database (`DATABRIDGE_DB_PATH`) | `/var/data/databridge.db` | **Persistent disk (`/var/data`)** |
| Immutable uploaded files (`DATABRIDGE_UPLOADS_DIR`) | `/var/data/raw_uploads` | **Persistent disk (`/var/data`)** |
| Structured rotating logs (`DATABRIDGE_LOGS_DIR`) | `/var/data/logs` | **Persistent disk (`/var/data`)** |
| WAL-safe SQLite backups (`DATABRIDGE_BACKUPS_DIR`) | `/var/data/backups` | **Persistent disk (`/var/data`)** |
| Optional isolated demo DB (only if `DATABRIDGE_ENABLE_DEMO_WORKSPACE=true`) | `/var/data/demo_workspace` | **Persistent disk (`/var/data`)** |

Locally on Windows, omitting the `DATABRIDGE_*` path environment variables preserves standard workspace paths (`data/databridge.db`, `data/raw_uploads`, `logs`, `data/backups`).

---

## 2. Persistent Disk Configuration (Required)

Because Render's root container filesystem resets on every deploy/restart, SQLite requires a paid Render Web Service tier (e.g. **Starter** or above) that supports Persistent Disks:
1. Open your Render Web Service -> **Disks** -> **Add Disk**.
2. **Name:** `databridge-data`
3. **Mount Path:** `/var/data`
4. **Size:** `1 GB` minimum (scale up if uploading large CSV/XLSX datasets or retaining many backups).

> **Important:** Render mounts `/var/data` at **runtime**, not during the build phase. Never execute `python -m scripts.init_db` in the Build Command.

---

## 3. Build & Start Commands

- **Runtime:** Python (`3.14.6` tested; pinned via `PYTHON_VERSION=3.14.6` or [render.yaml](file:///d:/DataBridge/render.yaml))
- **Build Command:**
  ```bash
  pip install --upgrade pip && pip install -r requirements.txt
  ```
- **Start Command:**
  ```bash
  python -m scripts.init_db && python -m scripts.serve --address 0.0.0.0 --port $PORT
  ```
- **Health Check Path:** `/healthz`

### Idempotent Boot Behavior
On **first boot** with an empty `/var/data`:
1. `python -m scripts.init_db` creates `/var/data/databridge.db`, applies all 34 SQLite tables and indexes, and seeds the 4 RBAC accounts (`admin`, `steward`, `analyst`, `viewer`) from environment variables.
2. `python -m scripts.serve --address 0.0.0.0 --port $PORT` starts Streamlit behind ASGI middleware serving `/healthz` and `/?healthz=1` (`HTTP 200` JSON when database integrity checks pass; `HTTP 503` otherwise).

On **subsequent restarts/redeploys**:
- `scripts.init_db` detects existing users and runs idempotent schema migrations **without** resetting or overwriting existing user passwords, datasets, governance history, or backups.

---

## 4. Required Environment Variables

Set these in the Render Dashboard (**Environment** tab). Never commit passwords to Git.

| Variable | Recommended Value | Notes |
|---|---|---|
| `PYTHON_VERSION` | `3.14.6` | Matches verified Python version |
| `DATABRIDGE_ENV` | `production` | Enforces production checks (disallows `DEBUG` logs) |
| `DATABRIDGE_DB_PATH` | `/var/data/databridge.db` | Persistent SQLite database path |
| `DATABRIDGE_UPLOADS_DIR` | `/var/data/raw_uploads` | Immutable upload storage on persistent disk |
| `DATABRIDGE_LOGS_DIR` | `/var/data/logs` | Rotating `databridge.log` & `databridge_errors.log` |
| `DATABRIDGE_BACKUPS_DIR` | `/var/data/backups` | Timestamped SQLite backup storage |
| `DATABRIDGE_LOG_LEVEL` | `INFO` | `INFO`, `WARNING`, `ERROR`, or `CRITICAL` |
| `DATABRIDGE_ENABLE_DEMO_WORKSPACE` | `false` | Keep `false` in production (or `true` for demo showcase) |
| `DATABRIDGE_ENABLE_SCHEDULER` | `false` | Enable only if using scheduled task triggers |
| `DATABRIDGE_EXTERNAL_ALERTS_ENABLED` | `false` | Disabled by default |
| `DATABRIDGE_ADMIN_PASSWORD` | *(Secret — >=12 chars, upper/lower/digit)* | Required on first DB initialization only |
| `DATABRIDGE_STEWARD_PASSWORD` | *(Secret — >=12 chars, upper/lower/digit)* | Required on first DB initialization only |
| `DATABRIDGE_ANALYST_PASSWORD` | *(Secret — >=12 chars, upper/lower/digit)* | Required on first DB initialization only |
| `DATABRIDGE_VIEWER_PASSWORD` | *(Secret — >=12 chars, upper/lower/digit)* | Required on first DB initialization only |

You can also deploy directly using the included [render.yaml](file:///d:/DataBridge/render.yaml) Render Blueprint.

---

## 5. Operational Maintenance on Render
- **Create Backup:** Use **14. Operations & System Health -> Backup & Recovery** (Admin) or run `python -m scripts.run_ops_task --task database_backup --trigger Manual` in the Render Shell. Backups are saved under `/var/data/backups`.
- **Rotate Account Passwords:** Run `python -m scripts.manage_users --rotate-interactive` in Render Shell without deleting existing accounts or audit history.
- **SQLite Concurrency Note:** Render Disks attach to a single instance (`1` replica). Keep Render Web Service scaling at a single instance when running SQLite.
