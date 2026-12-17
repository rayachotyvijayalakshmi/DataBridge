# DataBridge – Stage 9: Enterprise Migration Planning & Execution Workbench

## 1. Overview
Stage 9 adds a complete **Migration Planning & Execution Workbench** on top of Stages 0–8 without altering existing scoring formulas, sample datasets, or governance controls. It enables teams to define target ERP/MDM schemas, author versioned source-to-target column mappings, configure and preview safe transformations, run reproducible dry-run simulations, manage migration exceptions, verify source-to-target reconciliation, govern migration batches, and export traceable migration packages (CSV ZIP, XLSX, JSON).

---

## 2. Architecture

| Layer | Module | Responsibility |
|---|---|---|
| Schema Mapping Engine | [migration_mapping.py](file:///d:/DataBridge/engines/migration_mapping.py) | Target schema normalization, draft 1:1 suggestion, dtype compatibility, composite key checks, mapping completeness |
| Transformation Engine | [transformations.py](file:///d:/DataBridge/engines/transformations.py) | Parameter validation, 12 safe non-destructive transformations, before/after previews, explicit error capture |
| Simulation & Reconciliation | [migration_simulation.py](file:///d:/DataBridge/engines/migration_simulation.py) | Record-by-record dry run (`Valid`, `Valid with Warnings`, `Rejected`), target key duplicate detection, numeric & count reconciliation (`simulation_only=True`) |
| Workbench Service | [migration_workbench_service.py](file:///d:/DataBridge/services/migration_workbench_service.py) | Versioned mapping governance, transformation configs, reproducible simulation snapshots, exception review workflow, batch lifecycle |
| Export Service | [migration_export_service.py](file:///d:/DataBridge/services/migration_export_service.py) | Generates traceable CSV (ZIP), XLSX, and JSON packages with isolated rejected records and no secret exposure |
| Persistence | [repositories.py](file:///d:/DataBridge/db/repositories.py), [schema.sql](file:///d:/DataBridge/db/schema.sql), [migrations.py](file:///d:/DataBridge/db/migrations.py) | 9 migration tables + parameterized CRUD queries |
| UI Workbench | [migration_workbench.py](file:///d:/DataBridge/app/pages_impl/migration_workbench.py) | 5-tab Streamlit UI (`10. Migration Workbench`) |

---

## 3. Core Rules & Invariants

1. **No Auto-Approval:** Draft suggestions and edits start as `Draft` and require explicit `Pending Review` -> `Approved` by **Admin** or **Data Steward**. Editing an Approved, Pending Review, or Rejected mapping automatically forks version `v+1` without mutating the prior version.
2. **Non-Destructive Transformations:** `apply_transformations()` always operates on DataFrame copies. Invalid values are never silently discarded; `default_value` rules require explicit `params.authorized = true`.
3. **Simulation Record Classification:**
   - **Valid:** Zero transformation errors, zero schema/mandatory/lookup errors, unique target business key, zero warnings.
   - **Valid with Warnings:** Zero rejections, one or more non-fatal transformation warnings.
   - **Rejected:** One or more transformation errors, missing mandatory fields, dtype/max-length/lookup violations, missing or duplicate target key.
   - **Empty Datasets (`total_source_rows == 0`):** `validation_success_pct = NULL` (`None`) and `reconciliation_status = "Cannot Assess"`.
4. **Governance Separation Rule:** Reviewing or marking a migration exception as `Resolved` or `Accepted Risk` records an audit trail in `migration_exception_history` and `audit_logs` but **never changes** parent simulation record counts or validation percentages.
5. **Reconciliation Labeling:** Until a live target extract integration exists, reconciliation responses always mark `"simulation_only": true` and `"target_extract_available": false`.
6. **Batch & Export Safety:**
   - Batches cannot be approved for export unless their linked mapping is `Approved` and at least one valid/warning record exists.
   - Rejected records are **never** included in valid output sheets/files; they are isolated in `Rejected_Exceptions` / `rejected_exceptions.csv` / `rejected_records`.
   - Passwords, hashes, and internal secrets are excluded from all export artifacts.

---

## 4. RBAC Permissions

| Role | Target Schemas / Draft Maps / Transforms / Dry Runs | Exception Review | Approve/Reject Mapping & Approve/Fail Batch | Generate Batch Export |
|---|---|---|---|---|
| **Admin** | Yes | Yes | Yes | Yes |
| **Data Steward** | Yes | Yes | Yes | Yes |
| **MDM Analyst** | Yes | Yes | No (`AuthorizationError`) | Yes (Approved batches only) |
| **Viewer** | Read-only | Read-only | No (`AuthorizationError`) | No (`AuthorizationError`) |

---

## 5. Limitations
- **Simulation-Only Target Reconciliation:** DataBridge does not perform live writes to SAP S/4HANA or external ERP systems and does not ingest a live target extract; reconciliation verifies simulated target output against source counts and numeric control totals.
- **Synchronous In-Memory Dry Runs:** Simulations execute synchronously on uploaded DataFrames; very large enterprise datasets (>500k rows) would benefit from future asynchronous worker queuing.
