# DataBridge Database Schema Reference

DataBridge uses **SQLite** with `PRAGMA foreign_keys = ON` and **WAL journal mode** (`PRAGMA journal_mode = WAL`). All schema creation lives in [db/schema.sql](file:///d:/DataBridge/db/schema.sql), with idempotent upgrades handled by [db/migrations.py](file:///d:/DataBridge/db/migrations.py).

## 1. Complete Table Inventory (34 Tables)

| Domain | Tables |
|---|---|
| **Identity & Access** | `users`, `audit_logs`, `scoring_config` |
| **Ingestion & Profiling** | `logical_datasets`, `datasets`, `dataset_columns` |
| **Classification** | `classifications`, `classification_history` |
| **Data Quality & Issues** | `quality_rules`, `quality_assessments`, `quality_dimension_results`, `quality_rule_results`, `data_quality_issues`, `issue_review_history` |
| **Metadata Catalogue** | `metadata`, `metadata_history` |
| **Relationships** | `relationships`, `relationship_history` |
| **Migration Readiness** | `migration_readiness_assessments`, `migration_recommendations`, `migration_assessments`, `recommendations` |
| **Operations & Monitoring** | `backup_history`, `operational_task_runs`, `system_alerts` |
| **Migration Workbench (Stage 9)** | `migration_target_schemas`, `migration_mappings`, `migration_transformation_configs`, `migration_simulations`, `migration_exceptions`, `migration_exception_history`, `migration_batches`, `migration_batch_history`, `migration_export_logs` |

---

## 2. Versioning & Key Constraints
- **Dataset Versioning (`logical_datasets` + `datasets`):** `logical_datasets` anchors persistent `dataset_code` and `logical_name`, while `datasets` preserves immutable version rows (`UNIQUE (logical_dataset_id, version_number)`), `file_hash_sha256`, `parent_version_id`, and `is_current` flags.
- **Empty Dataset Safety:** `migration_assessments` and `migration_simulations` store `NULL` scores for zero-row datasets alongside `Cannot Assess - No Records` / `Cannot Assess`.
- **Governance Auditability:** Classification decisions (`classification_history`), metadata edits (`metadata_history`), quality issue reviews (`issue_review_history`), relationship transitions (`relationship_history`), exception reviews (`migration_exception_history`), and batch transitions (`migration_batch_history`) append immutable audit rows alongside `audit_logs`.
- **Production vs. Demo Isolation:** Production (`data/databridge.db`) and Demo (`data/demo_workspace/demo.db`) are physically separate SQLite database files.

---

## 3. Backup, Restore & Integrity Maintenance
- **WAL-Safe Backups (`services/backup_service.py`):** Uses SQLite's online `sqlite3.Connection.backup()` API and records SHA-256 checksums + `PRAGMA integrity_check` status in `backup_history`.
- **Confirmed Restores:** Closes connections, cleans stale `-wal`/`-shm` sidecars safely, saves a mandatory pre-restore safety snapshot, restores atomically after exact phrase verification (`RESTORE <filename>`), and verifies `PRAGMA integrity_check` + `PRAGMA foreign_key_check`.
