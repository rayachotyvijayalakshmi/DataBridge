"""Stage 5 tests for Metadata Catalogue, governance workflows, completeness, and inheritance."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError, ValidationError
from db.connection import get_connection
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.classification_service import classify_and_save_dataset, confirm_classification
from services.dataset_service import ingest_and_profile_file
from services.metadata_service import (
    approve_metadata,
    compare_metadata_versions,
    configure_mandatory_metadata_fields,
    get_dataset_metadata_bundle,
    get_metadata_history,
    propose_or_update_metadata,
    reject_metadata,
    search_catalogue,
    update_column_catalogue_metadata,
)


@pytest.fixture
def stage5_meta_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int]]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage5_meta.db"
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


def test_metadata_creation_completeness_validation_and_governance(
    stage5_meta_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_meta_env
    res = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    did = res.dataset_id

    # Initially Draft with missing mandatory owner/steward -> cannot submit or approve
    bundle = get_dataset_metadata_bundle(did, db_path=db_file)
    assert bundle["metadata"]["approval_status"] == "Draft"
    assert bundle["metadata"]["completeness_report"]["is_valid_for_approval"] is False
    assert "business_owner" in bundle["metadata"]["completeness_report"]["missing_mandatory_fields"]

    with pytest.raises(ValidationError, match="missing mandatory"):
        propose_or_update_metadata(
            did,
            actor_user_id=users["analyst"],
            updates={"business_owner": "Procurement Lead"},
            submit_for_review=True,
            db_path=db_file,
        )
    with pytest.raises(ValidationError, match="missing mandatory"):
        approve_metadata(did, reviewer_id=users["steward"], db_path=db_file)

    # Analyst populates mandatory fields and submits for review
    submitted = propose_or_update_metadata(
        did,
        actor_user_id=users["analyst"],
        updates={
            "description": "Synthetic SnackSphere vendor master dataset.",
            "technical_description": "CSV extract from regional procurement.",
            "business_domain": "Procurement",
            "subdomain": "Direct Materials",
            "business_owner": "Elena Vance",
            "technical_owner": "MDM Platform Team",
            "data_steward": "Marcus Chen",
            "source_system": "Regional ERP",
            "target_system": "SnackSphere S/4HANA",
            "retention_policy": "7 Years",
        },
        submit_for_review=True,
        db_path=db_file,
    )
    assert submitted["approval_status"] == "Pending Review"
    assert submitted["completeness_report"]["is_valid_for_approval"] is True
    assert submitted["completeness_report"]["completeness_score"] > 80.0

    # Column-level catalogue update
    sup_col = next(c for c in bundle["columns"] if c["column_name"] == "supplier_id")
    updated_col = update_column_catalogue_metadata(
        did,
        sup_col["column_id"],
        actor_user_id=users["analyst"],
        updates={
            "business_name": "Vendor Master ID",
            "technical_description": "Zero-padded vendor identifier",
            "is_primary_key": True,
            "is_unique_constraint": True,
            "column_sensitivity": "Internal",
            "validation_notes": "Must match ^SUP-\\d{4}$",
        },
        db_path=db_file,
    )
    assert updated_col["business_name"] == "Vendor Master ID"
    assert updated_col["is_primary_key"] == 1

    # RBAC: Analyst & Viewer cannot approve or reject; Viewer cannot edit
    with pytest.raises(AuthorizationError):
        propose_or_update_metadata(did, actor_user_id=users["viewer"], updates={"subdomain": "X"}, db_path=db_file)
    for unauth in (users["analyst"], users["viewer"]):
        with pytest.raises(AuthorizationError):
            approve_metadata(did, reviewer_id=unauth, db_path=db_file)
        with pytest.raises(AuthorizationError):
            reject_metadata(did, reviewer_id=unauth, reason="No permission", db_path=db_file)

    # Reject requires reason, then Approve succeeds
    with pytest.raises(ValidationError, match="rejection reason"):
        reject_metadata(did, reviewer_id=users["steward"], reason="", db_path=db_file)

    rejected = reject_metadata(
        did, reviewer_id=users["steward"], reason="Clarify retention SLA before approval.", db_path=db_file
    )
    assert rejected["approval_status"] == "Rejected"

    approved = approve_metadata(did, reviewer_id=users["admin"], db_path=db_file)
    assert approved["approval_status"] == "Approved"

    hist = get_metadata_history(did, db_path=db_file)
    assert [h["event_type"] for h in hist] == [
        "CREATED",
        "SUBMITTED",
        "COLUMN_UPDATED",
        "REJECTED",
        "APPROVED",
    ]


def test_metadata_inheritance_version_diff_and_search_filters(
    stage5_meta_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage5_meta_env
    res_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    propose_or_update_metadata(
        res_v1.dataset_id,
        actor_user_id=users["analyst"],
        updates={
            "description": "Vendor master v1",
            "business_domain": "Procurement",
            "business_owner": "Elena Vance",
            "data_steward": "Marcus Chen",
        },
        db_path=db_file,
    )
    classify_and_save_dataset(res_v1.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    confirm_classification(res_v1.dataset_id, reviewer_id=users["steward"], db_path=db_file)

    # Ingest v2 -> inherits metadata & tracks inherited_fields vs edited_fields
    res_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    v2_bundle = get_dataset_metadata_bundle(res_v2.dataset_id, db_path=db_file)
    assert v2_bundle["metadata"]["business_owner"] == "Elena Vance"
    assert "business_owner" in v2_bundle["metadata"]["inherited_fields"]
    assert v2_bundle["metadata"]["edited_fields"] == []

    # Edit only migration_notes on v2 -> inherited vs edited clearly separated
    updated_v2 = propose_or_update_metadata(
        res_v2.dataset_id,
        actor_user_id=users["analyst"],
        updates={"migration_notes": "Deduplicated supplier IDs in v2."},
        db_path=db_file,
    )
    assert "migration_notes" in updated_v2["edited_fields"]
    assert "business_owner" in updated_v2["inherited_fields"]

    # v1 metadata remained untouched
    v1_bundle = get_dataset_metadata_bundle(res_v1.dataset_id, db_path=db_file)
    assert v1_bundle["metadata"]["migration_notes"] == ""

    diff = compare_metadata_versions(res_v1.dataset_id, res_v2.dataset_id, db_path=db_file)
    assert diff["has_changes"] is True
    assert any(d["field"] == "migration_notes" for d in diff["dataset_field_diffs"])

    # Search & filter catalogue
    classify_and_save_dataset(res_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    found = search_catalogue(
        query="Suppl",
        business_domain="Procurement",
        classification_category="Master Data",
        business_owner="Elena Vance",
        lifecycle_status="Active",
        db_path=db_file,
    )
    assert len(found) == 1 and found[0]["dataset_id"] == res_v2.dataset_id

    # Configurable mandatory metadata fields (Admin only)
    with pytest.raises(AuthorizationError):
        configure_mandatory_metadata_fields(["description", "business_owner"], actor_user_id=users["steward"], db_path=db_file)
    new_req = configure_mandatory_metadata_fields(["description", "business_owner"], actor_user_id=users["admin"], db_path=db_file)
    assert new_req == ["description", "business_owner"]


def test_metadata_governance_transaction_rollback(
    stage5_meta_env: tuple[Path, Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from db import repositories as repo

    db_file, uploads_dir, users = stage5_meta_env
    res = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    propose_or_update_metadata(
        res.dataset_id,
        actor_user_id=users["analyst"],
        updates={
            "description": "Clean vendor master",
            "business_domain": "Procurement",
            "business_owner": "Elena Vance",
            "data_steward": "Marcus Chen",
        },
        submit_for_review=True,
        db_path=db_file,
    )

    def boom(*args, **kwargs):
        raise RuntimeError("Simulated metadata rollback")

    monkeypatch.setattr(repo, "insert_audit_log", boom)
    with pytest.raises(RuntimeError, match="Simulated metadata rollback"):
        approve_metadata(res.dataset_id, reviewer_id=users["steward"], db_path=db_file)

    bundle = get_dataset_metadata_bundle(res.dataset_id, db_path=db_file)
    assert bundle["metadata"]["approval_status"] == "Pending Review"
