"""Orchestration service for Migration Readiness Assessments and Recommendations."""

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
from engines.metadata_catalogue import calculate_metadata_completeness
from engines.migration_readiness import MigrationReadinessInput, evaluate_migration_readiness

logger = get_logger(__name__)

RECOMMENDATION_STATUSES: tuple[str, ...] = (
    "Open",
    "In Progress",
    "Completed",
    "Accepted Risk",
)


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


def _hydrate_readiness(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    item = dict(record)
    item["blocking_issues"] = json.loads(item["blocking_issues_json"])
    item["warnings"] = json.loads(item["warnings_json"])
    item["required_actions"] = json.loads(item["required_actions_json"])
    item["evidence"] = json.loads(item["evidence_json"])
    return item


def assess_migration_readiness(
    dataset_id: int,
    *,
    actor_user_id: int,
    target_system: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Evaluate overall migration readiness and generate recommendations for a dataset version."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        actor = _authorize_actor(conn, actor_user_id, "run_quality")
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} not found.")

        meta = repo.get_metadata(conn, dataset_id)
        req_fields = repo.get_metadata_required_fields(conn)
        comp_rep = calculate_metadata_completeness(meta or {}, req_fields)
        comp_dict = {
            "completeness_score": comp_rep.completeness_score,
            "missing_mandatory_fields": comp_rep.missing_mandatory_fields,
            "is_valid_for_approval": comp_rep.is_valid_for_approval,
        }

        qa = repo.get_latest_quality_assessment(conn, dataset_id)
        if qa is not None:
            qa["evidence"] = json.loads(qa["evidence_json"])

        cls = repo.get_classification(conn, dataset_id)
        rels = repo.list_relationships(conn, dataset_id=dataset_id)
        cols_meta = repo.get_dataset_columns(conn, dataset_id)
        bkeys = json.loads(ds.get("business_key_columns_json") or "[]")
        resolved_target = (
            target_system
            if target_system is not None
            else (meta.get("target_system") if meta else "Target ERP")
        )

        result = evaluate_migration_readiness(
            MigrationReadinessInput(
                dataset_id=dataset_id,
                dataset_name=ds["logical_name"],
                dataset_version=int(ds["version_number"]),
                row_count=int(ds["row_count"]),
                target_system=str(resolved_target or ""),
                business_key_columns=bkeys,
                quality_assessment=qa,
                metadata=meta,
                metadata_completeness=comp_dict,
                classification=cls,
                relationships=rels,
                columns_meta=cols_meta,
            )
        )

        readiness_id = repo.save_migration_readiness_assessment(
            conn,
            result=result,
            assessed_by=actor["user_id"],
            assessed_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="ASSESS_MIGRATION_READINESS",
            entity_type="migration_readiness",
            entity_id=str(readiness_id),
            summary=(
                f"Assessed migration readiness for '{ds['logical_name']}' v{ds['version_number']}: "
                f"outcome='{result.readiness_outcome}', score={result.overall_readiness_score}"
            ),
            created_at=now,
        )
        saved = repo.get_migration_readiness_by_id(conn, readiness_id)

    hydrated = _hydrate_readiness(saved)
    assert hydrated is not None
    hydrated["recommendations"] = get_recommendations(dataset_id=dataset_id, db_path=target_db)
    return hydrated


def get_latest_readiness(dataset_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_connection(db_path or DB_PATH)
    try:
        return _hydrate_readiness(repo.get_latest_migration_readiness(conn, dataset_id))
    finally:
        conn.close()


def get_recommendations(
    *,
    dataset_id: int | None = None,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.list_migration_recommendations(conn, dataset_id=dataset_id, status=status)
        for r in rows:
            r["evidence"] = json.loads(r["evidence_json"])
        return rows
    finally:
        conn.close()


def update_recommendation_status(
    mig_rec_id: int,
    *,
    actor_user_id: int,
    new_status: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update status of a migration recommendation (Accepted Risk requires Admin/Data Steward)."""
    if new_status not in RECOMMENDATION_STATUSES:
        raise ValidationError(
            f"Invalid recommendation status '{new_status}'. Allowed: {', '.join(RECOMMENDATION_STATUSES)}."
        )

    perm = "approve_governance" if new_status == "Accepted Risk" else "edit_metadata"
    now = _utc_now_iso()
    with transaction(db_path or DB_PATH) as conn:
        actor = _authorize_actor(conn, actor_user_id, perm)
        updated = repo.update_migration_recommendation_status(
            conn,
            mig_rec_id=mig_rec_id,
            new_status=new_status,
            updated_by=actor["user_id"],
            updated_at=now,
        )
        if updated is None:
            raise NotFoundError(f"Migration recommendation ID {mig_rec_id} not found.")
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="UPDATE_MIGRATION_RECOMMENDATION",
            entity_type="migration_recommendation",
            entity_id=str(mig_rec_id),
            summary=f"Updated recommendation_id={mig_rec_id} status to '{new_status}'",
            created_at=now,
        )
        updated["evidence"] = json.loads(updated["evidence_json"])
        return updated
