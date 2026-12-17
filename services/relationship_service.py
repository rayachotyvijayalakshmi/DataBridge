"""Orchestration service for Relationship Discovery, Validation, and Governance."""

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
from engines.ingestion import load_dataframe
from engines.relationship_validation import (
    RELATIONSHIP_TYPES,
    DatasetRelationCandidateInput,
    _parse_column_list,
    discover_candidate_relationships,
    score_relationship_proposal,
    validate_relationship,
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


def _hydrate_relationship(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    item = dict(record)
    item["evidence"] = json.loads(item.get("evidence_json") or "{}")
    # Expose discovery/proposal confidence and measured Referential Integrity separately for UI consumers
    item["discovery_confidence_score"] = item.get("confidence_score")
    ri_pct = item.get("match_rate_pct")
    item["referential_integrity_pct"] = ri_pct
    if ri_pct is None:
        item["referential_integrity_status"] = "Not Assessed"
    elif float(ri_pct) == 100.0 and int(item.get("orphan_count") or 0) == 0:
        item["referential_integrity_status"] = "Valid (100%)"
    else:
        item["referential_integrity_status"] = f"Orphans Found ({int(item.get('orphan_count') or 0)})"
    p_cols = _parse_column_list(str(item.get("parent_column") or ""))
    c_cols = _parse_column_list(str(item.get("child_column") or ""))
    item["parent_columns"] = p_cols
    item["child_columns"] = c_cols
    item["is_composite_key"] = len(p_cols) > 1
    return item


def discover_and_stage_relationships(
    *,
    actor_user_id: int,
    dataset_ids: list[int] | None = None,
    min_confidence: float = 50.0,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Discover potential relationships across datasets and persist as 'Pending Confirmation'."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        _authorize_actor(conn, actor_user_id, "manage_relationships")
        if dataset_ids:
            ds_rows = [repo.get_dataset_by_id(conn, did) for did in dataset_ids]
            ds_rows = [d for d in ds_rows if d is not None]
        else:
            ds_rows = repo.list_current_datasets(conn)

        candidate_inputs: list[DatasetRelationCandidateInput] = []
        for ds in ds_rows:
            did = int(ds["dataset_id"])
            cols = repo.get_dataset_columns(conn, did)
            cls = repo.get_classification(conn, did)
            cls_cat = (cls.get("final_category") or cls.get("recommended_category")) if cls else None
            bkeys = json.loads(ds.get("business_key_columns_json") or "[]")
            df, _ = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds["sheet_name"])
            candidate_inputs.append(
                DatasetRelationCandidateInput(
                    dataset_id=did,
                    logical_dataset_id=int(ds["logical_dataset_id"]),
                    dataset_name=str(ds["logical_name"]),
                    version_number=int(ds["version_number"]),
                    df=df,
                    columns_meta=cols,
                    business_key_columns=bkeys,
                    classification_category=cls_cat,
                )
            )
    finally:
        conn.close()

    discovered = discover_candidate_relationships(candidate_inputs, min_confidence=min_confidence)
    staged_ids: list[int] = []

    with transaction(target_db) as write_conn:
        actor = _authorize_actor(write_conn, actor_user_id, "manage_relationships")
        for cand in discovered:
            val = cand.validation
            rel_id, prev_status = repo.upsert_relationship(
                write_conn,
                parent_dataset_id=cand.parent_dataset_id,
                parent_column=cand.parent_column,
                child_dataset_id=cand.child_dataset_id,
                child_column=cand.child_column,
                relationship_type=cand.relationship_type,
                suggested_cardinality=cand.suggested_cardinality,
                validation_status="Pending Confirmation",
                confidence_score=cand.confidence_score,
                evidence_json=json.dumps({**cand.evidence, **val.evidence}),
                matched_count=val.matched_count,
                orphan_count=val.orphan_count,
                missing_parent_keys=val.missing_parent_keys,
                duplicate_parent_keys=val.duplicate_parent_keys,
                null_fk_count=val.null_fk_count,
                non_null_fk_count=val.child_non_null,
                parent_uniqueness_pct=val.parent_uniqueness_pct,
                child_fk_completeness_pct=val.child_fk_completeness_pct,
                match_rate_pct=val.referential_integrity_pct,
                type_compatible=val.type_compatible,
                actor_user_id=actor["user_id"],
                now=now,
            )
            staged_ids.append(rel_id)
            if prev_status is None:
                repo.insert_relationship_history(
                    write_conn,
                    relationship_id=rel_id,
                    previous_status=None,
                    new_status="Pending Confirmation",
                    actor_user_id=actor["user_id"],
                    reason=f"Discovered candidate link (confidence={cand.confidence_score:.1f}%)",
                    snapshot=cand.evidence,
                    created_at=now,
                )
        repo.insert_audit_log(
            write_conn,
            user_id=actor["user_id"],
            action_type="DISCOVER_RELATIONSHIPS",
            entity_type="relationship",
            entity_id=str(len(staged_ids)),
            summary=f"Discovered/updated {len(staged_ids)} candidate dataset relationship(s) (Pending Confirmation)",
            created_at=now,
        )

    conn2 = get_connection(target_db)
    try:
        return [
            _hydrate_relationship(repo.get_relationship_by_id(conn2, rid))  # type: ignore[misc]
            for rid in staged_ids
        ]
    finally:
        conn2.close()


def propose_relationship(
    *,
    parent_dataset_id: int,
    parent_column: str | list[str],
    child_dataset_id: int,
    child_column: str | list[str],
    relationship_type: str = "One-to-Many",
    actor_user_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Manually propose a single-column or composite-key relationship (starts Pending Confirmation)."""
    if relationship_type not in RELATIONSHIP_TYPES:
        raise ValidationError(f"Invalid relationship type '{relationship_type}'.")
    if parent_dataset_id == child_dataset_id:
        raise ValidationError("Parent and child dataset versions must be distinct.")

    p_col_list = _parse_column_list(parent_column)
    c_col_list = _parse_column_list(child_column)
    if not p_col_list or not c_col_list or len(p_col_list) != len(c_col_list):
        raise ValidationError("Parent and child key columns must be non-empty and have matching arity.")
    p_col_str = ",".join(p_col_list)
    c_col_str = ",".join(c_col_list)

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        _authorize_actor(conn, actor_user_id, "manage_relationships")
        p_ds = repo.get_dataset_by_id(conn, parent_dataset_id)
        c_ds = repo.get_dataset_by_id(conn, child_dataset_id)
        if p_ds is None or c_ds is None:
            raise NotFoundError("Both parent and child datasets must exist.")
        p_cols_rows = repo.get_dataset_columns(conn, parent_dataset_id)
        c_cols_rows = repo.get_dataset_columns(conn, child_dataset_id)
        p_cols = {c["column_name"]: c for c in p_cols_rows}
        c_cols = {c["column_name"]: c for c in c_cols_rows}
        if any(col not in p_cols for col in p_col_list) or any(col not in c_cols for col in c_col_list):
            raise ValidationError("Specified parent or child column does not exist in dataset schema.")
        p_bkeys = json.loads(p_ds.get("business_key_columns_json") or "[]")
    finally:
        conn.close()

    p_df, _ = load_dataframe(Path(p_ds["stored_filepath"]), sheet_name=p_ds["sheet_name"])
    c_df, _ = load_dataframe(Path(c_ds["stored_filepath"]), sheet_name=c_ds["sheet_name"])
    val = validate_relationship(
        parent_df=p_df,
        parent_column=p_col_list,
        child_df=c_df,
        child_column=c_col_list,
        relationship_type=relationship_type,
        parent_dtypes=[p_cols[col]["detected_dtype"] for col in p_col_list],
        child_dtypes=[c_cols[col]["detected_dtype"] for col in c_col_list],
    )
    prop_conf, conf_evidence = score_relationship_proposal(
        validation=val,
        parent_columns=p_col_list,
        child_columns=c_col_list,
        parent_columns_meta=p_cols_rows,
        parent_business_keys=p_bkeys,
    )

    with transaction(target_db) as write_conn:
        actor = _authorize_actor(write_conn, actor_user_id, "manage_relationships")
        rel_id, prev_status = repo.upsert_relationship(
            write_conn,
            parent_dataset_id=parent_dataset_id,
            parent_column=p_col_str,
            child_dataset_id=child_dataset_id,
            child_column=c_col_str,
            relationship_type=relationship_type,
            suggested_cardinality=val.suggested_cardinality,
            validation_status="Pending Confirmation",
            confidence_score=prop_conf,
            evidence_json=json.dumps({**conf_evidence, **val.evidence}),
            matched_count=val.matched_count,
            orphan_count=val.orphan_count,
            missing_parent_keys=val.missing_parent_keys,
            duplicate_parent_keys=val.duplicate_parent_keys,
            null_fk_count=val.null_fk_count,
            non_null_fk_count=val.child_non_null,
            parent_uniqueness_pct=val.parent_uniqueness_pct,
            child_fk_completeness_pct=val.child_fk_completeness_pct,
            match_rate_pct=val.referential_integrity_pct,
            type_compatible=val.type_compatible,
            actor_user_id=actor["user_id"],
            now=now,
        )
        repo.insert_relationship_history(
            write_conn,
            relationship_id=rel_id,
            previous_status=prev_status,
            new_status="Pending Confirmation",
            actor_user_id=actor["user_id"],
            reason="Proposed relationship for steward confirmation",
            snapshot={**conf_evidence, **val.evidence},
            created_at=now,
        )
        repo.insert_audit_log(
            write_conn,
            user_id=actor["user_id"],
            action_type="PROPOSE_RELATIONSHIP",
            entity_type="relationship",
            entity_id=str(rel_id),
            summary=f"Proposed {p_ds['logical_name']}.{p_col_str} -> {c_ds['logical_name']}.{c_col_str}",
            created_at=now,
        )
        saved = repo.get_relationship_by_id(write_conn, rel_id)
    return _hydrate_relationship(saved)  # type: ignore[return-value]


def _run_live_validation_for_record(rel: dict[str, Any], p_cols: dict[str, Any], c_cols: dict[str, Any]):
    p_df, _ = load_dataframe(Path(rel["parent_stored_filepath"]), sheet_name=rel["parent_sheet_name"])
    c_df, _ = load_dataframe(Path(rel["child_stored_filepath"]), sheet_name=rel["child_sheet_name"])
    p_col_list = _parse_column_list(str(rel["parent_column"]))
    c_col_list = _parse_column_list(str(rel["child_column"]))
    return validate_relationship(
        parent_df=p_df,
        parent_column=p_col_list,
        child_df=c_df,
        child_column=c_col_list,
        relationship_type=rel["relationship_type"],
        parent_dtypes=[p_cols.get(c, {}).get("detected_dtype") for c in p_col_list],
        child_dtypes=[c_cols.get(c, {}).get("detected_dtype") for c in c_col_list],
    )


def confirm_relationship(
    relationship_id: int,
    *,
    reviewer_id: int,
    reason: str = "Confirmed by governance reviewer",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Confirm a relationship (Admin/Data Steward) and compute active validation status."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        _authorize_actor(conn, reviewer_id, "approve_governance")
        rel = repo.get_relationship_by_id(conn, relationship_id)
        if rel is None:
            raise NotFoundError(f"Relationship ID {relationship_id} not found.")
        p_cols = {c["column_name"]: c for c in repo.get_dataset_columns(conn, int(rel["parent_dataset_id"]))}
        c_cols = {c["column_name"]: c for c in repo.get_dataset_columns(conn, int(rel["child_dataset_id"]))}
    finally:
        conn.close()

    val = _run_live_validation_for_record(rel, p_cols, c_cols)
    new_status = val.recommended_status

    with transaction(target_db) as write_conn:
        reviewer = _authorize_actor(write_conn, reviewer_id, "approve_governance")
        updated = repo.update_relationship_governance(
            write_conn,
            relationship_id=relationship_id,
            new_status=new_status,
            confirmed_by=reviewer["user_id"],
            governance_reason=reason.strip() or None,
            matched_count=val.matched_count,
            orphan_count=val.orphan_count,
            missing_parent_keys=val.missing_parent_keys,
            duplicate_parent_keys=val.duplicate_parent_keys,
            null_fk_count=val.null_fk_count,
            non_null_fk_count=val.child_non_null,
            parent_uniqueness_pct=val.parent_uniqueness_pct,
            child_fk_completeness_pct=val.child_fk_completeness_pct,
            match_rate_pct=val.referential_integrity_pct,
            type_compatible=val.type_compatible,
            evidence_json=json.dumps({**json.loads(rel.get("evidence_json") or "{}"), **val.evidence}),
            validated_at=now,
        )
        repo.insert_relationship_history(
            write_conn,
            relationship_id=relationship_id,
            previous_status=rel["validation_status"],
            new_status=new_status,
            actor_user_id=reviewer["user_id"],
            reason=reason.strip() or None,
            snapshot=val.evidence,
            created_at=now,
        )
        repo.insert_audit_log(
            write_conn,
            user_id=reviewer["user_id"],
            action_type="CONFIRM_RELATIONSHIP",
            entity_type="relationship",
            entity_id=str(relationship_id),
            summary=f"Confirmed relationship_id={relationship_id} -> '{new_status}' (RI={val.referential_integrity_pct}%)",
            created_at=now,
        )
    return _hydrate_relationship(updated)  # type: ignore[return-value]


def reject_relationship(
    relationship_id: int,
    *,
    reviewer_id: int,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Reject a candidate relationship with mandatory reason (Admin/Data Steward)."""
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise ValidationError("A rejection reason (at least 3 characters) is required.")
    return _transition_relationship_inactive_or_rejected(
        relationship_id=relationship_id,
        reviewer_id=reviewer_id,
        target_status="Rejected",
        action_type="REJECT_RELATIONSHIP",
        reason=clean_reason,
        db_path=db_path,
    )


def deactivate_relationship(
    relationship_id: int,
    *,
    reviewer_id: int,
    reason: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Deactivate an existing relationship without deleting history (Admin/Data Steward)."""
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise ValidationError("A deactivation reason (at least 3 characters) is required.")
    return _transition_relationship_inactive_or_rejected(
        relationship_id=relationship_id,
        reviewer_id=reviewer_id,
        target_status="Inactive",
        action_type="DEACTIVATE_RELATIONSHIP",
        reason=clean_reason,
        db_path=db_path,
    )


def _transition_relationship_inactive_or_rejected(
    *,
    relationship_id: int,
    reviewer_id: int,
    target_status: str,
    action_type: str,
    reason: str,
    db_path: Path | None,
) -> dict[str, Any]:
    target_db = db_path or get_db_path()
    now = _utc_now_iso()
    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "approve_governance")
        rel = repo.get_relationship_by_id(conn, relationship_id)
        if rel is None:
            raise NotFoundError(f"Relationship ID {relationship_id} not found.")
        updated = repo.update_relationship_governance(
            conn,
            relationship_id=relationship_id,
            new_status=target_status,
            confirmed_by=reviewer["user_id"],
            governance_reason=reason,
            matched_count=int(rel["matched_count"]),
            orphan_count=int(rel["orphan_count"]),
            missing_parent_keys=int(rel["missing_parent_keys"]),
            duplicate_parent_keys=int(rel["duplicate_parent_keys"]),
            null_fk_count=int(rel["null_fk_count"]),
            non_null_fk_count=int(rel["non_null_fk_count"]),
            parent_uniqueness_pct=rel["parent_uniqueness_pct"],
            child_fk_completeness_pct=rel["child_fk_completeness_pct"],
            match_rate_pct=rel["match_rate_pct"],
            type_compatible=bool(rel["type_compatible"]),
            evidence_json=rel["evidence_json"],
            validated_at=now,
        )
        repo.insert_relationship_history(
            conn,
            relationship_id=relationship_id,
            previous_status=rel["validation_status"],
            new_status=target_status,
            actor_user_id=reviewer["user_id"],
            reason=reason,
            snapshot={"previous_status": rel["validation_status"], "reason": reason},
            created_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type=action_type,
            entity_type="relationship",
            entity_id=str(relationship_id),
            summary=f"{target_status} relationship_id={relationship_id}",
            created_at=now,
        )
    return _hydrate_relationship(updated)  # type: ignore[return-value]


def revalidate_relationship(
    relationship_id: int,
    *,
    actor_user_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Re-run validation on a relationship without changing Pending/Rejected/Inactive approval state."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        _authorize_actor(conn, actor_user_id, "manage_relationships")
        rel = repo.get_relationship_by_id(conn, relationship_id)
        if rel is None:
            raise NotFoundError(f"Relationship ID {relationship_id} not found.")
        p_cols = {c["column_name"]: c for c in repo.get_dataset_columns(conn, int(rel["parent_dataset_id"]))}
        c_cols = {c["column_name"]: c for c in repo.get_dataset_columns(conn, int(rel["child_dataset_id"]))}
    finally:
        conn.close()

    val = _run_live_validation_for_record(rel, p_cols, c_cols)
    cur_status = rel["validation_status"]
    # Only confirmed active relationships switch between Confirmed Valid <-> Broken / Orphans Found
    if cur_status in ("Confirmed Valid", "Broken / Orphans Found", "Not Assessed - No Non-Null Keys"):
        next_status = val.recommended_status
    else:
        next_status = cur_status

    with transaction(target_db) as write_conn:
        actor = _authorize_actor(write_conn, actor_user_id, "manage_relationships")
        updated = repo.update_relationship_governance(
            write_conn,
            relationship_id=relationship_id,
            new_status=next_status,
            confirmed_by=rel["confirmed_by"],
            governance_reason=rel["governance_reason"],
            matched_count=val.matched_count,
            orphan_count=val.orphan_count,
            missing_parent_keys=val.missing_parent_keys,
            duplicate_parent_keys=val.duplicate_parent_keys,
            null_fk_count=val.null_fk_count,
            non_null_fk_count=val.child_non_null,
            parent_uniqueness_pct=val.parent_uniqueness_pct,
            child_fk_completeness_pct=val.child_fk_completeness_pct,
            match_rate_pct=val.referential_integrity_pct,
            type_compatible=val.type_compatible,
            evidence_json=json.dumps({**json.loads(rel.get("evidence_json") or "{}"), **val.evidence}),
            validated_at=now,
        )
        repo.insert_relationship_history(
            write_conn,
            relationship_id=relationship_id,
            previous_status=cur_status,
            new_status=next_status,
            actor_user_id=actor["user_id"],
            reason="Revalidated relationship metrics",
            snapshot=val.evidence,
            created_at=now,
        )
        repo.insert_audit_log(
            write_conn,
            user_id=actor["user_id"],
            action_type="REVALIDATE_RELATIONSHIP",
            entity_type="relationship",
            entity_id=str(relationship_id),
            summary=f"Revalidated relationship_id={relationship_id} (status='{next_status}', RI={val.referential_integrity_pct}%)",
            created_at=now,
        )
    return _hydrate_relationship(updated)  # type: ignore[return-value]


def list_relationships(
    *,
    dataset_id: int | None = None,
    validation_status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.list_relationships(conn, dataset_id=dataset_id, validation_status=validation_status)
        return [_hydrate_relationship(r) for r in rows]  # type: ignore[misc]
    finally:
        conn.close()


def get_relationship_history(relationship_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.get_relationship_history(conn, relationship_id)
        for r in rows:
            r["validation_snapshot"] = json.loads(r["validation_snapshot_json"])
        return rows
    finally:
        conn.close()
