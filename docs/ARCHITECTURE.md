# DataBridge Architecture

## 1. Design Philosophy
DataBridge follows a **strict 4-layer modular architecture** separating pure business rules from persistence, orchestration, and presentation:

1. **Core & Configuration Layer (`core/`):** Runtime environment settings (`core/settings.py`), static defaults (`core/config.py`), structured redacting logging (`core/logging_setup.py`), PBKDF2 security & RBAC matrix (`core/security.py`), and typed exceptions (`core/exceptions.py`).
2. **Database & Repository Layer (`db/`):** SQLite WAL-mode connection & foreign-key enforcement (`db/connection.py`), versioned schema DDL (`db/schema.sql`), idempotent upgrades (`db/migrations.py`), and parameterized SQL repositories (`db/repositories.py`).
3. **Domain Engines (`engines/`):** Database-independent analytical and validation engines operating purely on DataFrames and typed payloads:
   - `ingestion.py` — CSV/XLSX/XLS inspection, validation, sheet discovery, SHA-256 immutable raw storage.
   - `profiler.py` — Column metrics, semantic type inference, privacy-safe Data Dictionary generation.
   - `classification.py` — Weighted multi-signal classifier across 6 enterprise categories with evidence & calibrated confidence.
   - `quality.py` — 5-dimension evaluation (`Completeness`, `Uniqueness`, `Validity`, `Consistency`, `Referential Integrity`) with union failing-row math and `Not Assessed` exclusion.
   - `metadata_catalogue.py` — Metadata completeness scoring, mandatory field validation, version inheritance diffs.
   - `relationship_validation.py` — Single & composite FK discovery and actual RI validation (`Pending Confirmation` excluded from Stage 4 RI penalties).
   - `migration_readiness.py` — Blockers vs. warnings evaluation and prioritized remediation backlog.
   - `analytics.py` — Cross-version trends, statistical anomalies, exact/composite/fuzzy duplicate clustering, relationship impact, and 0–100 risk prioritization.
   - `migration_mapping.py` — Target ERP schema normalization, 1:1/optional mapping checks, composite keys, dtype compatibility.
   - `transformations.py` — 12 deterministic, reversible transformations with parameter validation and non-destructive before/after previews.
   - `migration_simulation.py` — Record-by-record dry-run classification (`Valid`, `Valid with Warnings`, `Rejected`) and `simulation_only` reconciliation.
4. **Orchestration Services (`services/`):** Enforce RBAC, coordinate transactions, preserve immutable audit trails, and separate Production vs. Demo workspaces (`auth_service.py`, `dataset_service.py`, `classification_service.py`, `quality_service.py`, `metadata_service.py`, `relationship_service.py`, `migration_service.py`, `analytics_service.py`, `dashboard_service.py`, `demo_workspace_service.py`, `report_service.py`, `backup_service.py`, `monitoring_service.py`, `operations_service.py`, `migration_workbench_service.py`, `migration_export_service.py`).
5. **Presentation Layer (`app/`):** 14-page Streamlit enterprise frontend (`app/main.py`, `app/pages_impl/*.py`, `app/components/*.py`, `app/theme.py`). No scoring math or SQL lives in UI modules.

---

## 2. System Data Flow

```text
Upload (CSV / XLSX / XLS)
  └─> Immutable Raw File Store (data/raw_uploads/<hash>_<name>)
        └─> Profiler & Data Dictionary
              ├─> Classification (Pending Review -> Confirm / Override / Reject)
              ├─> Quality Engine (5 Dimensions + Issue Explorer)
              ├─> Metadata Catalogue (Version Inheritance + Governance)
              ├─> Relationship Engine (Pending Suggestion -> Confirm / Validate)
              ├─> Migration Readiness & Risk Prioritization
              └─> Migration Workbench (Schema Map -> Transforms -> Dry Run -> Exceptions -> Batch -> Export)
```

---

## 3. Core Architectural Invariants
- **Immutable Source Files:** Uploaded raw files are never altered or overwritten; updates require explicit confirmation and create `v+1`.
- **Governance Separation Rule:** Marking data quality issues or migration exceptions as `Resolved` or `Accepted Risk` records human review history without artificially inflating measured file scores.
- **No Silent Approvals:** Classifications, metadata changes, relationships, schema mappings, and migration batches require explicit authorized human governance (`Admin` / `Data Steward`).
- **Workspace Isolation:** Synthetic SnackSphere demo data lives in `data/demo_workspace/` (`demo.db`), strictly separated from production `data/databridge.db`.
