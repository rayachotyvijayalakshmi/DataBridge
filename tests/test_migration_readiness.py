"""Stage 5 tests for Migration Readiness Assessment, Recommendations, and all 11 datasets."""

from __future__ import annotations

import secrets
from pathlib import Path

import pandas as pd
import pytest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError
from db.connection import get_connection
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.classification_service import classify_and_save_dataset, confirm_classification
from services.dataset_service import ingest_and_profile_file, update_business_keys
from services.metadata_service import approve_metadata, propose_or_update_metadata
from services.migration_service import (
    assess_migration_readiness,
    get_latest_readiness,
    get_recommendations,
    update_recommendation_status,
)
from services.quality_service import run_quality_assessment
from services.relationship_service import confirm_relationship, discover_and_stage_relationships, propose_relationship


@pytest.fixture
def stage5_mig_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int]]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage5_mig.db"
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


def _approve_full_governance(did: int, users: dict[str, int], db_file: Path) -> None:
    propose_or_update_metadata(
        did,
        actor_user_id=users["analyst"],
        updates={
            "description": "Approved SnackSphere enterprise dataset.",
            "business_domain": "Supply Chain",
            "business_owner": "Elena Vance",
            "data_steward": "Marcus Chen",
            "source_system": "ERP Core",
            "target_system": "SnackSphere S/4HANA ERP",
            "sensitivity": "Internal",
            "dataset_status": "Active",
        },
        submit_for_review=True,
        db_path=db_file,
    )
    approve_metadata(did, reviewer_id=users["steward"], db_path=db_file)
    classify_and_save_dataset(did, actor_user_id=users["analyst"], db_path=db_file)
    confirm_classification(did, reviewer_id=users["steward"], db_path=db_file)


def test_migration_readiness_outcomes_and_cannot_assess(
    tmp_path: Path,
    stage5_mig_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_mig_env

    # 1. Empty 0-row dataset -> Cannot Assess
    empty_csv = tmp_path / "empty_ds.csv"
    empty_csv.write_text("id,name\n", encoding="utf-8")
    empty_res = ingest_and_profile_file(empty_csv, logical_name="EmptyDS", db_path=db_file, uploads_dir=uploads_dir)
    run_quality_assessment(empty_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    r_empty = assess_migration_readiness(empty_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_empty["readiness_outcome"] == "Cannot Assess"
    assert r_empty["overall_readiness_score"] is None

    # 2. Clean suppliers_v2 without metadata approval -> Needs Remediation
    sup_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    # Missing Stage 4 quality assessment -> Cannot Assess
    r_no_qa = assess_migration_readiness(sup_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_no_qa["readiness_outcome"] == "Cannot Assess"

    run_quality_assessment(sup_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    r_unapproved = assess_migration_readiness(sup_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_unapproved["readiness_outcome"] == "Needs Remediation"
    assert any("Owner" in b for b in r_unapproved["blocking_issues"])

    # 3. Approve metadata + confirm classification -> Ready with Conditions (RI Not Assessed warning)
    _approve_full_governance(sup_v2.dataset_id, users, db_file)
    r_cond = assess_migration_readiness(sup_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_cond["readiness_outcome"] == "Ready with Conditions"
    assert r_cond["overall_readiness_score"] >= 85.0

    # 4. Clean child dataset with confirmed valid relationship + full governance -> Ready for Migration
    clean_map_csv = tmp_path / "clean_sup_map.csv"
    clean_map_csv.write_text("map_id,supplier_id,lead_days\nM-1,SUP-0001,5\nM-2,SUP-0002,7\n", encoding="utf-8")
    map_res = ingest_and_profile_file(clean_map_csv, logical_name="Clean Map", db_path=db_file, uploads_dir=uploads_dir)
    rel = propose_relationship(
        parent_dataset_id=sup_v2.dataset_id,
        parent_column="supplier_id",
        child_dataset_id=map_res.dataset_id,
        child_column="supplier_id",
        actor_user_id=users["analyst"],
        db_path=db_file,
    )
    confirm_relationship(rel["relationship_id"], reviewer_id=users["steward"], db_path=db_file)
    run_quality_assessment(map_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    _approve_full_governance(map_res.dataset_id, users, db_file)
    r_ready = assess_migration_readiness(map_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_ready["readiness_outcome"] == "Ready for Migration"
    assert r_ready["blocking_issues"] == []

    # 5. Deprecated lifecycle OR missing business key -> Not Ready
    propose_or_update_metadata(
        map_res.dataset_id,
        actor_user_id=users["analyst"],
        updates={"dataset_status": "Deprecated"},
        submit_for_review=True,
        db_path=db_file,
    )
    approve_metadata(map_res.dataset_id, reviewer_id=users["admin"], db_path=db_file)
    r_dep = assess_migration_readiness(map_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_dep["readiness_outcome"] == "Not Ready"

    # Reset Active and clear business key -> Target incompatibility -> Not Ready
    propose_or_update_metadata(
        map_res.dataset_id, actor_user_id=users["analyst"], updates={"dataset_status": "Active"}, submit_for_review=True, db_path=db_file
    )
    approve_metadata(map_res.dataset_id, reviewer_id=users["admin"], db_path=db_file)
    update_business_keys(dataset_id=map_res.dataset_id, key_columns=[], updated_by=users["admin"], db_path=db_file)
    r_nokey = assess_migration_readiness(map_res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert r_nokey["readiness_outcome"] == "Not Ready"


def test_recommendations_rbac_and_full_11_snacksphere_pipeline(
    stage5_mig_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_mig_env
    specs = [
        ("suppliers.csv", "Suppliers", None, False),
        ("suppliers_v2.csv", "Suppliers", None, True),
        ("products.xlsx", "Products", "Products_Master", False),
        ("ingredients.csv", "Ingredients", None, False),
        ("manufacturing_plants.csv", "Manufacturing Plants", None, False),
        ("product_categories.csv", "Product Categories", None, False),
        ("supplier_ingredient_mapping.csv", "Supplier-Ingredient Mapping", None, False),
        ("product_ingredient_mapping.xlsx", "Product-Ingredient Mapping", "BOM_Mappings", False),
        ("customers.csv", "Customers", None, False),
        ("sales_transactions.csv", "Sales Transactions", None, False),
        ("production_batches.xlsx", "Production Batches", "Batches", False),
    ]
    ds_ids: dict[str, int] = {}
    for fname, lname, sheet, is_v2 in specs:
        res = ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / fname,
            logical_name=lname,
            sheet_name=sheet,
            confirm_new_version=is_v2,
            is_demo_data=True,
            uploaded_by=users["analyst"],
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
        ds_ids[fname] = res.dataset_id
        classify_and_save_dataset(res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)

    # Discover relationships across active datasets (all start Pending Confirmation)
    cands = discover_and_stage_relationships(actor_user_id=users["analyst"], db_path=db_file)
    assert len(cands) >= 6
    assert all(c["validation_status"] == "Pending Confirmation" for c in cands)

    # Confirm key SnackSphere relationships -> some Confirmed Valid, some Broken / Orphans Found
    for c in cands:
        confirm_relationship(c["relationship_id"], reviewer_id=users["steward"], db_path=db_file)

    # Run Stage 4 quality + Stage 5 readiness on all 11 files
    for fname, did in ds_ids.items():
        run_quality_assessment(did, actor_user_id=users["analyst"], db_path=db_file)
        if fname == "suppliers_v2.csv":
            _approve_full_governance(did, users, db_file)
        readiness = assess_migration_readiness(did, actor_user_id=users["analyst"], db_path=db_file)
        assert readiness["readiness_outcome"] in (
            "Ready for Migration",
            "Ready with Conditions",
            "Needs Remediation",
            "Not Ready",
        )
        assert get_latest_readiness(did, db_path=db_file) is not None

    # Viewer blocked from assessing or updating recommendations; Analyst cannot Accepted Risk
    with pytest.raises(AuthorizationError):
        assess_migration_readiness(ds_ids["suppliers.csv"], actor_user_id=users["viewer"], db_path=db_file)

    recs = get_recommendations(dataset_id=ds_ids["suppliers.csv"], db_path=db_file)
    assert len(recs) >= 1
    with pytest.raises(AuthorizationError):
        update_recommendation_status(recs[0]["mig_rec_id"], actor_user_id=users["viewer"], new_status="In Progress", db_path=db_file)
    with pytest.raises(AuthorizationError):
        update_recommendation_status(recs[0]["mig_rec_id"], actor_user_id=users["analyst"], new_status="Accepted Risk", db_path=db_file)
    updated_rec = update_recommendation_status(
        recs[0]["mig_rec_id"], actor_user_id=users["steward"], new_status="Accepted Risk", db_path=db_file
    )
    assert updated_rec["status"] == "Accepted Risk"


def test_repeated_readiness_assessment_consistency_and_recommendation_preservation(
    stage5_mig_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_mig_env
    res_sup = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    classify_and_save_dataset(res_sup.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    qa1 = run_quality_assessment(res_sup.dataset_id, actor_user_id=users["analyst"], db_path=db_file)

    r1 = assess_migration_readiness(res_sup.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    recs_after_1 = get_recommendations(dataset_id=res_sup.dataset_id, db_path=db_file)
    assert len(recs_after_1) >= 2
    # Every blocker must trace cleanly to evidence fields
    assert r1["evidence"]["blocker_count"] == len(r1["blocking_issues"])
    assert r1["evidence"]["business_owner"] == "Unassigned"
    assert isinstance(r1["evidence"]["missing_mandatory_fields"], list)

    # Mark one recommendation as Accepted Risk and repeat readiness assessment
    first_rec = recs_after_1[0]
    update_recommendation_status(
        first_rec["mig_rec_id"],
        actor_user_id=users["steward"],
        new_status="Accepted Risk",
        db_path=db_file,
    )
    r2 = assess_migration_readiness(res_sup.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    recs_after_2 = get_recommendations(dataset_id=res_sup.dataset_id, db_path=db_file)

    assert r2["overall_readiness_score"] == r1["overall_readiness_score"]
    assert r2["readiness_outcome"] == r1["readiness_outcome"]
    assert r2["blocking_issues"] == r1["blocking_issues"]
    assert r2["warnings"] == r1["warnings"]
    # Must preserve the Accepted Risk recommendation without duplicating it as Open
    matching = [r for r in recs_after_2 if r["category"] == first_rec["category"] and r["description"] == first_rec["description"]]
    assert len(matching) == 1
    assert matching[0]["status"] == "Accepted Risk"
    # Stage 4 quality score unchanged by readiness assessment or recommendation acceptance
    qa2 = run_quality_assessment(res_sup.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert qa2["overall_quality_score"] == qa1["overall_quality_score"]
