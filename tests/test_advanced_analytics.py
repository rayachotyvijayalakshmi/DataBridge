"""Stage 7 tests for Quality Trends, Migration Bottlenecks, Anomalies, Duplicates, Relationship Impact & Risk."""

from __future__ import annotations

import secrets
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from app.components.charts import (
    build_bottleneck_bar_chart,
    build_comparative_grouped_chart,
    build_quality_trend_chart,
    build_risk_prioritization_chart,
)
from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError
from db.connection import get_connection
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.analytics_service import (
    get_comparative_analytics,
    get_dataset_anomaly_insights,
    get_duplicate_analysis,
    get_migration_analytics,
    get_quality_trends,
    get_relationship_impact,
    get_risk_prioritization,
)
from services.classification_service import classify_and_save_dataset, confirm_classification
from services.dataset_service import ingest_and_profile_file, ingest_uploaded_bytes
from services.metadata_service import approve_metadata, propose_or_update_metadata
from services.migration_service import assess_migration_readiness
from services.quality_service import run_quality_assessment
from services.relationship_service import (
    confirm_relationship,
    deactivate_relationship,
    propose_relationship,
    reject_relationship,
)


@pytest.fixture
def stage7_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int], dict[str, str]]:
    passwords: dict[str, str] = {}
    for uname, _, _, _, env_var in INITIAL_ACCOUNTS:
        pw = f"Tmp9!{secrets.token_urlsafe(10)}aB"
        monkeypatch.setenv(env_var, pw)
        passwords[uname] = pw

    db_file = tmp_path / "stage7.db"
    uploads_dir = tmp_path / "raw_uploads"
    init_database(db_path=db_file)
    conn = get_connection(db_file)
    try:
        users = {
            r["username"]: int(r["user_id"])
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
    finally:
        conn.close()
    return db_file, uploads_dir, users, passwords


def test_quality_trends_no_fabrication_and_real_v1_v2_improvement(
    stage7_env: tuple[Path, Path, dict[str, int], dict[str, str]],
) -> None:
    db_file, uploads_dir, users, _ = stage7_env

    # Empty DB -> never fabricates history
    empty_t = get_quality_trends(actor_user_id=users["viewer"], db_path=db_file)
    assert empty_t["has_history"] is False
    assert empty_t["comparisons"] == []

    # Single version only -> has_history still False
    sup_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    run_quality_assessment(sup_v1.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    single_t = get_quality_trends(actor_user_id=users["viewer"], db_path=db_file)
    assert single_t["has_history"] is False
    assert len(single_t["timelines"][sup_v1.logical_dataset_id]["points"]) == 1

    # Add remediated v2 -> real improvement & contributing rules detected
    sup_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    run_quality_assessment(sup_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    t_after = get_quality_trends(logical_dataset_id=sup_v1.logical_dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert t_after["has_history"] is True
    assert t_after["improved_transitions"] == 1
    assert t_after["regressed_transitions"] == 0
    comp = t_after["comparisons"][0]
    assert comp["direction"] == "Improved"
    assert comp["overall_delta"] > 0.0
    assert any(cr["impact"] == "Improved" for cr in comp["contributing_rules"])

    fig = build_quality_trend_chart(t_after["timelines"][sup_v1.logical_dataset_id]["points"], "Suppliers")
    assert fig is not None


def test_anomaly_insights_statistical_version_drift_and_empty_dataset(
    tmp_path: Path,
    stage7_env: tuple[Path, Path, dict[str, int], dict[str, str]],
) -> None:
    db_file, uploads_dir, users, _ = stage7_env

    # Empty dataset handled safely
    empty_res = ingest_uploaded_bytes(
        "empty_an.csv",
        b"item_id,amount\n",
        logical_name="EmptyAnom",
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    run_quality_assessment(empty_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    empty_anom = get_dataset_anomaly_insights(empty_res.dataset_id, actor_user_id=users["viewer"], db_path=db_file)
    assert any(i["anomaly_type"] == "Empty Dataset" for i in empty_anom["insights"])

    # Build v1 clean baseline vs v2 with missing surge, dtype drift, numeric outlier, rare category, future date
    v1_csv = tmp_path / "metrics_v1.csv"
    rows_v1 = [
        f"M-{i:03d},{100 + (i % 5)},{(i % 2) * 'A' or 'B'},2025-0{(i % 8) + 1}-15,{50 + i}"
        for i in range(1, 26)
    ]
    v1_csv.write_text("metric_id,score_num,region,event_date,code_val\n" + "\n".join(rows_v1), encoding="utf-8")
    v1 = ingest_and_profile_file(v1_csv, logical_name="MetricsFeed", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)
    run_quality_assessment(v1.dataset_id, actor_user_id=users["analyst"], db_path=db_file)

    v2_csv = tmp_path / "metrics_v2.csv"
    rows_v2 = [
        f"M-{i:03d},{100 + (i % 5)},{'A' if i % 2 == 0 else 'B'},2025-0{(i % 8) + 1}-15,TXT-{i}"
        for i in range(1, 25)
    ]
    # Add missing surge in score_num + numeric outlier + rare category + far-future date
    rows_v2[0] = "M-001,,A,2025-02-15,TXT-1"
    rows_v2[1] = "M-002,,A,2025-03-15,TXT-2"
    rows_v2[2] = "M-003,,A,2025-04-15,TXT-3"
    rows_v2.append("M-025,999999,Z_RARE,2099-12-31,TXT-25")
    v2_csv.write_text("metric_id,score_num,region,event_date,code_val\n" + "\n".join(rows_v2), encoding="utf-8")
    v2 = ingest_and_profile_file(v2_csv, logical_name="MetricsFeed", confirm_new_version=True, uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)
    run_quality_assessment(v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)

    anom = get_dataset_anomaly_insights(v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    types = {i["anomaly_type"] for i in anom["insights"]}
    cats = {i["insight_category"] for i in anom["insights"]}
    assert "Unusual Numeric Distribution" in types
    assert "Unexpected Rare Category Value" in types
    assert "Unusual Date Distribution" in types
    assert "Unexpected Missing-Value Increase" in types
    assert "Column Data Type Shift Across Versions" in types
    assert {"Statistical Anomaly", "Informational Observation"}.issubset(cats)


def test_advanced_duplicate_analysis_immutable_exact_composite_and_fuzzy(
    tmp_path: Path,
    stage7_env: tuple[Path, Path, dict[str, int], dict[str, str]],
) -> None:
    db_file, uploads_dir, users, _ = stage7_env

    # 1. Exact + fuzzy duplicates in Suppliers v1 (immutable check via row_count)
    sup_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    dup_loose = get_duplicate_analysis(sup_v1.dataset_id, similarity_cutoff=0.80, actor_user_id=users["viewer"], db_path=db_file)
    dup_strict = get_duplicate_analysis(sup_v1.dataset_id, similarity_cutoff=0.99, actor_user_id=users["viewer"], db_path=db_file)
    assert dup_loose["summary"]["fuzzy_pairs"] >= dup_strict["summary"]["fuzzy_pairs"]
    assert len(dup_loose["exact_duplicate_groups"]) + len(dup_loose["key_duplicate_groups"]) >= 1
    assert dup_loose["fuzzy_candidate_groups"], "Expected candidate entity duplicate groups in suppliers.csv"
    assert dup_loose["row_count"] == 35  # Never deleted/merged

    # 2. Composite-key duplicate groups
    comp_csv = tmp_path / "comp_map.csv"
    comp_csv.write_text(
        "supplier_id,ingredient_id,share\nSUP-1,ING-1,60\nSUP-1,ING-1,75\nSUP-2,ING-2,100\n",
        encoding="utf-8",
    )
    comp_ds = ingest_and_profile_file(comp_csv, logical_name="CompMap", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)
    dup_comp = get_duplicate_analysis(comp_ds.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert dup_comp["summary"]["key_groups"] == 1
    assert "share" in dup_comp["key_duplicate_groups"][0]["conflicting_columns"]


def test_relationship_impact_risk_migration_comparative_rbac_and_apptest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage7_env: tuple[Path, Path, dict[str, int], dict[str, str]],
) -> None:
    db_file, uploads_dir, users, passwords = stage7_env

    # RBAC check: inactive or non-existent user rejected
    with pytest.raises(AuthorizationError):
        get_risk_prioritization(actor_user_id=9999, db_path=db_file)

    # Parent + 2 children: one Pending, one Rejected, one Confirmed Broken
    p_ds = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    c_broken = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "supplier_ingredient_mapping.csv",
        logical_name="Supplier-Ingredient Mapping",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    unassessed_ds = ingest_uploaded_bytes(
        "unassessed_notes.csv",
        b"note_id,txt\nN-1,Hello\n",
        logical_name="UnassessedNotes",
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )

    rel_main = propose_relationship(
        parent_dataset_id=p_ds.dataset_id,
        parent_column="supplier_id",
        child_dataset_id=c_broken.dataset_id,
        child_column="supplier_id",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    rel_pend = propose_relationship(
        parent_dataset_id=unassessed_ds.dataset_id,
        parent_column="note_id",
        child_dataset_id=c_broken.dataset_id,
        child_column="supplier_id",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    rel_rej = propose_relationship(
        parent_dataset_id=p_ds.dataset_id,
        parent_column="supplier_id",
        child_dataset_id=unassessed_ds.dataset_id,
        child_column="note_id",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    reject_relationship(rel_rej["relationship_id"], reviewer_id=users["steward"], reason="Unrelated columns", db_path=db_file)

    # Before confirming rel_main: Pending/Rejected MUST NOT count as active orphans!
    imp_before = get_relationship_impact(actor_user_id=users["viewer"], db_path=db_file)
    assert imp_before["active_confirmed_count"] == 0
    assert imp_before["total_active_orphans"] == 0
    assert imp_before["pending_excluded_count"] == 2
    assert imp_before["rejected_inactive_excluded_count"] == 1

    # Confirm rel_main -> Broken / Orphans Found (SUP-9991, SUP-9992)
    confirm_relationship(rel_main["relationship_id"], reviewer_id=users["steward"], db_path=db_file)
    imp_after = get_relationship_impact(actor_user_id=users["viewer"], db_path=db_file)
    assert imp_after["broken_confirmed_count"] == 1
    assert imp_after["total_active_orphans"] == 2
    assert imp_after["orphan_distribution"][0]["discovery_confidence_score"] != imp_after["orphan_distribution"][0]["referential_integrity_pct"]

    # Clean governance for Suppliers v2, quality & readiness for first 2 (leave unassessed_ds unassessed!)
    propose_or_update_metadata(
        p_ds.dataset_id,
        actor_user_id=users["analyst"],
        updates={
            "description": "Clean vendor master",
            "business_domain": "Procurement",
            "business_owner": "Elena Vance",
            "data_steward": "Marcus Chen",
            "source_system": "ERP",
            "target_system": "S/4HANA",
        },
        submit_for_review=True,
        db_path=db_file,
    )
    approve_metadata(p_ds.dataset_id, reviewer_id=users["steward"], db_path=db_file)
    classify_and_save_dataset(p_ds.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    confirm_classification(p_ds.dataset_id, reviewer_id=users["steward"], db_path=db_file)

    run_quality_assessment(p_ds.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    run_quality_assessment(c_broken.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assess_migration_readiness(p_ds.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assess_migration_readiness(c_broken.dataset_id, actor_user_id=users["analyst"], db_path=db_file)

    risks = get_risk_prioritization(actor_user_id=users["viewer"], db_path=db_file)
    by_name = {r["logical_name"]: r for r in risks}
    # Unassessed dataset must NOT get 0 risk score; gets explicit uncertainty penalty
    assert by_name["UnassessedNotes"]["assessment_coverage"] == "Unassessed"
    assert by_name["UnassessedNotes"]["component_scores"]["quality_deficit_35"] == 17.5
    assert by_name["Supplier-Ingredient Mapping"]["risk_score"] > by_name["Suppliers"]["risk_score"]

    mig_an = get_migration_analytics(actor_user_id=users["viewer"], db_path=db_file)
    assert len(mig_an["bottlenecks"]) >= 1
    assert mig_an["outcome_counts"]["Not Assessed"] >= 1

    comp_an = get_comparative_analytics(actor_user_id=users["viewer"], db_path=db_file)
    assert len(comp_an["dataset_comparison"]) == 3

    # Chart sanity checks
    assert build_risk_prioritization_chart(risks) is not None
    assert build_bottleneck_bar_chart(mig_an["bottlenecks"]) is not None
    assert build_comparative_grouped_chart(comp_an["dataset_comparison"]) is not None

    # Database FK integrity remains clean
    conn = get_connection(db_file)
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    # Deactivate link restores zero active orphan impact
    deactivate_relationship(rel_main["relationship_id"], reviewer_id=users["steward"], reason="Test cleanup", db_path=db_file)
    assert get_relationship_impact(db_path=db_file)["total_active_orphans"] == 0

    # AppTest renders 11. Advanced Analytics page cleanly with populated data
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(db_file))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(uploads_dir))
    at = AppTest.from_file("app/main.py", default_timeout=25)
    at.run()
    at.text_input[0].set_value("steward")
    at.text_input[1].set_value(passwords["steward"])
    at.button[0].click().run()
    assert not at.exception
    at.session_state["active_page"] = "Advanced Analytics"
    at.run()
    assert not at.exception
