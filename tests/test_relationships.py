"""Stage 5 tests for Relationship Discovery, Validation, Governance, and Stage 4 RI compatibility."""

from __future__ import annotations

import secrets
from pathlib import Path

import pandas as pd
import pytest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError, ValidationError
from db import repositories as repo
from db.connection import get_connection
from engines.relationship_validation import (
    DatasetRelationCandidateInput,
    discover_candidate_relationships,
    validate_relationship,
)
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.dataset_service import ingest_and_profile_file
from services.quality_service import run_quality_assessment
from services.relationship_service import (
    confirm_relationship,
    deactivate_relationship,
    discover_and_stage_relationships,
    get_relationship_history,
    list_relationships,
    propose_relationship,
    reject_relationship,
    revalidate_relationship,
)


@pytest.fixture
def stage5_rel_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int]]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage5_rel.db"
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
    return db_file, uploads_dir, users


def test_discovery_different_column_names_and_false_positive_prevention() -> None:
    p_df = pd.DataFrame({"vendor_code": ["V-01", "V-02", "V-03"], "status": ["Active", "Active", "Hold"]})
    c_df = pd.DataFrame({"line_id": ["L-1", "L-2", "L-3", "L-4"], "sup_ref": ["V-01", "V-02", "V-01", "V-99"], "status": ["Active", "Hold", "Active", "Active"]})
    unrelated_df = pd.DataFrame({"other_id": ["X-1", "X-2", "X-3"], "code": ["Z-1", "Z-2", "Z-3"]})

    cands = discover_candidate_relationships(
        [
            DatasetRelationCandidateInput(1, 1, "Vendors", 1, p_df, [{"column_name": "vendor_code", "detected_dtype": "ID", "is_business_key": 1}, {"column_name": "status", "detected_dtype": "Text"}], ["vendor_code"]),
            DatasetRelationCandidateInput(2, 2, "Vendor Lines", 1, c_df, [{"column_name": "line_id", "detected_dtype": "ID", "is_business_key": 1}, {"column_name": "sup_ref", "detected_dtype": "ID"}, {"column_name": "status", "detected_dtype": "Text"}], ["line_id"]),
            DatasetRelationCandidateInput(3, 3, "Unrelated", 1, unrelated_df, [{"column_name": "other_id", "detected_dtype": "ID", "is_business_key": 1}, {"column_name": "code", "detected_dtype": "ID"}], ["other_id"]),
        ],
        min_confidence=45.0,
    )
    # Must discover Vendors.vendor_code -> Vendor Lines.sup_ref despite different column names!
    assert any(c.parent_column == "vendor_code" and c.child_column == "sup_ref" for c in cands)
    # Must NOT propose status -> status or zero-overlap Unrelated
    assert not any(c.parent_column == "status" for c in cands)
    assert not any(c.parent_dataset_name == "Unrelated" or c.child_dataset_name == "Unrelated" for c in cands)
    assert all(c.recommendation_status == "Pending Confirmation" for c in cands)


def test_relationship_validation_metrics_types_duplicates_and_nulls() -> None:
    p_df = pd.DataFrame({"supplier_id": ["SUP-01", "SUP-01", "SUP-02"], "num_id": [101, 102, 103]})
    c_df = pd.DataFrame({"map_id": ["M1", "M2", "M3", "M4"], "supplier_id": ["SUP-01", "SUP-99", None, "SUP-02"], "txt_fk": ["ABC", "DEF", "GHI", "JKL"]})

    val = validate_relationship(
        parent_df=p_df,
        parent_column="supplier_id",
        child_df=c_df,
        child_column="supplier_id",
        relationship_type="One-to-Many",
        parent_dtype="ID",
        child_dtype="ID",
    )
    assert val.duplicate_parent_keys == 2
    assert val.null_fk_count == 1
    assert val.matched_count == 2
    assert val.orphan_count == 1
    assert val.referential_integrity_pct == pytest.approx(66.67, abs=0.01)
    assert val.recommended_status == "Broken / Orphans Found"

    # Type mismatch check
    val_mismatch = validate_relationship(
        parent_df=p_df,
        parent_column="num_id",
        child_df=c_df,
        child_column="txt_fk",
        parent_dtype="Numeric",
        child_dtype="Text",
    )
    assert val_mismatch.type_compatible is False
    assert val_mismatch.recommended_status == "Broken / Orphans Found"


def test_relationship_governance_workflow_stage4_ri_and_rollback(
    stage5_rel_env: tuple[Path, Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file, uploads_dir, users = stage5_rel_env
    res_sup_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv", logical_name="Suppliers", is_demo_data=True,
        uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir,
    )
    res_map = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "supplier_ingredient_mapping.csv", logical_name="Supplier-Ingredient Mapping",
        is_demo_data=True, uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir,
    )

    # Viewer cannot discover or propose
    with pytest.raises(AuthorizationError):
        discover_and_stage_relationships(actor_user_id=users["viewer"], db_path=db_file)

    discovered = discover_and_stage_relationships(actor_user_id=users["analyst"], db_path=db_file)
    assert len(discovered) >= 1
    sup_link = next(
        r for r in discovered
        if r["parent_dataset_id"] == res_sup_v1.dataset_id and r["child_dataset_id"] == res_map.dataset_id
    )
    assert sup_link["validation_status"] == "Pending Confirmation"

    # Pending relationship MUST NOT create RI penalty in Stage 4
    qa_pending = run_quality_assessment(res_map.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa_pending["referential_score"] is None

    # Analyst cannot confirm/reject/deactivate
    for perm_call in (
        lambda: confirm_relationship(sup_link["relationship_id"], reviewer_id=users["analyst"], db_path=db_file),
        lambda: reject_relationship(sup_link["relationship_id"], reviewer_id=users["analyst"], reason="Test", db_path=db_file),
        lambda: deactivate_relationship(sup_link["relationship_id"], reviewer_id=users["analyst"], reason="Test", db_path=db_file),
    ):
        with pytest.raises(AuthorizationError):
            perm_call()

    # Data Steward confirms -> becomes Broken / Orphans Found (SUP-9991, SUP-9992 + duplicate parent keys)
    confirmed = confirm_relationship(sup_link["relationship_id"], reviewer_id=users["steward"], db_path=db_file)
    assert confirmed["validation_status"] == "Broken / Orphans Found"

    # Stage 4 now evaluates RI on the confirmed active relationship
    qa_confirmed = run_quality_assessment(res_map.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa_confirmed["referential_score"] is not None and qa_confirmed["referential_score"] < 100.0

    # Deactivate requires reason and excludes link from Stage 4 RI
    with pytest.raises(ValidationError):
        deactivate_relationship(sup_link["relationship_id"], reviewer_id=users["steward"], reason="", db_path=db_file)

    deactivated = deactivate_relationship(
        sup_link["relationship_id"], reviewer_id=users["steward"], reason="Superseded by v2 link.", db_path=db_file
    )
    assert deactivated["validation_status"] == "Inactive"
    qa_deactivated = run_quality_assessment(res_map.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa_deactivated["referential_score"] is None

    # Revalidate keeps Inactive status while refreshing metrics
    reval = revalidate_relationship(sup_link["relationship_id"], actor_user_id=users["analyst"], db_path=db_file)
    assert reval["validation_status"] == "Inactive"

    # Version revalidation on v2 suppliers
    res_sup_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv", logical_name="Suppliers", confirm_new_version=True,
        is_demo_data=True, uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir,
    )
    v2_prop = propose_relationship(
        parent_dataset_id=res_sup_v2.dataset_id,
        parent_column="supplier_id",
        child_dataset_id=res_map.dataset_id,
        child_column="supplier_id",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    assert v2_prop["duplicate_parent_keys"] == 0
    assert v2_prop["validation_status"] == "Pending Confirmation"

    # Rollback test on reject_relationship
    def boom(*args, **kwargs):
        raise RuntimeError("Simulated rollback")

    monkeypatch.setattr(repo, "insert_audit_log", boom)
    with pytest.raises(RuntimeError, match="Simulated rollback"):
        reject_relationship(v2_prop["relationship_id"], reviewer_id=users["admin"], reason="Should rollback", db_path=db_file)
    still_pending = list_relationships(dataset_id=res_sup_v2.dataset_id, db_path=db_file)[0]
    assert still_pending["validation_status"] == "Pending Confirmation"

    hist = get_relationship_history(sup_link["relationship_id"], db_path=db_file)
    assert len(hist) >= 4


def test_high_confidence_with_orphans_exposed_separately_and_composite_key_proposal(
    tmp_path: Path,
    stage5_rel_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_rel_env

    # 1. Parent + child where column name, business key, uniqueness, types match strongly (high confidence)
    #    yet child has an orphan record -> RI < 100% and exposed separately from discovery_confidence_score
    p_single = tmp_path / "parent_vendors.csv"
    p_single.write_text(
        "vendor_id,vendor_name\nV-1,Alpha\nV-2,Beta\nV-3,Gamma\nV-4,Delta\nV-5,Epsilon\n",
        encoding="utf-8",
    )
    c_single = tmp_path / "child_orders.csv"
    c_single.write_text(
        "order_id,vendor_id,amount\nO-1,V-1,10\nO-2,V-2,20\nO-3,V-3,30\nO-4,V-4,40\nO-5,V-999,50\n",
        encoding="utf-8",
    )
    p_res = ingest_and_profile_file(p_single, logical_name="Parent Vendors", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)
    c_res = ingest_and_profile_file(c_single, logical_name="Child Orders", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)

    cands = discover_and_stage_relationships(actor_user_id=users["analyst"], dataset_ids=[p_res.dataset_id, c_res.dataset_id], db_path=db_file)
    link = next(r for r in cands if r["parent_dataset_id"] == p_res.dataset_id and r["child_dataset_id"] == c_res.dataset_id)
    assert link["validation_status"] == "Pending Confirmation"
    # High confidence (~88) despite 1 orphan (80% RI); both metrics exposed separately
    assert link["discovery_confidence_score"] == link["confidence_score"]
    assert link["discovery_confidence_score"] >= 80.0
    assert link["referential_integrity_pct"] == pytest.approx(80.0, abs=0.01)
    assert link["discovery_confidence_score"] != link["referential_integrity_pct"]
    assert "Orphans Found (1)" in link["referential_integrity_status"]
    assert "confidence_vs_ri_explanation" in link["evidence"]

    # Pending relationship must still leave Stage 4 RI as Not Assessed (None)
    qa_pend = run_quality_assessment(c_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa_pend["referential_score"] is None

    # 2. Manual composite-key relationship proposal + partial-null & orphan separation + Stage 4 RI integration
    p_comp = tmp_path / "sup_ing_master.csv"
    p_comp.write_text(
        "supplier_id,ingredient_id,contract_status\nSUP-1,ING-1,Active\nSUP-1,ING-2,Active\nSUP-2,ING-1,Active\n",
        encoding="utf-8",
    )
    c_comp = tmp_path / "batch_allocations.csv"
    c_comp.write_text(
        "alloc_id,sup_code,ing_code,qty\n"
        "A-1,SUP-1,ING-1,100\n"
        "A-2,SUP-2,ING-1,200\n"
        "A-3,SUP-1,,50\n"        # partial NULL FK -> null_fk_count=1, NOT orphan
        "A-4,SUP-2,ING-99,75\n", # complete composite orphan -> orphan_count=1
        encoding="utf-8",
    )
    pm_res = ingest_and_profile_file(p_comp, logical_name="ApprovedPairs", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)
    cc_res = ingest_and_profile_file(c_comp, logical_name="BatchAllocations", uploaded_by=users["analyst"], db_path=db_file, uploads_dir=uploads_dir)

    with pytest.raises(ValidationError, match="matching arity"):
        propose_relationship(
            parent_dataset_id=pm_res.dataset_id,
            parent_column=["supplier_id", "ingredient_id"],
            child_dataset_id=cc_res.dataset_id,
            child_column=["sup_code"],
            actor_user_id=users["analyst"],
            db_path=db_file,
        )

    comp_prop = propose_relationship(
        parent_dataset_id=pm_res.dataset_id,
        parent_column=["supplier_id", "ingredient_id"],
        child_dataset_id=cc_res.dataset_id,
        child_column=["sup_code", "ing_code"],
        relationship_type="One-to-Many",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    assert comp_prop["is_composite_key"] is True
    assert comp_prop["parent_columns"] == ["supplier_id", "ingredient_id"]
    assert comp_prop["child_columns"] == ["sup_code", "ing_code"]
    assert comp_prop["null_fk_count"] == 1
    assert comp_prop["evidence"]["partial_null_fk_count"] == 1
    assert comp_prop["matched_count"] == 2
    assert comp_prop["orphan_count"] == 1
    assert comp_prop["referential_integrity_pct"] == pytest.approx(66.67, abs=0.01)
    assert comp_prop["discovery_confidence_score"] != comp_prop["referential_integrity_pct"]

    confirmed_comp = confirm_relationship(comp_prop["relationship_id"], reviewer_id=users["steward"], db_path=db_file)
    assert confirmed_comp["validation_status"] == "Broken / Orphans Found"

    # Stage 4 RI must evaluate composite keys cleanly (2 matching, 1 orphan = 66.67%; partial null not counted as orphan)
    qa_comp = run_quality_assessment(cc_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa_comp["referential_score"] == pytest.approx(66.67, abs=0.01)
