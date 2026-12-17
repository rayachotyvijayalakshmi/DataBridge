"""Orchestration service for Stage 7 Advanced Analytics & Intelligent Insights."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.config import DEFAULT_SCORING_THRESHOLDS, get_db_path
from core.exceptions import AuthorizationError, NotFoundError
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection
from engines.analytics import (
    analyze_duplicates,
    compute_comparative_analytics,
    compute_dataset_risk_prioritization,
    compute_migration_analytics,
    compute_quality_trends,
    compute_relationship_impact,
    detect_data_anomalies,
)
from engines.ingestion import load_dataframe
from engines.metadata_catalogue import calculate_metadata_completeness
from services.dashboard_service import get_explorer_dataset_rows
from services.migration_service import get_latest_readiness, get_recommendations
from services.quality_service import get_issues, get_latest_assessment
from services.relationship_service import list_relationships


def _verify_reader(actor_user_id: int | None, db_path: Path) -> None:
    """Enforce active authenticated RBAC when actor_user_id is supplied."""
    if actor_user_id is None:
        return
    conn = get_connection(db_path)
    try:
        user = repo.get_user_by_id(conn, actor_user_id)
        if user is None or int(user["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        if not has_permission(user["role"], "export"):
            raise AuthorizationError(f"Role '{user['role']}' is not authorized to view analytics.")
    finally:
        conn.close()


def get_quality_trends(
    *,
    logical_dataset_id: int | None = None,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Compute historical quality score trends and rule contributions from persisted assessments."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    conn = get_connection(target_db)
    try:
        assessments = repo.list_quality_assessments_chronological(conn, logical_dataset_id=logical_dataset_id)
    finally:
        conn.close()
    return compute_quality_trends(assessments)


def get_migration_analytics(
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return readiness bottlenecks, blocker/warning patterns, and recommendation backlogs."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    explorer = get_explorer_dataset_rows(db_path=target_db)
    readiness_map: dict[int, dict[str, Any]] = {}
    for row in explorer:
        did = int(row["dataset_id"])
        mr = get_latest_readiness(did, db_path=target_db)
        if mr is not None:
            readiness_map[did] = mr
    recs = get_recommendations(db_path=target_db)
    return compute_migration_analytics(
        explorer_rows=explorer,
        latest_readiness_by_ds=readiness_map,
        recommendations=recs,
    )


def get_dataset_anomaly_insights(
    dataset_id: int,
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Detect statistical anomalies, cross-version drift, and persisted rule violations for a dataset."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    conn = get_connection(target_db)
    try:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} not found.")
        cols_meta = repo.get_dataset_columns(conn, dataset_id)
        prev_did = ds.get("parent_version_id")
        prev_ds = repo.get_dataset_by_id(conn, int(prev_did)) if prev_did is not None else None
        prev_cols = repo.get_dataset_columns(conn, int(prev_did)) if prev_ds is not None else None
    finally:
        conn.close()

    df, _ = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds["sheet_name"])
    prev_df = None
    if prev_ds is not None:
        prev_df, _ = load_dataframe(Path(prev_ds["stored_filepath"]), sheet_name=prev_ds["sheet_name"])

    persisted_issues = get_issues(dataset_id=dataset_id, db_path=target_db)
    return detect_data_anomalies(
        dataset_id=dataset_id,
        dataset_name=str(ds["logical_name"]),
        version_number=int(ds["version_number"]),
        df=df,
        columns_meta=cols_meta,
        persisted_issues=persisted_issues,
        prev_version_number=int(prev_ds["version_number"]) if prev_ds else None,
        prev_df=prev_df,
        prev_columns_meta=prev_cols,
    )


def get_duplicate_analysis(
    dataset_id: int,
    *,
    similarity_cutoff: float | None = None,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Analyze exact, business/composite-key, and fuzzy candidate duplicate groups read-only."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    conn = get_connection(target_db)
    try:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} not found.")
        cols_meta = repo.get_dataset_columns(conn, dataset_id)
        cfg = repo.get_scoring_config(conn)
    finally:
        conn.close()

    cutoff = (
        float(similarity_cutoff)
        if similarity_cutoff is not None
        else float(cfg.get("thresholds", {}).get("fuzzy_similarity_cutoff", DEFAULT_SCORING_THRESHOLDS["fuzzy_similarity_cutoff"]))
    )
    bkeys = json.loads(ds.get("business_key_columns_json") or "[]")
    df, _ = load_dataframe(Path(ds["stored_filepath"]), sheet_name=ds["sheet_name"])

    return analyze_duplicates(
        dataset_id=dataset_id,
        dataset_name=str(ds["logical_name"]),
        version_number=int(ds["version_number"]),
        df=df,
        columns_meta=cols_meta,
        business_key_columns=bkeys,
        similarity_cutoff=cutoff,
    )


def get_relationship_impact(
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Analyze confirmed relationship orphan exposure and parent/child dependency clusters."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    rels = list_relationships(db_path=target_db)
    explorer = get_explorer_dataset_rows(db_path=target_db)
    return compute_relationship_impact(relationships=rels, datasets=explorer)


def get_risk_prioritization(
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Compute documented 0-100 risk prioritization across active datasets."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    explorer = get_explorer_dataset_rows(db_path=target_db)
    readiness_map: dict[int, dict[str, Any]] = {}
    meta_map: dict[int, dict[str, Any]] = {}

    conn = get_connection(target_db)
    try:
        req_fields = repo.get_metadata_required_fields(conn)
        for row in explorer:
            did = int(row["dataset_id"])
            mr = get_latest_readiness(did, db_path=target_db)
            if mr is not None:
                readiness_map[did] = mr
            meta = repo.get_metadata(conn, did) or {}
            comp = calculate_metadata_completeness(meta, req_fields)
            meta["completeness_report"] = {"completeness_score": comp.completeness_score}
            meta_map[did] = meta
    finally:
        conn.close()

    rels = list_relationships(db_path=target_db)
    recs = get_recommendations(db_path=target_db)
    return compute_dataset_risk_prioritization(
        explorer_rows=explorer,
        latest_readiness_by_ds=readiness_map,
        metadata_by_ds=meta_map,
        relationships=rels,
        open_recommendations=recs,
    )


def get_comparative_analytics(
    *,
    actor_user_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return side-by-side active dataset and cross-version comparison matrices."""
    target_db = db_path or get_db_path()
    _verify_reader(actor_user_id, target_db)

    explorer = get_explorer_dataset_rows(db_path=target_db)
    qa_map: dict[int, dict[str, Any]] = {}
    meta_map: dict[int, dict[str, Any]] = {}

    conn = get_connection(target_db)
    try:
        req_fields = repo.get_metadata_required_fields(conn)
        for row in explorer:
            did = int(row["dataset_id"])
            qa = get_latest_assessment(did, db_path=target_db)
            if qa is not None:
                qa_map[did] = qa
            meta = repo.get_metadata(conn, did) or {}
            comp = calculate_metadata_completeness(meta, req_fields)
            meta["completeness_report"] = {"completeness_score": comp.completeness_score}
            meta_map[did] = meta
    finally:
        conn.close()

    rels = list_relationships(db_path=target_db)
    risk_rows = get_risk_prioritization(db_path=target_db)
    trends = get_quality_trends(db_path=target_db)
    return compute_comparative_analytics(
        explorer_rows=explorer,
        latest_qa_by_ds=qa_map,
        metadata_by_ds=meta_map,
        relationships=rels,
        risk_rows=risk_rows,
        trends=trends,
    )
