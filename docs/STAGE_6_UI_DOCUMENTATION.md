# Stage 6 Documentation: Streamlit Application & Visualization Architecture

**Project:** DataBridge — Enterprise Data Quality, Discovery & Migration Readiness Platform  
**Demo Context:** SnackSphere Foods (fictional demonstration organization; not affiliated with Mondelez International)

---

## 1. Architecture Overview

Stage 6 implements the modular Streamlit SaaS frontend while strictly preserving backend separation of concerns:

```
app/
├── main.py                      # Auth gate, workspace switcher, sidebar navigation, router
├── theme.py                     # Enterprise light CSS tokens and status badge palette
├── components/
│   ├── ui_elements.py           # KPI cards, status badges, tables, empty states, confirmations
│   └── charts.py                # Plotly visualizations (distributions, quality bars, graph)
└── pages_impl/
    ├── overview.py              # 1. Overview Dashboard
    ├── dataset_explorer.py      # 2. Dataset Explorer & Version-Safe Upload
    ├── data_profiling.py        # 3. Data Profiling & Data Dictionary
    ├── classification.py        # 4. Intelligent Data Classification
    ├── data_quality.py          # 5. Data Quality (5 Dimensions & Rules)
    ├── issue_explorer.py        # 6. Issue Explorer & Review History
    ├── metadata_catalogue.py    # 7. Metadata Catalogue & Version Diff
    ├── relationships.py         # 8. Relationship Graph & Governance
    ├── migration_readiness.py   # 9. Migration Readiness & Recommendations
    ├── reports.py               # 10. CSV / XLSX / PDF Reports
    └── settings.py              # 11. Scoring Weights, Rules & RBAC Matrix
```

Supporting backend integration modules added in `services/`:
- `services/auth_service.py`: Salted PBKDF2 authentication, session user lookup, logout audit logging, RBAC UI gate helpers (`password_hash` stripped from all responses).
- `services/dashboard_service.py`: Live KPI aggregation, Explorer dataset projections, and Admin settings updates backed strictly by SQLite repository calls.
- `services/report_service.py`: Real-data CSV, Excel (`.xlsx`), and PDF (`fpdf2`) generation for all 6 report categories.
- `services/demo_workspace_service.py`: Explicit, strictly isolated SnackSphere Demo Workspace (`data/demo_workspace/databridge_demo.db`) so production data is never mixed with synthetic demo datasets.

No SQL queries or scoring formulas exist in Streamlit page modules; all calculations are delegated to Stages 2–5 engines and services.

---

## 2. Navigation & Visual Design

- **Theme:** `.streamlit/config.toml` enforces a light theme with `#0F766E` teal primary accent, `#0F172A` deep navy typography, `#FFFFFF` cards over `#F8FAFC` canvas, Green (`#15803D`) for ready/healthy, Amber (`#B45309`) for warnings/pending, Red (`#B91C1C`) for blockers/critical issues, and Grey (`#475569`) for unassessed/inactive states.
- **Visual Hierarchy (Overview Dashboard):**
  1. 6 executive KPI cards (`Total Datasets`, `Avg Quality Score`, `Ready for Migration`, `Needs Remediation`, `Critical Issues`, `Pending Approvals`).
  2. Primary Health & Migration Readiness distribution donut charts.
  3. Top `Attention Required` dataset action list.
  4. Classification distribution & Recent Governance Activity feed.
- **Separate Metrics Safeguards:**
  - `Not Assessed` dimensions in Data Quality render with a grey placeholder label (`Not Assessed`), visibly distinct from `0%`.
  - Relationship **Discovery Confidence %** and **Referential Integrity %** are always displayed in separate columns and tooltips and never merged.
  - Issue review actions in Issue Explorer preserve measured Stage 4 scores unchanged.

---

## 3. Authentication, RBAC & Empty States

- **Login Gate:** Users sign in against existing salted PBKDF2 hashes in SQLite. Passwords are never hardcoded, stored in session state, or logged.
- **RBAC Enforcement:**
  - `Admin`: Full upload, profiling, classification/metadata/relationship approval, issue review, export, and platform Settings updates.
  - `Data Steward`: Upload, profiling, classification/metadata/relationship approval, issue review, and export; read-only Settings.
  - `MDM Analyst`: Upload, profiling, classification proposal, quality/readiness runs, metadata edits, relationship discovery/proposal, and export; cannot perform final governance approvals or modify Settings.
  - `Viewer`: Read-only exploration and report export.
- **Empty Production State:** If `data/databridge.db` contains zero datasets, Overview displays an explicit empty state with zero fabricated metrics plus an optional two-step confirmed button to create an isolated SnackSphere Demo Workspace under `data/demo_workspace/`.

---

## 4. Launch Instructions

From `D:\DataBridge`:

```powershell
# 1. Verify database initialization (only needed once; set env vars if creating initial accounts)
python -m scripts.init_db

# 2. Launch the Streamlit application
python -m streamlit run app/main.py
```

The app opens at `http://localhost:8501`.

---

## 5. Known Limitations

1. Browser-level visual verification requires Chrome/Playwright runtime when running automated visual captures; Streamlit's official `AppTest` framework covers component tree rendering, session state routing, authentication, and page execution inside `pytest`.
2. Large multi-hundred-thousand-row Excel files load in-memory via Pandas/OpenPyXL up to the configured `50 MB` upload cap (`core/config.py`).
3. DataBridge does not alter original uploaded CSV/XLSX/XLS files; remediated records must be uploaded as new versioned files (`v+1`) to re-evaluate quality and migration readiness scores.
