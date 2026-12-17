"""Orchestration service for Data Quality assessment, configurable rules, and Issue Explorer."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from core.config import get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction
from engines.ingestion import load_dataframe, read_rows_by_indices
from engines.quality import (
    REVIEW_STATUSES,
    SEVERITY_LEVELS,
    ConfirmedRelationshipCheck,
    QualityEvaluationInput,
    QualityRuleDefinition,
    evaluate_dataset_quality,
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


def _format_key_scalar(val: Any) -> str:
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _load_confirmed_relationships(
    conn: sqlite3.Connection,
    child_dataset_id: int,
) -> list[ConfirmedRelationshipCheck]:
    """Load ONLY active confirmed parent-child relationships (never Pending or Rejected)."""
    rows = repo.list_confirmed_child_relationships(conn, child_dataset_id)
    checks: list[ConfirmedRelationshipCheck] = []
    for r in rows:
        parent_df, _ = load_dataframe(Path(r["parent_stored_filepath"]), sheet_name=r["parent_sheet_name"])
        p_cols = [c.strip() for c in str(r["parent_column"]).split(",") if c.strip()]
        if not p_cols or any(c not in parent_df.columns for c in p_cols):
            continue

        if len(p_cols) == 1:
            series = parent_df[p_cols[0]]
            valid_vals = {
                _format_key_scalar(v)
                for v in series.dropna().tolist()
                if str(v).strip() != ""
            }
            checks.append(
                ConfirmedRelationshipCheck(
                    relationship_id=int(r["relationship_id"]),
                    parent_dataset_id=int(r["parent_dataset_id"]),
                    parent_dataset_name=str(r["parent_dataset_name"]),
                    parent_column=r["parent_column"],
                    child_column=r["child_column"],
                    parent_valid_keys=valid_vals,
                )
            )
        else:
            sub = parent_df[p_cols].dropna()
            valid_tuples: set[tuple[str, ...]] = set()
            for row_vals in sub.itertuples(index=False, name=None):
                formatted = tuple(_format_key_scalar(v) for v in row_vals)
                if all(s != "" for s in formatted):
                    valid_tuples.add(formatted)
            checks.append(
                ConfirmedRelationshipCheck(
                    relationship_id=int(r["relationship_id"]),
                    parent_dataset_id=int(r["parent_dataset_id"]),
                    parent_dataset_name=str(r["parent_dataset_name"]),
                    parent_column=r["parent_column"],
                    child_column=r["child_column"],
                    parent_valid_keys=set(),
                    parent_valid_composite_keys=valid_tuples,
                )
            )
    return checks


def _hydrate_assessment(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if record is None:
        return None
    hydrated = dict(record)
    hydrated["weights_snapshot"] = json.loads(hydrated["weights_snapshot_json"])
    hydrated["evidence"] = json.loads(hydrated["evidence_json"])
    for dim in hydrated.get("dimensions", []):
        dim["dimension_name"] = dim.get("dimension_name") or dim.get("dimension")
        dim["status"] = dim.get("status") or dim.get("assessment_status")
        dim["evidence"] = json.loads(dim["evidence_json"])
    for rr in hydrated.get("rule_results", []):
        rr["status"] = rr.get("status") or rr.get("evaluation_status")
        if "affected_row_count" not in rr:
            rr["affected_row_count"] = rr.get("affected_rows", 0)
        rr["target_columns"] = json.loads(rr["target_columns_json"])
        rr["evidence"] = json.loads(rr["evidence_json"])
    return hydrated


def _hydrate_issue(record: dict[str, Any]) -> dict[str, Any]:
    item = dict(record)
    item["evidence"] = json.loads(item["evidence_json"])
    item["affected_row_indices"] = json.loads(item["affected_row_indices_json"])
    item["affected_record_keys"] = json.loads(item["affected_record_keys_json"])
    return item


def run_quality_assessment(
    dataset_id: int,
    *,
    actor_user_id: int,
    rule_overrides: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Run a fresh 5-dimension quality evaluation on a dataset version and persist results."""
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    # Read-only load & preparation before transaction write
    conn = get_connection(target_db)
    try:
        _authorize_actor(conn, actor_user_id, "run_quality")
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} does not exist.")
        cols_meta = repo.get_dataset_columns(conn, dataset_id)
        bkeys = json.loads(ds.get("business_key_columns_json") or "[]")
        scoring_cfg = repo.get_scoring_config(conn)
        confirmed_rels = _load_confirmed_relationships(conn, dataset_id)
        db_rules = repo.list_quality_rules(conn)
    finally:
        conn.close()

    rules_list: list[QualityRuleDefinition] | None = None
    merged_overrides: dict[str, Any] = dict(rule_overrides or {})
    if db_rules:
        rules_list = [
            QualityRuleDefinition(
                rule_id=r["rule_id"],
                rule_name=r["rule_name"],
                dimension=r["dimension"],
                description=r["description"],
                rule_type=r["rule_type"],
                default_severity=r["default_severity"],
                is_enabled=bool(r["is_enabled"]),
                config=json.loads(r["config_json"] or "{}"),
            )
            for r in db_rules
        ]
        # Merge rule-level config entries if present in quality_rules
        for r_def in rules_list:
            if r_def.rule_id == "VAL_ALLOWED_VALUES" and r_def.config.get("allowed_values"):
                merged_overrides.setdefault("allowed_values", r_def.config["allowed_values"])
            if r_def.rule_id == "CONS_CROSS_COLUMN" and r_def.config.get("cross_column_rules"):
                merged_overrides.setdefault("cross_column_rules", r_def.config["cross_column_rules"])
            if r_def.rule_id == "VAL_NUM_RANGE":
                if r_def.config.get("numeric_ranges"):
                    merged_overrides.setdefault("numeric_ranges", r_def.config["numeric_ranges"])
                if "use_default_domain_ranges" in r_def.config:
                    merged_overrides.setdefault("use_default_domain_ranges", r_def.config["use_default_domain_ranges"])
            if r_def.rule_id == "VAL_ID_PATTERN" and r_def.config.get("id_patterns"):
                merged_overrides.setdefault("id_patterns", r_def.config["id_patterns"])
            if r_def.rule_id == "VAL_DATE_ORDER" and r_def.config.get("date_order_pairs"):
                merged_overrides.setdefault("date_order_pairs", r_def.config["date_order_pairs"])

    # Load immutable source file read-only
    df, _ = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds["sheet_name"])

    assessment_result = evaluate_dataset_quality(
        QualityEvaluationInput(
            dataset_id=dataset_id,
            dataset_name=ds["logical_name"],
            df=df,
            columns_meta=cols_meta,
            business_key_columns=bkeys,
            confirmed_relationships=confirmed_rels,
            rules=rules_list,
            weights=scoring_cfg["weights"],
            thresholds=scoring_cfg["thresholds"],
            rule_overrides=merged_overrides,
        )
    )

    with transaction(target_db) as write_conn:
        actor = _authorize_actor(write_conn, actor_user_id, "run_quality")
        repo.ensure_default_quality_rules(write_conn, now)
        assessment_id = repo.save_quality_assessment(
            write_conn,
            assessment=assessment_result,
            assessed_by=actor["user_id"],
            assessed_at=now,
        )
        repo.insert_audit_log(
            write_conn,
            user_id=actor["user_id"],
            action_type="RUN_QUALITY_ASSESSMENT",
            entity_type="quality_assessment",
            entity_id=str(assessment_id),
            summary=(
                f"Evaluated quality for '{ds['logical_name']}' v{ds['version_number']}: "
                f"overall={assessment_result.overall_quality_score}, tier='{assessment_result.readiness_tier}', "
                f"issues={assessment_result.total_issues_count}"
            ),
            created_at=now,
        )
        saved = repo.get_quality_assessment_by_id(write_conn, assessment_id)

    logger.info(
        "Quality assessment_id=%d saved for dataset_id=%d (score=%s, issues=%d)",
        assessment_id,
        dataset_id,
        assessment_result.overall_quality_score,
        assessment_result.total_issues_count,
    )
    return _hydrate_assessment(saved)  # type: ignore[return-value]


def get_latest_assessment(dataset_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_connection(db_path or DB_PATH)
    try:
        return _hydrate_assessment(repo.get_latest_quality_assessment(conn, dataset_id))
    finally:
        conn.close()


def get_assessment_history(dataset_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.list_quality_assessments(conn, dataset_id)
        for r in rows:
            r["weights_snapshot"] = json.loads(r["weights_snapshot_json"])
            r["evidence"] = json.loads(r["evidence_json"])
        return rows
    finally:
        conn.close()


def get_issues(
    *,
    dataset_id: int | None = None,
    dimension: str | None = None,
    severity: str | None = None,
    review_status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Retrieve quality issues with optional dimension, severity, and review-status filters."""
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.list_quality_issues(
            conn,
            dataset_id=dataset_id,
            dimension=dimension,
            severity=severity,
            review_status=review_status,
        )
        return [_hydrate_issue(r) for r in rows]
    finally:
        conn.close()


def get_issue_details_with_records(
    issue_id: str,
    *,
    limit: int = 50,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return full issue metadata, review history, and read-only affected source rows."""
    conn = get_connection(db_path or DB_PATH)
    try:
        raw = repo.get_quality_issue_by_id(conn, issue_id)
        if raw is None:
            raise NotFoundError(f"Quality issue '{issue_id}' does not exist.")
        history = repo.get_issue_review_history(conn, issue_id)
    finally:
        conn.close()

    issue = _hydrate_issue(raw)
    affected_df = read_rows_by_indices(
        Path(issue["stored_filepath"]),
        issue["affected_row_indices"],
        sheet_name=issue["sheet_name"],
        limit=limit,
    )
    issue["affected_records"] = [
        {k: (None if pd.isna(v) else v) for k, v in row.items()}
        for row in affected_df.to_dict(orient="records")
    ]
    issue["review_history"] = history
    return issue


def update_issue_review_status(
    issue_id: str,
    *,
    reviewer_id: int,
    new_status: str,
    reviewer_notes: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update governance review status of an issue without altering measured quality scores."""
    if new_status not in REVIEW_STATUSES:
        raise ValidationError(
            f"Invalid review status '{new_status}'. Allowed: {', '.join(REVIEW_STATUSES)}."
        )

    clean_notes = (reviewer_notes or "").strip()
    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        reviewer = _authorize_actor(conn, reviewer_id, "review_issues")
        existing = repo.get_quality_issue_by_id(conn, issue_id)
        if existing is None:
            raise NotFoundError(f"Quality issue '{issue_id}' not found.")

        updated = repo.update_issue_review(
            conn,
            issue_id=issue_id,
            new_status=new_status,
            reviewer_id=reviewer["user_id"],
            reviewer_notes=clean_notes or None,
            reviewed_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=reviewer["user_id"],
            action_type="REVIEW_QUALITY_ISSUE",
            entity_type="data_quality_issue",
            entity_id=issue_id,
            summary=(
                f"Updated issue '{issue_id}' review_status from '{existing['review_status']}' "
                f"to '{new_status}'"
            ),
            created_at=now,
        )
    return _hydrate_issue(updated)


def get_issue_history(issue_id: str, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        return repo.get_issue_review_history(conn, issue_id)
    finally:
        conn.close()


def list_rules(db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        rows = repo.list_quality_rules(conn)
        for r in rows:
            r["config"] = json.loads(r["config_json"] or "{}")
        return rows
    finally:
        conn.close()


def configure_rule(
    rule_id: str,
    *,
    actor_user_id: int,
    is_enabled: bool | None = None,
    default_severity: str | None = None,
    config: dict[str, Any] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Enable/disable a quality rule or update its severity/config (Admin only)."""
    if default_severity is not None and default_severity not in SEVERITY_LEVELS:
        raise ValidationError(
            f"Invalid severity '{default_severity}'. Allowed: {', '.join(SEVERITY_LEVELS)}."
        )
    now = _utc_now_iso()
    with transaction(db_path or DB_PATH) as conn:
        actor = _authorize_actor(conn, actor_user_id, "manage_settings")
        existing = repo.get_quality_rule(conn, rule_id)
        if existing is None:
            raise NotFoundError(f"Quality rule '{rule_id}' not found.")

        next_enabled = bool(existing["is_enabled"]) if is_enabled is None else is_enabled
        next_sev = existing["default_severity"] if default_severity is None else default_severity
        next_cfg = existing["config_json"] if config is None else json.dumps(config)

        updated = repo.update_quality_rule(
            conn,
            rule_id=rule_id,
            is_enabled=next_enabled,
            default_severity=next_sev,
            config_json=next_cfg,
            updated_by=actor["user_id"],
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="CONFIGURE_QUALITY_RULE",
            entity_type="quality_rule",
            entity_id=rule_id,
            summary=f"Updated rule '{rule_id}' (enabled={next_enabled}, severity={next_sev})",
            created_at=now,
        )
    assert updated is not None
    updated["config"] = json.loads(updated["config_json"] or "{}")
    return updated
