"""Dashboard aggregation, Dataset Explorer projection, and Settings service."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import DATA_CATEGORIES, DEFAULT_SCORING_THRESHOLDS, DEFAULT_SCORING_WEIGHTS, get_db_path
from core.exceptions import AuthorizationError, ValidationError
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _classify_health_bucket(qa: dict[str, Any] | None) -> str:
    """Map persisted Stage 4 quality assessment to executive health bucket."""
    if qa is None or qa.get("overall_quality_score") is None:
        return "Not Assessed"
    score = float(qa["overall_quality_score"])
    crit = int(qa.get("critical_issues_count") or 0)
    if crit > 0 or score < 60.0:
        return "Critical"
    if score < 85.0:
        return "Needs Attention"
    return "Healthy"


def get_explorer_dataset_rows(*, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return enriched active dataset summaries for Dashboard and Dataset Explorer."""
    conn = get_connection(db_path or DB_PATH)
    try:
        datasets = repo.list_current_datasets(conn)
        enriched: list[dict[str, Any]] = []
        for ds in datasets:
            did = int(ds["dataset_id"])
            cls = repo.get_classification(conn, did)
            qa = repo.get_latest_quality_assessment(conn, did)
            mr = repo.get_latest_migration_readiness(conn, did)
            versions = repo.list_versions_for_logical_dataset(conn, int(ds["logical_dataset_id"]))

            cls_category = (
                (cls.get("final_category") or cls.get("recommended_category"))
                if cls
                else "Unclassified"
            )
            cls_status = cls.get("review_status") if cls else "Not Classified"
            qa_score = qa.get("overall_quality_score") if qa else None
            qa_tier = qa.get("readiness_tier") if qa else "Not Assessed"
            crit_cnt = int(qa.get("critical_issues_count") or 0) if qa else 0
            mr_outcome = mr.get("readiness_outcome") if mr else "Not Assessed"
            mr_score = mr.get("overall_readiness_score") if mr else None

            enriched.append(
                {
                    **ds,
                    "version_count": len(versions),
                    "classification_category": cls_category,
                    "classification_status": cls_status,
                    "classification_confidence": cls.get("confidence_score") if cls else None,
                    "quality_score": qa_score,
                    "quality_tier": qa_tier,
                    "health_bucket": _classify_health_bucket(qa),
                    "critical_issues_count": crit_cnt,
                    "total_issues_count": int(qa.get("total_issues_count") or 0) if qa else 0,
                    "readiness_outcome": mr_outcome,
                    "readiness_score": mr_score,
                    "business_keys": json.loads(ds.get("business_key_columns_json") or "[]"),
                }
            )
        return enriched
    finally:
        conn.close()


def get_overview_metrics(*, db_path: Path | None = None) -> dict[str, Any]:
    """Compute all Overview Dashboard KPIs and distributions strictly from persisted DB records."""
    target_db = db_path or get_db_path()
    rows = get_explorer_dataset_rows(db_path=target_db)

    conn = get_connection(target_db)
    try:
        open_issues = repo.list_quality_issues(conn, review_status="Open")
        pending_rels = repo.list_relationships(conn, validation_status="Pending Confirmation")
        broken_rels = repo.list_relationships(conn, validation_status="Broken / Orphans Found")
        audit_logs = repo.list_audit_logs(conn, limit=25)
    finally:
        conn.close()

    total_datasets = len(rows)
    assessed_scores = [float(r["quality_score"]) for r in rows if r["quality_score"] is not None]
    avg_quality_score = round(sum(assessed_scores) / len(assessed_scores), 2) if assessed_scores else None

    health_dist = {"Healthy": 0, "Needs Attention": 0, "Critical": 0, "Not Assessed": 0}
    readiness_dist = {
        "Ready": 0,
        "Ready with Conditions": 0,
        "Needs Remediation": 0,
        "Not Ready": 0,
        "Cannot Assess": 0,
    }
    classification_dist: dict[str, int] = {cat: 0 for cat in DATA_CATEGORIES}
    classification_dist["Unclassified"] = 0

    pending_approvals_count = len(pending_rels)
    attention_items: list[dict[str, Any]] = []

    for r in rows:
        health_dist[r["health_bucket"]] = health_dist.get(r["health_bucket"], 0) + 1

        outcome = r["readiness_outcome"]
        if outcome == "Ready for Migration":
            readiness_dist["Ready"] += 1
        elif outcome == "Ready with Conditions":
            readiness_dist["Ready with Conditions"] += 1
        elif outcome == "Needs Remediation":
            readiness_dist["Needs Remediation"] += 1
        elif outcome == "Not Ready":
            readiness_dist["Not Ready"] += 1
        else:
            readiness_dist["Cannot Assess"] += 1

        cat = r["classification_category"]
        classification_dist[cat] = classification_dist.get(cat, 0) + 1

        if r["classification_status"] == "Pending Review":
            pending_approvals_count += 1
        if str(r.get("approval_status") or "Draft") in ("Draft", "Pending Review"):
            pending_approvals_count += 1

        reasons: list[str] = []
        if r["critical_issues_count"] > 0:
            reasons.append(f"{r['critical_issues_count']} Critical issue(s)")
        if outcome in ("Not Ready", "Needs Remediation"):
            reasons.append(f"Migration: {outcome}")
        if r["health_bucket"] == "Not Assessed":
            reasons.append("Quality not yet assessed")
        if str(r.get("business_owner") or "Unassigned") == "Unassigned":
            reasons.append("Owner unassigned")

        if reasons:
            priority_rank = (
                0
                if (r["critical_issues_count"] > 0 or outcome == "Not Ready")
                else (1 if outcome == "Needs Remediation" else 2)
            )
            attention_items.append(
                {
                    "dataset_id": r["dataset_id"],
                    "dataset_code": r["dataset_code"],
                    "logical_name": r["logical_name"],
                    "version_number": r["version_number"],
                    "quality_score": r["quality_score"],
                    "readiness_outcome": outcome,
                    "critical_issues_count": r["critical_issues_count"],
                    "reasons": "; ".join(reasons),
                    "_rank": priority_rank,
                }
            )

    attention_items.sort(key=lambda x: (x["_rank"], -x["critical_issues_count"], x["dataset_code"]))

    open_critical_count = sum(1 for iss in open_issues if iss["severity"] == "Critical")
    last_updated = audit_logs[0]["created_at"] if audit_logs else None

    return {
        "total_datasets": total_datasets,
        "total_records": sum(int(r.get("row_count") or 0) for r in rows),
        "avg_quality_score": avg_quality_score,
        "ready_for_migration_count": readiness_dist["Ready"] + readiness_dist["Ready with Conditions"],
        "strictly_ready_count": readiness_dist["Ready"],
        "needs_remediation_count": readiness_dist["Needs Remediation"] + readiness_dist["Not Ready"],
        "critical_issues_count": open_critical_count,
        "pending_approvals_count": pending_approvals_count,
        "broken_relationships_count": len(broken_rels),
        "health_distribution": health_dist,
        "readiness_distribution": readiness_dist,
        "classification_distribution": classification_dist,
        "attention_required": attention_items[:10],
        "recent_activity": audit_logs,
        "last_updated": last_updated,
        "datasets": rows,
    }


def list_recent_audit_activity(*, limit: int = 30, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or DB_PATH)
    try:
        return repo.list_audit_logs(conn, limit=limit)
    finally:
        conn.close()


def get_settings_state(*, db_path: Path | None = None) -> dict[str, Any]:
    """Load persisted scoring weights, thresholds, mandatory metadata fields, and quality rules."""
    conn = get_connection(db_path or DB_PATH)
    try:
        scoring_cfg = repo.get_scoring_config(conn)
        req_fields = repo.get_metadata_required_fields(conn)
        rules = repo.list_quality_rules(conn)
        for r in rules:
            r["config"] = json.loads(r.get("config_json") or "{}")
        return {
            "weights": scoring_cfg.get("weights", dict(DEFAULT_SCORING_WEIGHTS)),
            "thresholds": scoring_cfg.get("thresholds", dict(DEFAULT_SCORING_THRESHOLDS)),
            "mandatory_metadata_fields": req_fields,
            "quality_rules": rules,
        }
    finally:
        conn.close()


def update_scoring_settings(
    *,
    actor_user_id: int,
    weights: dict[str, float],
    thresholds: dict[str, float],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update scoring weights and readiness thresholds (Admin only)."""
    weight_sum = sum(float(v) for v in weights.values())
    if abs(weight_sum - 1.0) > 0.01:
        raise ValidationError(f"Dimension weights must sum to 1.00 (currently {weight_sum:.2f}).")
    if float(thresholds.get("ready_min_score", 85.0)) <= float(thresholds.get("remediation_min_score", 60.0)):
        raise ValidationError("'ready_min_score' must be strictly higher than 'remediation_min_score'.")

    clean_weights = {k: round(float(v), 4) for k, v in weights.items()}
    clean_thresholds = {k: float(v) for k, v in thresholds.items()}
    now = _utc_now_iso()

    with transaction(db_path or DB_PATH) as conn:
        actor = repo.get_user_by_id(conn, actor_user_id)
        if actor is None or int(actor["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        if not has_permission(actor["role"], "manage_settings"):
            raise AuthorizationError(f"Role '{actor['role']}' is not authorized to update platform settings.")

        repo.update_scoring_config(
            conn,
            config_key="weights",
            config_value=clean_weights,
            updated_by=actor["user_id"],
            updated_at=now,
        )
        repo.update_scoring_config(
            conn,
            config_key="thresholds",
            config_value=clean_thresholds,
            updated_by=actor["user_id"],
            updated_at=now,
        )
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="UPDATE_SCORING_SETTINGS",
            entity_type="scoring_config",
            entity_id="weights,thresholds",
            summary="Updated quality dimension weights and readiness thresholds",
            created_at=now,
        )
    return get_settings_state(db_path=db_path)
