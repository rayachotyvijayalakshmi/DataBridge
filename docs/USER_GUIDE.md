# DataBridge User & Demonstration Guide

## 1. Roles & Login Credentials
Sign in with one of the 4 RBAC accounts provisioned by `scripts.init_db`:
- **Admin (`admin`):** Full governance, quality, migration workbench, user/scoring settings, and DB backup/restore control.
- **Data Steward (`steward`):** Dataset/quality operations plus final governance approval (classifications, metadata, relationships, migration mappings, and migration export batches).
- **MDM Analyst (`analyst`):** Upload, profile, classify, run quality checks, propose metadata/relationships, author migration mappings & transformations, run dry runs, review migration exceptions, and generate approved batch exports.
- **Viewer (`viewer`):** Read-only access across dashboards and standard reports.

---

## 2. Complete 14-Step SnackSphere End-to-End Demo Workflow

Use the optional **Isolated Demo Workspace** (`Overview Dashboard -> Initialize Demo Workspace`) or upload files from `data/sample_datasets/` into a test session:

1. **Upload Dataset:** Open **2. Dataset Explorer** and upload `data/sample_datasets/suppliers.csv` (35 rows, intentionally seeded defects).
2. **Profile Dataset:** Open **3. Data Profiling** to inspect column null percentages, semantic types (`Identifier`, `Email`, `Country`), business key recommendations, and the privacy-safe Data Dictionary.
3. **Classify Dataset:** Open **4. Classification** to review the AI recommendation (`Master Data`), inspect confidence evidence, and approve as **Data Steward** or **Admin**.
4. **Run Data Quality Checks:** Open **5. Data Quality** to evaluate `Completeness`, `Uniqueness`, `Validity`, `Consistency`, and `Referential Integrity` (`Not Assessed` excluded cleanly when no confirmed relationships exist).
5. **Inspect Quality Issues:** Open **6. Issue Explorer** to filter failing rows, view read-only failing sample values, and mark an issue `Under Review` or `Resolved` (confirming the measured dataset quality score does not change until a corrected version `v2` is uploaded).
6. **Explore Metadata:** Open **7. Metadata Catalogue** to populate business owner, steward, domain, and target system fields, track metadata completeness %, and approve governance status.
7. **Validate Relationships:** Open **8. Relationships** to run discovery between `suppliers.csv` and `supplier_ingredient_mapping.csv`, compare *Discovery Confidence %* vs. *Referential Integrity %*, confirm the relationship, and inspect orphan/null counts.
8. **Assess Migration Readiness:** Open **9. Migration Readiness** to view blockers, warnings, readiness outcome, and prioritized remediation tasks.
9. **Configure Target Schema Mapping:** Open **10. Migration Workbench -> 1. Schema & Mapping**, click **Load ERP Preset Schemas**, select `SAP_S4_Supplier_Master_v1`, click **Auto-Suggest Draft Column Mappings**, save as `Draft`, submit, and approve as Steward/Admin.
10. **Apply Transformations:** Open **2. Transformations**, configure rules (e.g., `trim` on `supplier_name`, `lookup_replace` for status values, `to_numeric`), click **Preview Before & After (Non-Destructive)**, and save the versioned config.
11. **Execute Migration Dry Run:** Open **3. Dry Run & Reconciliation** and run a simulation (`suppliers.csv` produces `16 Valid`, `19 Rejected`, `2` duplicate keys; `suppliers_v2.csv` with status lookup reaches `35 / 35 Valid` and `Matched` simulation-only reconciliation).
12. **Review Exceptions:** Open **4. Exception Explorer** to filter `Rejected`/`Valid with Warnings` rows and record review notes without mutating simulation metrics.
13. **Create & Approve Migration Batch:** Open **5. Batches & Export**, create a `Draft` batch from the simulation, submit for review, and approve (`Approved for Export`) as Steward/Admin.
14. **Export Migration Package:** Choose `xlsx`, `csv` (ZIP bundle), or `json` and click **Generate Export Package**, verifying clean records are exported separately from `Rejected_Exceptions` / `rejected_exceptions.csv`.
