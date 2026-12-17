# DataBridge — Enterprise Data Quality, Discovery & Migration Readiness Platform

DataBridge is a modular Python + SQLite + Streamlit platform for **Master Data Management (MDM)**, **Data Governance**, **5-Dimension Data Quality Validation**, **Relationship Discovery**, **Migration Readiness Assessment**, **Advanced Analytics**, **Operational Monitoring**, and **Migration Planning & Dry-Run Simulation**.

> **Disclaimer:** Synthetic sample datasets represent **SnackSphere Foods**, a fictional multinational food manufacturer created solely for demonstration. DataBridge is not an official Mondelez product and does not connect to or access any confidential corporate or live ERP systems.

---

## Problem Statement
Large multi-department enterprises manage product, supplier, ingredient, plant, customer, and sales extracts across disconnected CSV and Excel files. Without automated discovery and governance controls, duplicate identifiers, inconsistent formats, missing attributes, orphan foreign keys, and unclear ownership stall ERP/MDM migrations and cause costly post-cutover defects.

DataBridge centralizes ingestion, profiling, classification, quality scoring, relationship verification, readiness gating, and non-destructive migration dry runs inside one governed workflow where **AI suggests and humans make final governance decisions**.

---

## Key Capabilities & All 14 Modules

1. **Overview Dashboard:** Real-data KPIs, health & migration distributions, attention queue, recent activity feed, and isolated demo workspace launcher.
2. **Dataset Explorer:** CSV/XLSX/XLS multi-file upload, Excel sheet selection, pre-ingestion preview, immutable SHA-256 raw storage, and versioned upload protection.
3. **Data Profiling:** Column statistics, semantic type detection, Boolean vs. multi-class flag inspection, business key suggestions, and editable privacy-safe Data Dictionaries.
4. **Classification:** 6-category rule engine (`Master Data`, `Transactional Data`, `Reference Data`, `Relational / Mapping Data`, `Historical / Archival Data`, `Configuration / Operational Data`) with calibrated confidence and Admin/Steward Confirm / Override / Reject governance.
5. **Data Quality:** 5-dimension evaluation (`Completeness`, `Uniqueness`, `Validity`, `Consistency`, `Referential Integrity`) with union failing-row formulas and explicit `Not Assessed` handling.
6. **Issue Explorer:** Severity/dimension filtering, read-only affected source row previews, remediation hints, and auditable review history (never artificially inflates file scores).
7. **Metadata Catalogue:** Dataset and column governance, completeness scoring, version inheritance tracking, and version diffs.
8. **Relationships:** Single and composite-key discovery and RI validation keeping Discovery Confidence % separate from Referential Integrity %, plus Plotly topology charts.
9. **Migration Readiness:** Blocker vs. warning separation, evidence traces, and prioritized remediation recommendations.
10. **Migration Workbench:** Target ERP schema definitions, versioned column mappings, 12 reversible transformations with before/after previews, reproducible dry-run simulations, exception explorer, simulation-only reconciliation, batch approvals, and traceable CSV ZIP / XLSX / JSON exports (rejected rows strictly isolated).
11. **Reports:** CSV, Excel (`.xlsx`), and PDF reporting across quality, metadata, relationships, and migration readiness.
12. **Advanced Analytics:** Cross-version quality trends, statistical/drift anomalies, exact/composite/fuzzy duplicate clustering, relationship impact, and 0–100 risk prioritization.
13. **Settings:** Admin scoring weight/threshold configuration and RBAC user directory (`password_hash` scrubbed).
14. **Operations & System Health:** WAL-safe SQLite backups, confirmed restores with pre-restore safety snapshots, health monitoring, structured redacting logs, and controlled task automation.

---

## Technology Stack
- **Language & Runtime:** Python `3.14` (`3.14.6` verified)
- **Frontend & Visualization:** Streamlit `1.59+`, Plotly
- **Data Processing & Analytics:** Pandas `3.0+`, NumPy, scikit-learn
- **File I/O & Reporting:** OpenPyXL (`.xlsx`), `xlrd` (`.xls`), `fpdf2` (`.pdf`)
- **Database:** SQLite (WAL mode + `PRAGMA foreign_keys = ON`)
- **Testing:** `pytest` + `streamlit.testing.v1.AppTest`

---

## Architecture Overview
DataBridge enforces strict separation across 4 layers ([docs/ARCHITECTURE.md](file:///d:/DataBridge/docs/ARCHITECTURE.md)):
- **`core/`** — settings, security/PBKDF2/RBAC, redacting logging, custom exceptions.
- **`db/`** — SQLite connection management, 34-table schema ([db/schema.sql](file:///d:/DataBridge/db/schema.sql)), idempotent migrations, parameterized repositories.
- **`engines/`** — pure, DB-independent profiling, classification, quality, metadata, relationship, readiness, analytics, mapping, transformation, and simulation engines.
- **`services/`** — RBAC-enforced transaction orchestration, audit trails, export builders, and WAL-safe backup/monitoring.
- **`app/`** — 14-page Streamlit enterprise UI.

---

## Application Screenshots
Live interactive browser screenshot capture could not run on this verification host because Chrome remote debugging (`DevToolsActivePort`) was unavailable. No fabricated or mocked screenshots are included. Visual layout, 14-page navigation, 5 Migration Workbench tabs, and RBAC UI states were verified via live `scripts.serve` HTTP probes and interactive Streamlit `AppTest` click-through suites.

---

## Installation & Running

```powershell
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure initial setup passwords (>=12 chars with upper, lower, digit)
$env:DATABRIDGE_ADMIN_PASSWORD   = "<StrongUniqueAdminPass1>"
$env:DATABRIDGE_STEWARD_PASSWORD = "<StrongUniqueStewardPass1>"
$env:DATABRIDGE_ANALYST_PASSWORD = "<StrongUniqueAnalystPass1>"
$env:DATABRIDGE_VIEWER_PASSWORD  = "<StrongUniqueViewerPass1>"

# 3. Initialize SQLite database (idempotent on existing DBs)
python -m scripts.init_db

# 4. Run DataBridge
python -m streamlit run app/main.py
# Or run with HTTP JSON /healthz and /?healthz=1 endpoints:
python -m scripts.serve
```

Full setup instructions: [docs/INSTALLATION.md](file:///d:/DataBridge/docs/INSTALLATION.md)

---

## Sample Datasets & End-to-End Demo
The 11 synthetic SnackSphere Foods datasets in `data/sample_datasets/` (verified against `data/expected_issues.json`) cover suppliers (`v1` & remediated `v2`), products, ingredients, plants, product categories, supplier/product ingredient mappings, customers, sales transactions, and production batches.

See the 14-step demonstration walkthrough in [docs/USER_GUIDE.md](file:///d:/DataBridge/docs/USER_GUIDE.md).

---

## Verification & Testing

```powershell
# Full Stage 0–10 automated test suite
python -m pytest -v

# All 11 SnackSphere synthetic datasets benchmark
python -m scripts.verify_sample_suite

# Operational healthcheck CLI (JSON status + DB integrity)
python -m scripts.healthcheck
```

---

## Documentation Index
- [Architecture](file:///d:/DataBridge/docs/ARCHITECTURE.md)
- [User & 14-Step Demo Guide](file:///d:/DataBridge/docs/USER_GUIDE.md)
- [Installation Guide](file:///d:/DataBridge/docs/INSTALLATION.md)
- [Render Deployment Guide (Persistent SQLite)](file:///d:/DataBridge/docs/RENDER_DEPLOYMENT.md)
- [Database Schema Reference](file:///d:/DataBridge/docs/DATABASE_SCHEMA.md)
- [Security Architecture](file:///d:/DataBridge/docs/SECURITY.md)
- [Testing Guide](file:///d:/DataBridge/docs/TESTING.md)
- [Known Limitations](file:///d:/DataBridge/docs/PROJECT_LIMITATIONS.md)
- Stage Notes: [Stage 4](file:///d:/DataBridge/docs/STAGE_4_QUALITY_ENGINE.md), [Stage 5](file:///d:/DataBridge/docs/STAGE_5_METADATA_RELATIONSHIP_GOVERNANCE.md), [Stage 6](file:///d:/DataBridge/docs/STAGE_6_UI_DOCUMENTATION.md), [Stage 7](file:///d:/DataBridge/docs/STAGE_7_ADVANCED_ANALYTICS.md), [Stage 8](file:///d:/DataBridge/docs/STAGE_8_PRODUCTION_READINESS.md), [Stage 9](file:///d:/DataBridge/docs/STAGE_9_MIGRATION_WORKBENCH.md)

---

## Limitations
- **Streamlit Community Cloud Ephemeral Storage:** On Streamlit Community Cloud, `app/main.py` safely auto-initializes the SQLite database and RBAC accounts from `st.secrets` on boot, but Streamlit Cloud's container filesystem is ephemeral — uploaded files, logs, and SQLite records reset on app sleep, restart, or redeploy. Use Render with a `/var/data` Persistent Disk ([docs/RENDER_DEPLOYMENT.md](file:///d:/DataBridge/docs/RENDER_DEPLOYMENT.md)) for persistent SQLite hosting.
- Stage 9 migration simulations and reconciliation are **simulation-only** (`simulation_only: True`); no live ERP/MDM write connectors exist.
- Docker Engine was unavailable on the verification host, so containerized runtime behavior in `Dockerfile`/`docker-compose.yml` remains unverified locally.
- See [docs/PROJECT_LIMITATIONS.md](file:///d:/DataBridge/docs/PROJECT_LIMITATIONS.md) for the complete list.
