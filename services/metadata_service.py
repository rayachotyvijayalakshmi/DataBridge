"""Orchestration service for centralized Metadata Catalogue and governance workflows."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction
from engines.metadata_catalogue import (
    METADATA_LIFECYCLE_STATUSES,
    METADATA_SENSITIVITIES,
    TRACKED_DATASET_METADATA_FIELDS,
    calculate_metadata_completeness,
    diff_metadata_versions,
)

logger = get_logger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _authorize_actor(conn: sqlite3.Connection, user_id: int, required_permission: str) -> dict[str, Any]:
    user = repo.get_user_by_id(conn, user_id)
    if user is None or int(user["is_active"]) != 1:
        raise AuthorizationError("Active authenticated user account is required.")
    if not has_permission(user["role"], required_permission):
        raise AuthorizationError(
            f"Role '{user['role']}' is not authorized to perform '{required_permission}'."
        )
    return user


def _hydrate_metadata(record: dict[str, Any] | None, required_fields: list[str]) -> dict[str, Any] | None:
    if record is None:
        return None
    item = dict(record)
    item["inherited_fields"] = json.loads(item.get("inherited_fields_json") or "[]")
    item["edited_fields"] = json.loads(item.get("edited_fields_json") or "[]")
    comp = calculate_metadata_completeness(item, required_fields)
    item["completeness_report"] = {
        "completeness_score": comp.completeness_score,
        "mandatory_populated": comp.mandatory_populated,
        "mandatory_total": comp.mandatory_total,
        "missing_mandatory_fields": comp.missing_mandatory_fields,
        "optional_populated": comp.optional_populated,
        "optional_total": comp.optional_total,
        "missing_optional_fields": comp.missing_optional_fields,
        "is_valid_for_approval": comp.is_valid_for_approval,
    }
    return item


def get_dataset_metadata_bundle(dataset_id: int, db_path: Path | None = None) -> dict[str, Any]:
    """Return full dataset metadata, completeness report, column catalogue, and classification."""
    conn = get_connection(db_path or DB_PATH)
    try:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} not found.")
        req_fields = repo.get_metadata_required_fields(conn)
        meta = _hydrate_metadata(repo.get_metadata(conn, dataset_id), req_fields)
        cols = repo.get_dataset_columns(conn, dataset_id)
        for c in cols:
            c["allowed_values"] = json.loads(c.get("allowed_values_json") or "[]")
        cls = repo.get_classification(conn, dataset_id)
        return {
            "dataset": ds,
            "metadata": meta,
            "columns": cols,
            "classification": cls,
        }
    finally:
        conn.close()


def propose_or_update_metadata(
    dataset_id: int,
    *,
    actor_user_id: int,
    updates: dict[str, Any],
    submit_for_review: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update dataset metadata, track inherited vs edited fields, and optionally submit for approval."""
    if "sensitivity" in updates and updates["sensitivity"] not in METADATA_SENSITIVITIES:
        raise ValidationError(f"Invalid sensitivity '{updates['sensitivity']}'.")
    if "dataset_status" in updates and updates["dataset_status"] not in METADATA_LIFECYCLE_STATUSES:
        raise ValidationError(f"Invalid lifecycle status '{updates['dataset_status']}'.")

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        actor = _authorize_actor(conn, actor_user_id, "edit_metadata")
        existing = repo.get_metadata(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"Metadata for dataset_id={dataset_id} not found.")

        req_fields = repo.get_metadata_required_fields(conn)
        merged = dict(existing)
        changed_keys: list[str] = []
        for k, v in updates.items():
            if k in TRACKED_DATASET_METADATA_FIELDS:
                merged[k] = "" if v is None else str(v).strip()
                changed_keys.append(k)

        prev_inherited = set(json.loads(existing.get("inherited_fields_json") or "[]"))
        prev_edited = set(json.loads(existing.get("edited_fields_json") or "[]"))
        new_edited = prev_edited | set(changed_keys)
        new_inherited = prev_inherited - set(changed_keys)

        comp = calculate_metadata_completeness(merged, req_fields)
        if submit_for_review and not comp.is_valid_for_approval:
            raise ValidationError(
                "Cannot submit metadata for review; missing mandatory fields: "
                + ", ".join(comp.missing_mandatory_fields)
            )

        next_status = "Pending Review" if submit_for_review else "Draft"
        event_type = "SUBMITTED" if submit_for_review else "UPDATED"

        updated = repo.update_dataset_metadata_fields(
            conn,
            dataset_id=dataset_id,
            updates={k: merged[k] for k in changed_keys},
            approval_status=next_status,
            completeness_score=comp.completeness_score,
            inherited_fields=sorted(new_inherited),
            edited_fields=sorted(new_edited),
            updated_by=actor["user_id"],
            updated_at=now,
            event_type=event_type,
            reason="Submitted for governance review" if submit_for_review else "Updated dataset metadata",
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="SUBMIT_METADATA" if submit_for_review else "UPDATE_METADATA",
            entity_type="metadata",
            entity_id=str(updated["metadata_id"]),
            summary=(
                f"{'Submitted' if submit_for_review else 'Updated'} metadata for dataset_id={dataset_id} "
                f"(completeness={comp.completeness_score}%, status='{next_status}')"
            ),
            created_at=now,
        )
        return _hydrate_metadata(updated, req_fields)  # type: ignore[return-value]


def update_column_catalogue_metadata(
    dataset_id: int,
    column_id: int,
    *,
    actor_user_id: int,
    updates: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update column-level catalogue metadata (business name, technical desc, keys, constraints)."""
    if "column_sensitivity" in updates and updates["column_sensitivity"] not in METADATA_SENSITIVITIES:
        raise ValidationError(f"Invalid column sensitivity '{updates['column_sensitivity']}'.")

    normalized: dict[str, Any] = {}
    for k, v in updates.items():
        if k == "allowed_values":
            normalized["allowed_values_json"] = json.dumps(list(v or []))
        elif k in ("is_required", "is_primary_key", "is_foreign_key", "is_business_key", "is_unique_constraint"):
            normalized[k] = 1 if bool(v) else 0
        else:
            normalized[k] = v

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        actor = _authorize_actor(conn, actor_user_id, "edit_metadata")
        meta = repo.get_metadata(conn, dataset_id)
        if meta is None:
            raise NotFoundError(f"Dataset ID {dataset_id} metadata not found.")

        updated_col = repo.update_column_catalogue_fields(
            conn,
            column_id=column_id,
            updates=normalized,
            updated_by=actor["user_id"],
            updated_at=now,
        )
        if updated_col is None or int(updated_col["dataset_id"]) != dataset_id:
            raise NotFoundError(f"Column ID {column_id} not found on dataset_id={dataset_id}.")

        repo.insert_metadata_history(
            conn,
            metadata_id=int(meta["metadata_id"]),
            dataset_id=dataset_id,
            event_type="COLUMN_UPDATED",
            approval_status=meta["approval_status"],
            changed_fields=[f"column:{updated_col['column_name']}"],
            snapshot={"column": updated_col["column_name"], "updates": sorted(normalized.keys())},
            actor_user_id=actor["user_id"],
            reason=f"Updated column catalogue for '{updated_col['column_name']}'",
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="UPDATE_COLUMN_METADATA",
            entity_type="dataset_column",
            entity_id=str(column_id),
            summary=f"Updated column catalogue '{updated_col['column_name']}' on dataset_id={dataset_id}",
            created_at=now,
        )
        updated_col["allowed_values"] = json.loads(updated_col.get("allowed_values_json") or "[]")
        return updated_col


def approve_metadata(
    dataset_id: int,
    *,
    reviewer_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Approve dataset metadata after verifying mandatory metadata completeness (Admin/Data Steward)."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        existing = repo.get_metadata(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"Metadata for dataset_id={dataset_id} not found.")

        req_fields = repo.get_metadata_required_fields(conn)
        comp = calculate_metadata_completeness(existing, req_fields)
        if not comp.is_valid_for_approval:
            raise ValidationError(
                "Cannot approve metadata; missing mandatory field(s): "
                + ", ".join(comp.missing_mandatory_fields)
            )

        updated = repo.update_metadata_governance_decision(
            conn,
            dataset_id=dataset_id,
            approval_status="Approved",
            reviewer_id=reviewer["user_id"],
            reason="Metadata approved by governance reviewer",
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="APPROVE_METADATA",
            entity_type="metadata",
            entity_id=str(updated["metadata_id"]),
            summary=f"Approved metadata for dataset_id={dataset_id}",
            created_at=now,
        )
        return _hydrate_metadata(updated, req_fields)  # type: ignore[return-value]


def reject_metadata(
    dataset_id: int,
    *,
    reviewer_id: int,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reject dataset metadata with a mandatory reason (Admin/Data Steward)."""
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise ValidationError("A rejection reason (at least 3 characters) is required.")

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        existing = repo.get_metadata(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"Metadata for dataset_id={dataset_id} not found.")
        req_fields = repo.get_metadata_required_fields(conn)

        updated = repo.update_metadata_governance_decision(
            conn,
            dataset_id=dataset_id,
            approval_status="Rejected",
            reviewer_id=reviewer["user_id"],
            reason=clean_reason,
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="REJECT_METADATA",
            entity_type="metadata",
            entity_id=str(updated["metadata_id"]),
            summary=f"Rejected metadata for dataset_id={dataset_id}",
            created_at=now,
        )
        return _hydrate_metadata(updated, req_fields)  # type: ignore[return-value]


def configure_mandatory_metadata_fields(
    mandatory_fields: list[str],
    *,
    actor_user_id: int,
    db_path: Path | None = None,
) -> list[str]:
    """Configure mandatory metadata fields (Admin only)."""
    clean = [f.strip() for f in mandatory_fields if f.strip() in TRACKED_DATASET_METADATA_FIELDS]
    if not clean:
        raise ValidationError("At least one valid mandatory metadata field must be configured.")
    now = _utc_now_iso()
    with transaction(db_path or DB_PATH) as conn:
        actor = _authorize_actor(conn, actor_user_id, "manage_settings")
        repo.update_scoring_config(
            conn,
            config_key="metadata_required_fields",
            config_value=clean,  # type: ignore[arg-type]
            updated_by=actor["user_id"],
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="CONFIGURE_METADATA_FIELDS",
            entity_type="scoring_config",
            entity_id="metadata_required_fields",
            summary=f"Updated mandatory metadata fields to {clean}",
            created_at=now,
        )
    return clean


def search_catalogue(
    *,
    query: str | None = None,
    business_domain: str | None = None,
    classification_category: str | None = None,
    business_owner: str | None = None,
    lifecycle_status: str | None = None,
    approval_status: str | None = None,
    current_only: bool = True,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        req_fields = repo.get_metadata_required_fields(conn)
        rows = repo.search_metadata_catalogue(
            conn,
            query=query,
            business_domain=business_domain,
            classification_category=classification_category,
            business_owner=business_owner,
            lifecycle_status=lifecycle_status,
            approval_status=approval_status,
            current_only=current_only,
        )
        return [_hydrate_metadata(r, req_fields) for r in rows]  # type: ignore[misc]
    finally:
        conn.close()


def compare_metadata_versions(
    dataset_id_a: int,
    dataset_id_b: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compare dataset-level and column-level metadata across two dataset versions."""
    conn = get_connection(db_path or DB_PATH)
    try:
        meta_a = repo.get_metadata(conn, dataset_id_a)
        meta_b = repo.get_metadata(conn, dataset_id_b)
        if meta_a is None or meta_b is None:
            raise NotFoundError("Both dataset versions must exist to compare metadata.")
        cols_a = repo.get_dataset_columns(conn, dataset_id_a)
        cols_b = repo.get_dataset_columns(conn, dataset_id_b)
        return diff_metadata_versions(meta_a, meta_b, cols_a, cols_b)
    finally:
        conn.close()


def get_metadata_history(dataset_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.get_metadata_history(conn, dataset_id)
        for r in rows:
            r["changed_fields"] = json.loads(r["changed_fields_json"])
            r["snapshot"] = json.loads(r["snapshot_json"])
        return rows
    finally:
        conn.close()
