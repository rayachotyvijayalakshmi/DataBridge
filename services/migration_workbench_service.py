"""Orchestration service for Stage 9: Migration Planning & Execution Workbench.

Coordinates target schema management, versioned source-to-target mappings,
transformation configs, non-destructive dry-run simulations, exception review
workflows, source-to-target reconciliation, and migration batch governance.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction
from engines.ingestion import load_dataframe
from engines.migration_mapping import (
    evaluate_mapping,
    get_preset_target_schemas,
    suggest_column_mappings,
    validate_target_schema_fields,
)
from engines.migration_simulation import run_migration_simulation
from engines.transformations import apply_transformations, validate_transformation_rules

logger = get_logger(__name__)

EXCEPTION_REVIEW_STATUSES = {"Open", "Under Review", "Resolved", "Accepted Risk"}
BATCH_STATUSES = {"Draft", "Pending Review", "Approved for Export", "Exported", "Failed"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _authorize_actor(
    conn: sqlite3.Connection,
    user_id: int,
    required_permission: str,
) -> dict[str, Any]:
    user = repo.get_user_by_id(conn, user_id)
    if user is None or int(user["is_active"]) != 1:
        raise AuthorizationError("Active authenticated user account is required.")
    if not has_permission(user["role"], required_permission):
        raise AuthorizationError(
            f"Role '{user['role']}' is not authorized to perform '{required_permission}'."
        )
    return user


def _decode_schema_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["fields"] = json.loads(out.get("fields_json") or "[]")
    return out


def _decode_mapping_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["mappings"] = json.loads(out.get("mappings_json") or "[]")
    out["composite_key_columns"] = json.loads(out.get("composite_key_columns_json") or "[]")
    return out


def ensure_preset_target_schemas(
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Seed built-in ERP target schema presets idempotently if absent."""
    now = _utc_now_iso()
    presets = get_preset_target_schemas()
    with transaction(db_path) as conn:
        if actor_user_id is not None:
            _authorize_actor(conn, actor_user_id, "configure_migration")
        for schema in presets:
            existing = repo.get_migration_target_schema_by_name(conn, schema["schema_name"])
            if existing is None:
                fields = validate_target_schema_fields(schema["fields"])
                repo.insert_migration_target_schema(
                    conn,
                    schema_name=schema["schema_name"],
                    target_system=schema["target_system"],
                    target_entity=schema["target_entity"],
                    version_number=int(schema.get("version_number", 1)),
                    fields_json=json.dumps(fields),
                    description=schema.get("description", ""),
                    created_by=actor_user_id,
                    created_at=now,
                )
    return list_target_schemas(db_path=db_path)


def create_target_schema(
    *,
    user_id: int,
    schema_name: str,
    target_system: str,
    target_entity: str,
    fields: list[dict[str, Any]],
    description: str = "",
    version_number: int = 1,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Create and persist a new target ERP/MDM schema definition."""
    clean_name = str(schema_name or "").strip()
    clean_sys = str(target_system or "").strip()
    clean_entity = str(target_entity or "").strip()
    if not clean_name or not clean_sys or not clean_entity:
        raise ValidationError("schema_name, target_system, and target_entity are required.")
    try:
        validated_fields = validate_target_schema_fields(fields)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        if repo.get_migration_target_schema_by_name(conn, clean_name) is not None:
            raise ValidationError(f"Target schema '{clean_name}' already exists.")
        schema_id = repo.insert_migration_target_schema(
            conn,
            schema_name=clean_name,
            target_system=clean_sys,
            target_entity=clean_entity,
            version_number=int(version_number),
            fields_json=json.dumps(validated_fields),
            description=str(description or "").strip(),
            created_by=user_id,
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="CREATE_TARGET_SCHEMA",
            entity_type="migration_target_schema",
            entity_id=str(schema_id),
            summary=f"Created target schema '{clean_name}' ({clean_sys} / {clean_entity}) by {actor['username']}.",
            created_at=now,
        )
        created = repo.get_migration_target_schema(conn, schema_id)
    return _decode_schema_row(created)  # type: ignore[return-value]


def list_target_schemas(*, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = repo.list_migration_target_schemas(conn)
    return [_decode_schema_row(r) for r in rows if r is not None]  # type: ignore[misc]


def get_target_schema(target_schema_id: int, *, db_path: Path | None = None) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        row = repo.get_migration_target_schema(conn, target_schema_id)
    if row is None:
        raise NotFoundError(f"Target schema {target_schema_id} not found.")
    return _decode_schema_row(row)  # type: ignore[return-value]


def suggest_mapping_draft(
    *,
    dataset_id: int,
    target_schema_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a draft, unapproved mapping suggestion plus evaluation preview."""
    with get_connection(db_path) as conn:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset {dataset_id} not found.")
        schema_row = repo.get_migration_target_schema(conn, target_schema_id)
        if schema_row is None:
            raise NotFoundError(f"Target schema {target_schema_id} not found.")
        src_cols = repo.get_dataset_columns(conn, dataset_id)

    fields = json.loads(schema_row["fields_json"])
    suggested = suggest_column_mappings(src_cols, fields)
    default_keys = [f["field_name"] for f in fields if f.get("is_business_key")]
    evaluation = evaluate_mapping(src_cols, fields, suggested, composite_key_columns=default_keys)
    return {
        "source_dataset": ds,
        "target_schema": _decode_schema_row(schema_row),
        "suggested_mappings": evaluation["evaluated_mappings"],
        "evaluation": evaluation,
    }


def save_mapping(
    *,
    user_id: int,
    source_dataset_id: int,
    target_schema_id: int,
    mapping_name: str,
    mappings: list[dict[str, Any]],
    composite_key_columns: list[str] | None = None,
    mapping_id: int | None = None,
    mapping_code: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Save or version a source-to-target mapping.

    Editing an existing Draft updates it in place (still Draft).
    Editing a Pending Review, Approved, or Rejected mapping NEVER overwrites it:
    it preserves the prior version immutably and creates ``version_number + 1`` as Draft.
    Mappings are NEVER auto-approved.
    """
    clean_name = str(mapping_name or "").strip()
    if not clean_name:
        raise ValidationError("mapping_name is required.")

    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        ds = repo.get_dataset_by_id(conn, source_dataset_id)
        if ds is None:
            raise NotFoundError(f"Source dataset {source_dataset_id} not found.")
        schema_row = repo.get_migration_target_schema(conn, target_schema_id)
        if schema_row is None:
            raise NotFoundError(f"Target schema {target_schema_id} not found.")

        src_cols = repo.get_dataset_columns(conn, source_dataset_id)
        target_fields = json.loads(schema_row["fields_json"])
        eval_res = evaluate_mapping(
            src_cols,
            target_fields,
            mappings,
            composite_key_columns=composite_key_columns,
        )
        evaluated_list = eval_res["evaluated_mappings"]
        resolved_keys = eval_res["composite_key_columns"]
        completeness_pct = float(eval_res["mapping_completeness_pct"])

        existing = repo.get_migration_mapping(conn, mapping_id) if mapping_id is not None else None
        if mapping_id is not None and existing is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")

        if existing is not None and existing["approval_status"] == "Draft":
            repo.update_migration_mapping_draft(
                conn,
                mapping_id=existing["mapping_id"],
                mapping_name=clean_name,
                mappings_json=json.dumps(evaluated_list),
                composite_key_columns_json=json.dumps(resolved_keys),
                mapping_completeness_pct=completeness_pct,
                updated_at=now,
            )
            saved_id = int(existing["mapping_id"])
            action_desc = f"Updated Draft mapping '{clean_name}' v{existing['version_number']}"
        else:
            code = (
                str(existing["mapping_code"])
                if existing is not None
                else (str(mapping_code or "").strip() or f"MAP_{source_dataset_id}_{target_schema_id}_{uuid.uuid4().hex[:6].upper()}")
            )
            if existing is not None:
                repo.mark_previous_mappings_non_current(conn, mapping_code=code, updated_at=now)
                version_num = repo.get_next_mapping_version(conn, code)
                parent_id = int(existing["mapping_id"])
            else:
                version_num = repo.get_next_mapping_version(conn, code)
                parent_id = None

            saved_id = repo.insert_migration_mapping(
                conn,
                mapping_code=code,
                mapping_name=clean_name,
                version_number=version_num,
                parent_mapping_id=parent_id,
                source_dataset_id=source_dataset_id,
                target_schema_id=target_schema_id,
                mappings_json=json.dumps(evaluated_list),
                composite_key_columns_json=json.dumps(resolved_keys),
                mapping_completeness_pct=completeness_pct,
                approval_status="Draft",
                is_current=1,
                created_by=user_id,
                created_at=now,
                updated_at=now,
            )
            action_desc = f"Created mapping '{clean_name}' v{version_num} ({code}) as Draft"

        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="SAVE_MIGRATION_MAPPING",
            entity_type="migration_mapping",
            entity_id=str(saved_id),
            summary=f"{action_desc} by {actor['username']}. Completeness: {completeness_pct}%.",
            created_at=now,
        )
        saved_row = repo.get_migration_mapping(conn, saved_id)

    decoded = _decode_mapping_row(saved_row)
    assert decoded is not None
    decoded["evaluation"] = eval_res
    return decoded


def submit_mapping_for_review(
    *,
    user_id: int,
    mapping_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        m = repo.get_migration_mapping(conn, mapping_id)
        if m is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")
        if m["approval_status"] != "Draft":
            raise ValidationError(
                f"Only Draft mappings can be submitted for review (current: {m['approval_status']})."
            )
        repo.update_migration_mapping_approval(
            conn,
            mapping_id=mapping_id,
            approval_status="Pending Review",
            approved_by=None,
            approved_at=None,
            rejection_reason=None,
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="SUBMIT_MAPPING_REVIEW",
            entity_type="migration_mapping",
            entity_id=str(mapping_id),
            summary=f"Submitted mapping '{m['mapping_name']}' v{m['version_number']} for governance review ({actor['username']}).",
            created_at=now,
        )
        updated = repo.get_migration_mapping(conn, mapping_id)
    return _decode_mapping_row(updated)  # type: ignore[return-value]


def approve_mapping(
    *,
    user_id: int,
    mapping_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Approve a mapping (Admin or Data Steward only)."""
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "approve_governance")
        m = repo.get_migration_mapping(conn, mapping_id)
        if m is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")
        if m["approval_status"] == "Approved":
            raise ValidationError("Mapping version is already Approved.")
        if m["approval_status"] == "Rejected":
            raise ValidationError("Rejected mappings cannot be approved directly; create a new version.")

        repo.update_migration_mapping_approval(
            conn,
            mapping_id=mapping_id,
            approval_status="Approved",
            approved_by=user_id,
            approved_at=now,
            rejection_reason=None,
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="APPROVE_MIGRATION_MAPPING",
            entity_type="migration_mapping",
            entity_id=str(mapping_id),
            summary=f"Approved mapping '{m['mapping_name']}' v{m['version_number']} by {actor['username']} ({actor['role']}).",
            created_at=now,
        )
        updated = repo.get_migration_mapping(conn, mapping_id)
    return _decode_mapping_row(updated)  # type: ignore[return-value]


def reject_mapping(
    *,
    user_id: int,
    mapping_id: int,
    rejection_reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reject a mapping with a mandatory reason (Admin or Data Steward only)."""
    reason = str(rejection_reason or "").strip()
    if not reason:
        raise ValidationError("Rejection reason is required.")
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "approve_governance")
        m = repo.get_migration_mapping(conn, mapping_id)
        if m is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")
        if m["approval_status"] == "Approved":
            raise ValidationError("Approved mapping versions are immutable; save a new draft version instead.")

        repo.update_migration_mapping_approval(
            conn,
            mapping_id=mapping_id,
            approval_status="Rejected",
            approved_by=user_id,
            approved_at=now,
            rejection_reason=reason,
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="REJECT_MIGRATION_MAPPING",
            entity_type="migration_mapping",
            entity_id=str(mapping_id),
            summary=f"Rejected mapping '{m['mapping_name']}' v{m['version_number']} ({actor['username']}): {reason}",
            created_at=now,
        )
        updated = repo.get_migration_mapping(conn, mapping_id)
    return _decode_mapping_row(updated)  # type: ignore[return-value]


def list_mappings(
    *,
    source_dataset_id: int | None = None,
    current_only: bool = False,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = repo.list_migration_mappings(
            conn,
            source_dataset_id=source_dataset_id,
            current_only=current_only,
        )
    return [_decode_mapping_row(r) for r in rows if r is not None]  # type: ignore[misc]


def get_mapping_with_evaluation(
    mapping_id: int,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        m = repo.get_migration_mapping(conn, mapping_id)
        if m is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")
        schema_row = repo.get_migration_target_schema(conn, int(m["target_schema_id"]))
        src_cols = repo.get_dataset_columns(conn, int(m["source_dataset_id"]))
        tc = repo.get_current_transform_config_for_mapping(conn, mapping_id)

    decoded = _decode_mapping_row(m)
    assert decoded is not None
    rules = json.loads(tc["rules_json"]) if tc else []
    tr_targets = {str(r.get("target_column")) for r in rules if r.get("enabled", True)}
    target_fields = json.loads(schema_row["fields_json"]) if schema_row else []
    decoded["evaluation"] = evaluate_mapping(
        src_cols,
        target_fields,
        decoded["mappings"],
        composite_key_columns=decoded["composite_key_columns"],
        transformation_targets=tr_targets,
    )
    decoded["target_schema"] = _decode_schema_row(schema_row)
    decoded["current_transform_config"] = (
        {**tc, "rules": rules} if tc else None
    )
    return decoded


def save_transformation_config(
    *,
    user_id: int,
    mapping_id: int,
    config_name: str,
    rules: list[dict[str, Any]],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Validate and store a new versioned transformation configuration for a mapping."""
    clean_name = str(config_name or "").strip() or "Transformation Config"
    try:
        validated_rules = validate_transformation_rules(rules)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        m = repo.get_migration_mapping(conn, mapping_id)
        if m is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")

        repo.mark_previous_transform_configs_non_current(conn, mapping_id=mapping_id)
        next_ver = repo.get_next_transform_config_version(conn, mapping_id)
        tc_id = repo.insert_migration_transform_config(
            conn,
            config_name=clean_name,
            version_number=next_ver,
            mapping_id=mapping_id,
            rules_json=json.dumps(validated_rules),
            is_current=1,
            created_by=user_id,
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="SAVE_TRANSFORMATION_CONFIG",
            entity_type="migration_transform_config",
            entity_id=str(tc_id),
            summary=f"Saved transformation config '{clean_name}' v{next_ver} ({len(validated_rules)} rules) for mapping {mapping_id} by {actor['username']}.",
            created_at=now,
        )
        saved = repo.get_migration_transform_config(conn, tc_id)
    assert saved is not None
    return {**saved, "rules": validated_rules}


def list_transformation_configs(mapping_id: int, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = repo.list_migration_transform_configs(conn, mapping_id)
    return [{**r, "rules": json.loads(r.get("rules_json") or "[]")} for r in rows]


def preview_transformations(
    *,
    dataset_id: int,
    rules: list[dict[str, Any]],
    mapping_id: int | None = None,
    preview_limit: int = 20,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Generate a before/after preview on a copy of dataset records without saving."""
    try:
        validate_transformation_rules(rules)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    with get_connection(db_path) as conn:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset {dataset_id} not found.")
        mapping = repo.get_migration_mapping(conn, mapping_id) if mapping_id else None

    df, err = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds.get("sheet_name"))
    if err or df is None:
        raise ValidationError(err or "Failed to load source dataset.")

    work_df = df.copy(deep=True)
    if mapping is not None:
        for m in json.loads(mapping.get("mappings_json") or "[]"):
            scol = m.get("source_column")
            tcol = m.get("target_column")
            if scol and tcol and scol in work_df.columns and tcol not in work_df.columns:
                work_df[tcol] = work_df[scol]

    res = apply_transformations(work_df, rules, preview_limit=preview_limit)
    return {
        "preview_rows": res["preview_rows"],
        "transformation_errors": res["transformation_errors"],
        "transformation_warnings": res["transformation_warnings"],
        "rules_applied": res["rules_applied"],
    }


def run_dry_run_simulation(
    *,
    user_id: int,
    mapping_id: int,
    transform_config_id: int | None = None,
    numeric_control_columns: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Execute and persist a reproducible migration dry-run simulation."""
    now = _utc_now_iso()
    with get_connection(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        mapping_row = repo.get_migration_mapping(conn, mapping_id)
        if mapping_row is None:
            raise NotFoundError(f"Mapping {mapping_id} not found.")
        ds = repo.get_dataset_by_id(conn, int(mapping_row["source_dataset_id"]))
        if ds is None:
            raise NotFoundError(f"Source dataset {mapping_row['source_dataset_id']} not found.")
        schema_row = repo.get_migration_target_schema(conn, int(mapping_row["target_schema_id"]))
        if schema_row is None:
            raise NotFoundError(f"Target schema {mapping_row['target_schema_id']} not found.")
        src_cols = repo.get_dataset_columns(conn, int(ds["dataset_id"]))

        if transform_config_id is not None:
            tc_row = repo.get_migration_transform_config(conn, transform_config_id)
            if tc_row is None or int(tc_row["mapping_id"]) != int(mapping_id):
                raise NotFoundError(
                    f"Transformation config {transform_config_id} not found for mapping {mapping_id}."
                )
        else:
            tc_row = repo.get_current_transform_config_for_mapping(conn, mapping_id)

    df, load_err = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds.get("sheet_name"))
    if load_err or df is None:
        raise ValidationError(load_err or "Failed to load source dataset file.")

    # Auto-create baseline v1 empty transformation config if none existed yet
    if tc_row is None:
        tc_row = save_transformation_config(
            user_id=user_id,
            mapping_id=mapping_id,
            config_name="Default Baseline (No Transformations)",
            rules=[],
            db_path=db_path,
        )

    rules = json.loads(tc_row["rules_json"]) if isinstance(tc_row.get("rules_json"), str) else list(tc_row.get("rules") or [])
    target_schema = _decode_schema_row(schema_row)
    assert target_schema is not None
    mapping_defs = json.loads(mapping_row["mappings_json"])
    comp_keys = json.loads(mapping_row["composite_key_columns_json"])

    mapping_eval = evaluate_mapping(
        src_cols,
        target_schema["fields"],
        mapping_defs,
        composite_key_columns=comp_keys,
        transformation_targets={str(r.get("target_column")) for r in rules if r.get("enabled", True)},
    )

    sim_result = run_migration_simulation(
        source_df=df,
        dataset_name=str(ds.get("logical_name") or ds.get("original_filename") or f"Dataset {ds['dataset_id']}"),
        dataset_version=int(ds["version_number"]),
        target_schema=target_schema,
        mapping_eval=mapping_eval,
        transform_rules=rules,
        numeric_control_columns=numeric_control_columns,
    )

    config_snapshot = {
        "mapping_id": int(mapping_row["mapping_id"]),
        "mapping_code": mapping_row["mapping_code"],
        "mapping_version": int(mapping_row["version_number"]),
        "mapping_approval_status": mapping_row["approval_status"],
        "transform_config_id": int(tc_row["transform_config_id"]),
        "transform_version": int(tc_row["version_number"]),
        "target_schema_id": int(target_schema["target_schema_id"]),
        "target_schema_name": target_schema["schema_name"],
        "mappings": mapping_eval["evaluated_mappings"],
        "composite_key_columns": mapping_eval["composite_key_columns"],
        "transform_rules": rules,
    }

    with transaction(db_path) as conn:
        sim_id = repo.insert_migration_simulation(
            conn,
            source_dataset_id=int(ds["dataset_id"]),
            mapping_id=int(mapping_row["mapping_id"]),
            transform_config_id=int(tc_row["transform_config_id"]),
            source_snapshot_hash=str(ds["file_hash_sha256"]),
            config_snapshot_json=json.dumps(config_snapshot),
            total_source_rows=int(sim_result["total_source_rows"]),
            valid_count=int(sim_result["valid_count"]),
            warning_count=int(sim_result["warning_count"]),
            rejected_count=int(sim_result["rejected_count"]),
            output_count=int(sim_result["output_count"]),
            transformation_error_count=int(sim_result["transformation_error_count"]),
            duplicate_target_key_count=int(sim_result["duplicate_target_key_count"]),
            validation_success_pct=sim_result["validation_success_pct"],
            reconciliation_status=str(sim_result["reconciliation_status"]),
            reconciliation_json=json.dumps(sim_result["reconciliation"]),
            summary_json=json.dumps(sim_result["summary"]),
            transformed_valid_json=json.dumps(sim_result["valid_records"]),
            transformed_warning_json=json.dumps(sim_result["warning_records"]),
            rejected_records_json=json.dumps(sim_result["rejected_records"]),
            executed_by=user_id,
            executed_at=now,
        )
        repo.insert_migration_exceptions_bulk(
            conn,
            simulation_id=sim_id,
            exceptions=sim_result["exceptions"],
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="RUN_MIGRATION_SIMULATION",
            entity_type="migration_simulation",
            entity_id=str(sim_id),
            summary=(
                f"Dry run on '{ds.get('logical_name') or ds['dataset_id']}' v{ds['version_number']} "
                f"by {actor['username']}: {sim_result['valid_count']} valid, "
                f"{sim_result['warning_count']} warnings, {sim_result['rejected_count']} rejected "
                f"(Recon: {sim_result['reconciliation_status']})."
            ),
            created_at=now,
        )

    return get_simulation_details(sim_id, db_path=db_path)


def list_simulations(
    *,
    source_dataset_id: int | None = None,
    mapping_id: int | None = None,
    limit: int = 50,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        return repo.list_migration_simulations(
            conn,
            source_dataset_id=source_dataset_id,
            mapping_id=mapping_id,
            limit=limit,
        )


def get_simulation_details(simulation_id: int, *, db_path: Path | None = None) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        row = repo.get_migration_simulation(conn, simulation_id)
        if row is None:
            raise NotFoundError(f"Migration simulation {simulation_id} not found.")
        exceptions = repo.list_migration_exceptions(conn, simulation_id=simulation_id, limit=1000)
    out = dict(row)
    out["reconciliation"] = json.loads(out.get("reconciliation_json") or "{}")
    out["summary"] = json.loads(out.get("summary_json") or "{}")
    out["config_snapshot"] = json.loads(out.get("config_snapshot_json") or "{}")
    out["valid_records"] = json.loads(out.get("transformed_valid_json") or "[]")
    out["warning_records"] = json.loads(out.get("transformed_warning_json") or "[]")
    out["rejected_records"] = json.loads(out.get("rejected_records_json") or "[]")
    out["exceptions"] = exceptions
    return out


def list_exceptions(
    *,
    simulation_id: int | None = None,
    severity: str | None = None,
    review_status: str | None = None,
    record_outcome: str | None = None,
    limit: int = 500,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        return repo.list_migration_exceptions(
            conn,
            simulation_id=simulation_id,
            severity=severity,
            review_status=review_status,
            record_outcome=record_outcome,
            limit=limit,
        )


def update_exception_review(
    *,
    user_id: int,
    exception_id: int,
    review_status: str,
    reviewer_notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update review status & notes on a migration exception.

    CRITICAL INVARIANT: Never modifies parent simulation record counts or percentages.
    """
    if review_status not in EXCEPTION_REVIEW_STATUSES:
        raise ValidationError(
            f"Invalid review_status '{review_status}'. Allowed: {sorted(EXCEPTION_REVIEW_STATUSES)}"
        )
    notes = str(reviewer_notes or "").strip()
    if review_status in {"Resolved", "Accepted Risk"} and not notes:
        raise ValidationError(f"Reviewer notes are required when marking an exception as '{review_status}'.")

    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "review_migration_exceptions")
        ex = repo.get_migration_exception(conn, exception_id)
        if ex is None:
            raise NotFoundError(f"Migration exception {exception_id} not found.")
        prev_status = ex["review_status"]
        repo.update_migration_exception_review(
            conn,
            exception_id=exception_id,
            review_status=review_status,
            reviewer_notes=notes or ex.get("reviewer_notes"),
            reviewed_by=user_id,
            reviewed_at=now,
        )
        repo.insert_migration_exception_history(
            conn,
            exception_id=exception_id,
            previous_status=prev_status,
            new_status=review_status,
            reviewer_id=user_id,
            notes=notes,
            reviewed_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="REVIEW_MIGRATION_EXCEPTION",
            entity_type="migration_exception",
            entity_id=str(exception_id),
            summary=(
                f"Exception #{exception_id} ({ex['record_reference']}) status "
                f"'{prev_status}' -> '{review_status}' by {actor['username']}."
            ),
            created_at=now,
        )
        updated = repo.get_migration_exception(conn, exception_id)
    assert updated is not None
    return updated


def get_exception_history(exception_id: int, *, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        return repo.list_migration_exception_history(conn, exception_id)


def create_migration_batch(
    *,
    user_id: int,
    simulation_id: int,
    batch_name: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Register a migration batch from a completed dry-run simulation."""
    clean_name = str(batch_name or "").strip()
    if not clean_name:
        raise ValidationError("batch_name is required.")
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        sim = repo.get_migration_simulation(conn, simulation_id)
        if sim is None:
            raise NotFoundError(f"Simulation {simulation_id} not found.")
        batch_code = f"BATCH_{simulation_id}_{uuid.uuid4().hex[:6].upper()}"
        batch_id = repo.insert_migration_batch(
            conn,
            batch_code=batch_code,
            batch_name=clean_name,
            source_dataset_id=int(sim["source_dataset_id"]),
            source_version=int(sim["source_dataset_version"]),
            target_system=str(sim["target_system"]),
            target_entity=str(sim["target_entity"]),
            mapping_id=int(sim["mapping_id"]),
            mapping_version=int(sim["mapping_version"]),
            transform_config_id=int(sim["transform_config_id"]),
            transform_version=int(sim["transform_version"]),
            simulation_id=simulation_id,
            execution_status="Draft",
            created_by=user_id,
            created_at=now,
            updated_at=now,
        )
        repo.insert_migration_batch_history(
            conn,
            batch_id=batch_id,
            previous_status=None,
            new_status="Draft",
            actor_user_id=user_id,
            notes=f"Batch created from simulation #{simulation_id}.",
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="CREATE_MIGRATION_BATCH",
            entity_type="migration_batch",
            entity_id=str(batch_id),
            summary=f"Created migration batch '{clean_name}' ({batch_code}) from simulation #{simulation_id} by {actor['username']}.",
            created_at=now,
        )
        created = repo.get_migration_batch(conn, batch_id)
    assert created is not None
    return created


def submit_batch_for_review(
    *,
    user_id: int,
    batch_id: int,
    notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "configure_migration")
        batch = repo.get_migration_batch(conn, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found.")
        if batch["execution_status"] != "Draft":
            raise ValidationError(
                f"Only Draft batches can be submitted for review (current: {batch['execution_status']})."
            )
        repo.update_migration_batch_status(
            conn,
            batch_id=batch_id,
            execution_status="Pending Review",
            approved_by=None,
            approved_at=None,
            decision_notes=notes or "Submitted for export approval.",
            updated_at=now,
        )
        repo.insert_migration_batch_history(
            conn,
            batch_id=batch_id,
            previous_status="Draft",
            new_status="Pending Review",
            actor_user_id=user_id,
            notes=notes or "Submitted for governance review.",
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="SUBMIT_MIGRATION_BATCH",
            entity_type="migration_batch",
            entity_id=str(batch_id),
            summary=f"Submitted batch '{batch['batch_name']}' for export review ({actor['username']}).",
            created_at=now,
        )
        updated = repo.get_migration_batch(conn, batch_id)
    assert updated is not None
    return updated


def approve_batch_for_export(
    *,
    user_id: int,
    batch_id: int,
    decision_notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Approve a batch for export package generation (Admin or Data Steward only)."""
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "approve_governance")
        batch = repo.get_migration_batch(conn, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found.")
        if batch["mapping_approval_status"] != "Approved":
            raise ValidationError(
                f"Cannot approve batch for export: linked mapping v{batch['mapping_version']} "
                f"status is '{batch['mapping_approval_status']}' (must be 'Approved')."
            )
        if batch["execution_status"] not in {"Pending Review", "Draft"}:
            raise ValidationError(
                f"Batch '{batch['batch_name']}' status '{batch['execution_status']}' cannot transition to Approved for Export."
            )
        if int(batch.get("valid_count", 0)) + int(batch.get("warning_count", 0)) == 0:
            raise ValidationError(
                "Cannot approve batch for export when simulation produced zero valid/warning output records."
            )

        prev = batch["execution_status"]
        note = str(decision_notes or "").strip() or "Approved for migration export package generation."
        repo.update_migration_batch_status(
            conn,
            batch_id=batch_id,
            execution_status="Approved for Export",
            approved_by=user_id,
            approved_at=now,
            decision_notes=note,
            updated_at=now,
        )
        repo.insert_migration_batch_history(
            conn,
            batch_id=batch_id,
            previous_status=prev,
            new_status="Approved for Export",
            actor_user_id=user_id,
            notes=note,
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="APPROVE_MIGRATION_BATCH",
            entity_type="migration_batch",
            entity_id=str(batch_id),
            summary=f"Approved migration batch '{batch['batch_name']}' for export by {actor['username']}.",
            created_at=now,
        )
        updated = repo.get_migration_batch(conn, batch_id)
    assert updated is not None
    return updated


def fail_migration_batch(
    *,
    user_id: int,
    batch_id: int,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise ValidationError("Failure/rejection reason is required.")
    now = _utc_now_iso()
    with transaction(db_path) as conn:
        actor = _authorize_actor(conn, user_id, "approve_governance")
        batch = repo.get_migration_batch(conn, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found.")
        prev = batch["execution_status"]
        repo.update_migration_batch_status(
            conn,
            batch_id=batch_id,
            execution_status="Failed",
            approved_by=user_id,
            approved_at=now,
            decision_notes=clean_reason,
            updated_at=now,
        )
        repo.insert_migration_batch_history(
            conn,
            batch_id=batch_id,
            previous_status=prev,
            new_status="Failed",
            actor_user_id=user_id,
            notes=clean_reason,
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=user_id,
            action_type="FAIL_MIGRATION_BATCH",
            entity_type="migration_batch",
            entity_id=str(batch_id),
            summary=f"Marked migration batch '{batch['batch_name']}' Failed ({actor['username']}): {clean_reason}",
            created_at=now,
        )
        updated = repo.get_migration_batch(conn, batch_id)
    assert updated is not None
    return updated


def list_batches(*, execution_status: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        return repo.list_migration_batches(conn, execution_status=execution_status)


def get_batch_details(batch_id: int, *, db_path: Path | None = None) -> dict[str, Any]:
    with get_connection(db_path) as conn:
        batch = repo.get_migration_batch(conn, batch_id)
        if batch is None:
            raise NotFoundError(f"Batch {batch_id} not found.")
        history = repo.list_migration_batch_history(conn, batch_id)
        exports = repo.list_migration_export_logs(conn, batch_id=batch_id)
    return {
        "batch": batch,
        "history": history,
        "exports": exports,
    }
