"""Orchestration service for explainable dataset classification and human review."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import DATA_CATEGORIES, get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction
from engines.classification import ClassificationInput, classify_dataset

logger = get_logger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _authorize_actor(conn: sqlite3.Connection, user_id: int, required_permission: str) -> dict[str, Any]:
    """Verify active user identity and RBAC permission without exposing credentials."""
    user = repo.get_user_by_id(conn, user_id)
    if user is None or int(user["is_active"]) != 1:
        raise AuthorizationError("Active authenticated user account is required.")
    if not has_permission(user["role"], required_permission):
        raise AuthorizationError(
            f"Role '{user['role']}' is not authorized to perform '{required_permission}'."
        )
    return user


def _hydrate_classification_record(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    hydrated = dict(record)
    hydrated["category_scores"] = json.loads(hydrated["category_scores_json"])
    evidence_payload = json.loads(hydrated["evidence_json"])
    hydrated["positive_evidence"] = evidence_payload.get("positive_evidence", [])
    hydrated["contradictory_evidence"] = evidence_payload.get("contradictory_evidence", [])
    hydrated["alternatives"] = evidence_payload.get("alternatives", [])
    hydrated["signal_breakdown"] = evidence_payload.get("signal_breakdown", {})
    hydrated["confidence_breakdown"] = evidence_payload.get("confidence_breakdown", {})
    return hydrated


def classify_and_save_dataset(
    dataset_id: int,
    *,
    actor_user_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Generate and persist a Pending Review classification recommendation for a dataset."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        actor = _authorize_actor(conn, actor_user_id, "classify")
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} does not exist.")

        columns = repo.get_dataset_columns(conn, dataset_id)
        metadata = repo.get_metadata(conn, dataset_id) or {}
        rel_summary = repo.get_relationship_summary(conn, dataset_id)
        bkeys = json.loads(ds.get("business_key_columns_json") or "[]")

        rec = classify_dataset(
            ClassificationInput(
                dataset_name=ds["logical_name"],
                original_filename=ds["original_filename"],
                row_count=int(ds["row_count"]),
                column_count=int(ds["column_count"]),
                columns=columns,
                business_key_columns=bkeys,
                metadata=metadata,
                relationship_summary=rel_summary,
            )
        )

        evidence_payload = {
            "is_ambiguous": rec.is_ambiguous,
            "positive_evidence": rec.positive_evidence,
            "contradictory_evidence": rec.contradictory_evidence,
            "alternatives": rec.alternatives,
            "signal_breakdown": rec.signal_breakdown,
            "confidence_breakdown": rec.confidence_breakdown,
        }

        saved = repo.upsert_classification_recommendation(
            conn,
            dataset_id=dataset_id,
            recommended_category=rec.recommended_category,
            confidence_score=rec.confidence_score,
            category_scores_json=json.dumps(rec.category_scores),
            evidence_json=json.dumps(evidence_payload),
            explanation=rec.explanation,
            engine_version=rec.engine_version,
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="CLASSIFY_DATASET",
            entity_type="classification",
            entity_id=str(saved["classification_id"]),
            summary=(
                f"Recommended '{rec.recommended_category}' ({rec.confidence_score:.1f}%) "
                f"for '{ds['logical_name']}' v{ds['version_number']} (Pending Review)"
            ),
            created_at=now,
        )

    logger.info(
        "Classified dataset_id=%d -> %s (%.1f%%, Pending Review)",
        dataset_id,
        rec.recommended_category,
        rec.confidence_score,
    )
    return _hydrate_classification_record(saved)  # type: ignore[return-value]


def confirm_classification(
    dataset_id: int,
    *,
    reviewer_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Confirm the AI classification recommendation as final approved category."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        existing = repo.get_classification(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"No classification exists for dataset_id={dataset_id}.")

        updated = repo.update_classification_decision(
            conn,
            dataset_id=dataset_id,
            review_status="Confirmed",
            final_category=existing["recommended_category"],
            reviewer_id=reviewer["user_id"],
            override_reason=None,
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="CONFIRM_CLASSIFICATION",
            entity_type="classification",
            entity_id=str(updated["classification_id"]),
            summary=(
                f"Confirmed classification '{updated['final_category']}' "
                f"for dataset_id={dataset_id}"
            ),
            created_at=now,
        )
    return _hydrate_classification_record(updated)  # type: ignore[return-value]


def override_classification(
    dataset_id: int,
    *,
    reviewer_id: int,
    new_category: str,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Override the recommended category with a mandatory human justification."""
    if new_category not in DATA_CATEGORIES:
        raise ValidationError(
            f"Invalid classification category '{new_category}'. Allowed: {', '.join(DATA_CATEGORIES)}."
        )
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise ValidationError("A meaningful override reason (at least 3 characters) is required.")

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        existing = repo.get_classification(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"No classification exists for dataset_id={dataset_id}.")

        updated = repo.update_classification_decision(
            conn,
            dataset_id=dataset_id,
            review_status="Overridden",
            final_category=new_category,
            reviewer_id=reviewer["user_id"],
            override_reason=clean_reason,
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="OVERRIDE_CLASSIFICATION",
            entity_type="classification",
            entity_id=str(updated["classification_id"]),
            summary=(
                f"Overrode classification from '{existing['recommended_category']}' "
                f"to '{new_category}' for dataset_id={dataset_id}"
            ),
            created_at=now,
        )
    return _hydrate_classification_record(updated)  # type: ignore[return-value]


def reject_classification(
    dataset_id: int,
    *,
    reviewer_id: int,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reject the recommended classification while preserving full classification history."""
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise ValidationError("A rejection reason (at least 3 characters) is required.")

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        existing = repo.get_classification(conn, dataset_id)
        if existing is None:
            raise NotFoundError(f"No classification exists for dataset_id={dataset_id}.")

        updated = repo.update_classification_decision(
            conn,
            dataset_id=dataset_id,
            review_status="Rejected",
            final_category=None,
            reviewer_id=reviewer["user_id"],
            override_reason=clean_reason,
            now=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="REJECT_CLASSIFICATION",
            entity_type="classification",
            entity_id=str(updated["classification_id"]),
            summary=(
                f"Rejected classification '{existing['recommended_category']}' "
                f"for dataset_id={dataset_id}"
            ),
            created_at=now,
        )
    return _hydrate_classification_record(updated)  # type: ignore[return-value]


def get_dataset_classification(dataset_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_connection(db_path or DB_PATH)
    try:
        return _hydrate_classification_record(repo.get_classification(conn, dataset_id))
    finally:
        conn.close()


def get_classification_history(dataset_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        return repo.get_classification_history(conn, dataset_id)
    finally:
        conn.close()


def list_classifications(db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        return repo.list_current_classifications(conn)
    finally:
        conn.close()
