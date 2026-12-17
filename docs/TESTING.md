# DataBridge Testing & Verification Guide

All automated tests use isolated `tmp_path` SQLite databases, dynamically generated per-run test passwords, and synthetic SnackSphere Foods files. Production `data/databridge.db` and `data/sample_datasets/` are never altered during tests.

## 1. Full Test Suite Execution

```powershell
python -m pytest -v
```

| Test Module | Stage Scope |
|---|---|
| `tests/test_db_init.py` | Schema creation, idempotent init, env-path overrides, PBKDF2 security, FK constraints |
| `tests/test_sample_data.py` | Deterministic SnackSphere generation, zero real PII, `suppliers_v2` remediation |
| `tests/test_ingestion.py` | CSV/XLSX/binary XLS loading, validation errors, version protection, zero-row safety |
| `tests/test_profiler_and_dictionary.py` | All 11 sample profiles, Data Dictionary PII safety, Boolean vs. multi-class flags |
| `tests/test_classification.py` | 6 categories, calibrated confidence, Confirm/Override/Reject workflow, RBAC |
| `tests/test_quality_engine.py` | 5 dimensions, union failing-row math, `Not Assessed` RI, fuzzy precision, empty datasets |
| `tests/test_quality_service.py` | Score immutability on issue review, version re-evaluation, RBAC, all 11 samples |
| `tests/test_metadata_catalogue.py` | Completeness calculation, version inheritance diffs, metadata governance approvals |
| `tests/test_relationships.py` | Composite keys, discovery vs. RI separation, orphan vs. null FK accounting |
| `tests/test_migration_readiness.py` | Blocker/warning separation, consistency, `Cannot Assess` on empty/unassessed files |
| `tests/test_advanced_analytics.py` | Version quality trends, anomaly detection, duplicate clustering, risk prioritization |
| `tests/test_stage8_production_readiness.py` | Config validation, log redaction, WAL backup/restore, scheduler dedupe, `/healthz` |
| `tests/test_stage9_migration_workbench.py` | Mapping, 12 transforms, dry run, reconciliation, exceptions, batches, CSV/XLSX/JSON exports, UI |
| `tests/test_ui_integration.py` | Streamlit `AppTest` navigation across all pages, None-safe selectors, Viewer RBAC |

---

## 2. Synthetic Benchmark & Operational CLI Checks

```powershell
# Verify all 11 SnackSphere synthetic datasets against expected_issues.json (0 mismatches expected)
python -m scripts.verify_sample_suite

# Verify live DB health, integrity, and disk readiness (returns JSON; exit 0 for Healthy/Warning)
python -m scripts.healthcheck
```
