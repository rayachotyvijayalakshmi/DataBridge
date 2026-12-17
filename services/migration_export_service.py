"""Export package generation service for DataBridge Stage 9.

Produces traceable, governance-checked migration packages in CSV (ZIP bundle),
XLSX (multi-worksheet workbook), and JSON formats. Strictly isolates rejected
records from valid records and never exposes passwords, hashes, or secrets.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from core.config import get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.security import has_permission, sanitize_filename
from db import repositories as repo
from db.connection import transaction

SUPPORTED_EXPORT_FORMATS = {"csv", "xlsx", "json"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_dataframe(records: list[dict[str, Any]]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    return pd.DataFrame(records)


def generate_migration_export_package(
    *,
    user_id: int,
    batch_id: int,
    export_format: str,
    include_warnings_in_valid_bundle: bool = True,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a traceable migration export package for an approved batch.

    Raises:
        AuthorizationError: if user lacks export authorization (Viewer cannot mutate batch state).
        ValidationError: if batch is not Approved for Export / Exported or format unsupported.
    """
    fmt = str(export_format or "").strip().lower()
    if fmt not in SUPPORTED_EXPORT_FORMATS:
        raise ValidationError(
            f"Unsupported export format '{export_format}'. Allowed: {sorted(SUPPORTED_EXPORT_FORMATS)}"
        )

    now = _utc_now_iso()
    with transaction(db_path) as conn:
        user = repo.get_user_by_id(conn, user_id)
        if user is None or int(user["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        # Export mutates batch status (Approved for Export -> Exported) and logs export history;
        # Viewers are strictly read-only and must not trigger batch exports.
        if not has_permission(user["role"], "configure_migration") or not has_permission(user["role"], "export"):
            raise AuthorizationError(
                f"Role '{user['role']}' is not authorized to generate migration batch exports."
            )

        batch = repo.get_migration_batch(conn, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found.")
        if batch["mapping_approval_status"] != "Approved":
            raise ValidationError(
                f"Cannot export batch: mapping approval status is '{batch['mapping_approval_status']}'."
            )
        if batch["execution_status"] not in {"Approved for Export", "Exported"}:
            raise ValidationError(
                f"Batch '{batch['batch_name']}' must be 'Approved for Export' before exporting "
                f"(current: '{batch['execution_status']}')."
            )

        sim = repo.get_migration_simulation(conn, int(batch["simulation_id"]))
        if sim is None:
            raise NotFoundError(f"Linked simulation {batch['simulation_id']} not found.")
        exceptions = repo.list_migration_exceptions(conn, simulation_id=int(sim["simulation_id"]), limit=5000)

        valid_records: list[dict[str, Any]] = json.loads(sim.get("transformed_valid_json") or "[]")
        warning_records: list[dict[str, Any]] = json.loads(sim.get("transformed_warning_json") or "[]")
        rejected_records: list[dict[str, Any]] = json.loads(sim.get("rejected_records_json") or "[]")
        config_snapshot: dict[str, Any] = json.loads(sim.get("config_snapshot_json") or "{}")
        reconciliation: dict[str, Any] = json.loads(sim.get("reconciliation_json") or "{}")
        summary: dict[str, Any] = json.loads(sim.get("summary_json") or "{}")

        exported_warnings = warning_records if include_warnings_in_valid_bundle else []

        safe_batch_metadata = {
            "batch_id": int(batch["batch_id"]),
            "batch_code": batch["batch_code"],
            "batch_name": batch["batch_name"],
            "source_dataset_id": int(batch["source_dataset_id"]),
            "source_dataset_name": batch["source_dataset_name"],
            "source_version": int(batch["source_version"]),
            "source_snapshot_hash": sim["source_snapshot_hash"],
            "target_system": batch["target_system"],
            "target_entity": batch["target_entity"],
            "mapping_id": int(batch["mapping_id"]),
            "mapping_version": int(batch["mapping_version"]),
            "mapping_approval_status": batch["mapping_approval_status"],
            "transform_config_id": int(batch["transform_config_id"]),
            "transform_version": int(batch["transform_version"]),
            "simulation_id": int(batch["simulation_id"]),
            "approved_by": batch.get("approved_by_username"),
            "approved_at": batch.get("approved_at"),
            "exported_by": user["username"],
            "exported_at": now,
            "include_warnings_in_package": bool(include_warnings_in_valid_bundle),
            "simulation_only_reconciliation": bool(reconciliation.get("simulation_only", True)),
        }

        validation_summary = {
            "total_source_rows": int(sim["total_source_rows"]),
            "valid_count": int(sim["valid_count"]),
            "warning_count": int(sim["warning_count"]),
            "rejected_count": int(sim["rejected_count"]),
            "output_count": int(sim["output_count"]),
            "transformation_error_count": int(sim["transformation_error_count"]),
            "duplicate_target_key_count": int(sim["duplicate_target_key_count"]),
            "validation_success_pct": sim["validation_success_pct"],
            "reconciliation_status": sim["reconciliation_status"],
            **summary,
        }

        mapping_docs = list(config_snapshot.get("mappings") or [])
        transform_docs = [
            {
                "rule_id": r.get("rule_id"),
                "transformation_type": r.get("transformation_type"),
                "source_column": r.get("source_column") or ", ".join(r.get("source_columns") or []),
                "target_column": r.get("target_column"),
                "params": json.dumps(r.get("params") or {}),
                "description": r.get("description", ""),
            }
            for r in (config_snapshot.get("transform_rules") or [])
        ]

        base_name = sanitize_filename(f"{batch['batch_code']}_{batch['target_entity']}")

        if fmt == "json":
            payload = {
                "batch_metadata": safe_batch_metadata,
                "validation_summary": validation_summary,
                "reconciliation_summary": reconciliation,
                "mapping_documentation": mapping_docs,
                "transformation_documentation": transform_docs,
                "valid_records": valid_records,
                "warning_records": exported_warnings,
                "rejected_records": rejected_records,
                "exceptions": [
                    {
                        "exception_id": ex["exception_id"],
                        "record_reference": ex["record_reference"],
                        "failed_rule": ex["failed_rule"],
                        "error_description": ex["error_description"],
                        "transformation_involved": ex["transformation_involved"],
                        "severity": ex["severity"],
                        "record_outcome": ex["record_outcome"],
                        "review_status": ex["review_status"],
                    }
                    for ex in exceptions
                ],
            }
            file_bytes = json.dumps(payload, indent=2, default=str).encode("utf-8")
            filename = f"{base_name}.json"
            mime_type = "application/json"
        elif fmt == "xlsx":
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                _safe_dataframe(valid_records).to_excel(writer, sheet_name="Valid_Records", index=False)
                _safe_dataframe(exported_warnings).to_excel(writer, sheet_name="Warning_Records", index=False)
                _safe_dataframe(rejected_records).to_excel(writer, sheet_name="Rejected_Exceptions", index=False)
                _safe_dataframe(mapping_docs).to_excel(writer, sheet_name="Mapping_Doc", index=False)
                _safe_dataframe(transform_docs).to_excel(writer, sheet_name="Transformations", index=False)
                _safe_dataframe([validation_summary]).to_excel(writer, sheet_name="Validation_Summary", index=False)
                _safe_dataframe(
                    [{k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in reconciliation.items()}]
                ).to_excel(writer, sheet_name="Reconciliation", index=False)
                _safe_dataframe([safe_batch_metadata]).to_excel(writer, sheet_name="Batch_Metadata", index=False)
            file_bytes = buf.getvalue()
            filename = f"{base_name}.xlsx"
            mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:  # fmt == "csv" -> ZIP archive keeping Valid, Warnings, Rejected, and Docs strictly separate
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("valid_records.csv", _safe_dataframe(valid_records).to_csv(index=False))
                zf.writestr("warning_records.csv", _safe_dataframe(exported_warnings).to_csv(index=False))
                zf.writestr("rejected_exceptions.csv", _safe_dataframe(rejected_records).to_csv(index=False))
                zf.writestr("mapping_documentation.csv", _safe_dataframe(mapping_docs).to_csv(index=False))
                zf.writestr("transformation_documentation.csv", _safe_dataframe(transform_docs).to_csv(index=False))
                zf.writestr("validation_summary.csv", _safe_dataframe([validation_summary]).to_csv(index=False))
                zf.writestr(
                    "reconciliation_summary.csv",
                    _safe_dataframe(
                        [{k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in reconciliation.items()}]
                    ).to_csv(index=False),
                )
                zf.writestr("batch_metadata.json", json.dumps(safe_batch_metadata, indent=2, default=str))
            file_bytes = buf.getvalue()
            filename = f"{base_name}_package.zip"
            mime_type = "application/zip"

        sha256_hex = hashlib.sha256(file_bytes).hexdigest()
        repo.insert_migration_export_log(
            conn,
            batch_id=batch_id,
            export_format=fmt,
            filename=filename,
            sha256_hash=sha256_hex,
            valid_records_exported=len(valid_records),
            warning_records_exported=len(exported_warnings),
            rejected_records_exported=len(rejected_records),
            exported_by=user_id,
            exported_at=now,
        )
        if batch["execution_status"] != "Exported":
            repo.update_migration_batch_status(
                conn,
                batch_id=batch_id,
                execution_status="Exported",
                approved_by=None,
                approved_at=None,
                decision_notes=None,
                updated_at=now,
            )
            repo.insert_migration_batch_history(
                conn,
                batch_id=batch_id,
                previous_status=batch["execution_status"],
                new_status="Exported",
                actor_user_id=user_id,
                notes=f"Exported {fmt.upper()} package '{filename}'.",
                created_at=now,
            )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="EXPORT_MIGRATION_BATCH",
            entity_type="migration_batch",
            entity_id=str(batch_id),
            summary=(
                f"Exported {fmt.upper()} package '{filename}' for batch '{batch['batch_name']}' "
                f"by {user['username']} (valid={len(valid_records)}, warnings={len(exported_warnings)}, "
                f"rejected_isolated={len(rejected_records)})."
            ),
            created_at=now,
        )

    return {
        "filename": filename,
        "mime_type": mime_type,
        "export_format": fmt,
        "sha256_hash": sha256_hex,
        "file_bytes": file_bytes,
        "valid_records_exported": len(valid_records),
        "warning_records_exported": len(exported_warnings),
        "rejected_records_exported": len(rejected_records),
        "batch_metadata": safe_batch_metadata,
    }
