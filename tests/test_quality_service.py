"""Stage 4 integration tests for quality service, Issue Explorer, RBAC, versioning, and migrations."""

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path

import pytest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from db import repositories as repo
from db.connection import get_connection, transaction
from db.migrations import apply_migrations
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.dataset_service import ingest_and_profile_file
from services.quality_service import (
    configure_rule,
    get_assessment_history,
    get_issue_details_with_records,
    get_issue_history,
    get_issues,
    get_latest_assessment,
    list_rules,
    run_quality_assessment,
    update_issue_review_status,
)


@pytest.fixture
def stage4_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int]]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage4.db"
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


def test_issue_management_resolved_status_never_improves_score_and_version_recalculates(
    stage4_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage4_env
    res_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )

    # Analyst can run quality assessment
    a1 = run_quality_assessment(res_v1.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert a1["overall_quality_score"] < 100.0
    assert a1["referential_score"] is None  # No confirmed relationships yet
    assert a1["total_issues_count"] >= 5

    # Filter issues via Issue Explorer queries
    all_v1_issues = get_issues(dataset_id=res_v1.dataset_id, db_path=db_file)
    crit_issues = get_issues(dataset_id=res_v1.dataset_id, severity="Critical", db_path=db_file)
    assert len(crit_issues) == 1
    crit_id = crit_issues[0]["issue_id"]

    # Retrieve affected records read-only
    details = get_issue_details_with_records(crit_id, db_path=db_file)
    assert details["affected_count"] == 4
    assert len(details["affected_records"]) == 4

    # Data Steward updates status: Open -> Under Review -> Resolved
    update_issue_review_status(
        crit_id,
        reviewer_id=users["steward"],
        new_status="Under Review",
        reviewer_notes="Investigating duplicate SUP-0005 and SUP-0012 in ERP vendor master.",
        db_path=db_file,
    )
    resolved = update_issue_review_status(
        crit_id,
        reviewer_id=users["steward"],
        new_status="Resolved",
        reviewer_notes="Remediation submitted for v2 extract.",
        db_path=db_file,
    )
    assert resolved["review_status"] == "Resolved"
    assert len(get_issues(dataset_id=res_v1.dataset_id, review_status="Resolved", db_path=db_file)) == 1

    # CRITICAL RULE: Resolving an issue MUST NOT alter measured quality score of v1
    latest_v1 = get_latest_assessment(res_v1.dataset_id, db_path=db_file)
    assert latest_v1 is not None
    assert latest_v1["overall_quality_score"] == a1["overall_quality_score"]
    assert latest_v1["uniqueness_score"] == a1["uniqueness_score"]

    # Review history & audit logs recorded
    hist = get_issue_history(crit_id, db_path=db_file)
    assert [h["new_status"] for h in hist] == ["Under Review", "Resolved"]

    # Upload v2 remediated dataset -> gets fresh assessment while v1 remains intact
    res_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    a2 = run_quality_assessment(res_v2.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    assert a2["overall_quality_score"] == 100.0
    assert a2["total_issues_count"] == 0
    assert get_latest_assessment(res_v1.dataset_id, db_path=db_file)["overall_quality_score"] == a1["overall_quality_score"]
    assert len(get_assessment_history(res_v1.dataset_id, db_path=db_file)) == 1
    assert len(all_v1_issues) >= 5


def test_rbac_enforcement_and_rollback_in_quality_service(
    stage4_env: tuple[Path, Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file, uploads_dir, users = stage4_env
    res = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "ingredients.csv",
        logical_name="Ingredients",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )

    # Viewer cannot run quality assessment
    with pytest.raises(AuthorizationError):
        run_quality_assessment(res.dataset_id, actor_user_id=users["viewer"], db_path=db_file)

    # Analyst CAN run assessment
    run_quality_assessment(res.dataset_id, actor_user_id=users["analyst"], db_path=db_file)
    issues = get_issues(dataset_id=res.dataset_id, db_path=db_file)
    target_issue_id = issues[0]["issue_id"]

    # Viewer and Analyst CANNOT update issue review status
    for unauthorized in (users["viewer"], users["analyst"]):
        with pytest.raises(AuthorizationError):
            update_issue_review_status(
                target_issue_id,
                reviewer_id=unauthorized,
                new_status="Under Review",
                reviewer_notes="Unauthorized attempt",
                db_path=db_file,
            )

    # Only Admin can configure quality rules
    with pytest.raises(AuthorizationError):
        configure_rule(
            "COMP_OPT_NULL",
            actor_user_id=users["steward"],
            is_enabled=False,
            db_path=db_file,
        )
    updated_rule = configure_rule(
        "COMP_OPT_NULL",
        actor_user_id=users["admin"],
        default_severity="Informational",
        db_path=db_file,
    )
    assert updated_rule["default_severity"] == "Informational"
    assert len(list_rules(db_path=db_file)) == 19

    # Invalid review status & missing ID checks
    with pytest.raises(ValidationError):
        update_issue_review_status(
            target_issue_id, reviewer_id=users["steward"], new_status="FakeStatus", db_path=db_file
        )
    with pytest.raises(NotFoundError):
        get_issue_details_with_records("ISS-NONEXISTENT", db_path=db_file)

    # Rollback safety if audit log insert fails during issue review
    def boom(*args, **kwargs):
        raise RuntimeError("Simulated audit write failure")

    monkeypatch.setattr(repo, "insert_audit_log", boom)
    with pytest.raises(RuntimeError, match="Simulated audit write failure"):
        update_issue_review_status(
            target_issue_id,
            reviewer_id=users["admin"],
            new_status="Accepted Risk",
            reviewer_notes="Should roll back",
            db_path=db_file,
        )
    unchanged = get_issues(dataset_id=res.dataset_id, db_path=db_file)
    target = next(i for i in unchanged if i["issue_id"] == target_issue_id)
    assert target["review_status"] == "Open"


def test_pending_vs_confirmed_relationships_and_all_11_samples(
    stage4_env: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage4_env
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

    # Insert a PENDING (unconfirmed) relationship -> MUST NOT be evaluated in Stage 4!
    with transaction(db_file) as conn:
        conn.execute(
            """
            INSERT INTO relationships (
                parent_dataset_id, parent_column, child_dataset_id, child_column, validation_status
            ) VALUES (?, 'supplier_id', ?, 'supplier_id', 'Pending Confirmation')
            """,
            (ds_ids["suppliers.csv"], ds_ids["supplier_ingredient_mapping.csv"]),
        )

    map_before = run_quality_assessment(
        ds_ids["supplier_ingredient_mapping.csv"], actor_user_id=users["analyst"], db_path=db_file
    )
    assert map_before["referential_score"] is None
    assert not any(
        i["dimension"] == "Referential Integrity"
        for i in get_issues(dataset_id=ds_ids["supplier_ingredient_mapping.csv"], db_path=db_file)
    )

    # Confirm the relationship -> now Referential Integrity IS evaluated and detects SUP-9991, SUP-9992!
    with transaction(db_file) as conn:
        conn.execute(
            """
            UPDATE relationships
            SET validation_status = 'Broken / Orphans Found', confirmed_by = ?
            WHERE child_dataset_id = ?
            """,
            (users["steward"], ds_ids["supplier_ingredient_mapping.csv"]),
        )
    map_after = run_quality_assessment(
        ds_ids["supplier_ingredient_mapping.csv"], actor_user_id=users["analyst"], db_path=db_file
    )
    assert map_after["referential_score"] is not None
    assert map_after["referential_score"] < 100.0
    ri_issues = get_issues(
        dataset_id=ds_ids["supplier_ingredient_mapping.csv"],
        dimension="Referential Integrity",
        db_path=db_file,
    )
    assert len(ri_issues) == 1 and ri_issues[0]["affected_count"] == 2

    # Assess remaining sample datasets cleanly
    for fname, ds_id in ds_ids.items():
        if fname != "supplier_ingredient_mapping.csv":
            a = run_quality_assessment(ds_id, actor_user_id=users["analyst"], db_path=db_file)
            assert a["overall_quality_score"] is not None


def test_stage4_migration_preserves_legacy_issues_and_is_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_dqi.db"
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE users (user_id INTEGER PRIMARY KEY, username TEXT);
            CREATE TABLE logical_datasets (logical_dataset_id INTEGER PRIMARY KEY, dataset_code TEXT, logical_name TEXT);
            CREATE TABLE datasets (dataset_id INTEGER PRIMARY KEY, logical_dataset_id INTEGER);
            CREATE TABLE classifications (classification_id INTEGER PRIMARY KEY, dataset_id INTEGER, recommended_category TEXT, final_category TEXT, confidence_score REAL, category_scores_json TEXT, evidence_json TEXT, explanation TEXT, engine_version TEXT, review_status TEXT, reviewer_id INTEGER, reviewed_at TEXT, override_reason TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE data_quality_issues (
                issue_id TEXT PRIMARY KEY,
                dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                column_name TEXT,
                dimension TEXT NOT NULL,
                rule_code TEXT NOT NULL,
                affected_count INTEGER NOT NULL,
                severity TEXT NOT NULL,
                explanation TEXT NOT NULL,
                suggested_correction TEXT NOT NULL,
                affected_row_indices_json TEXT NOT NULL DEFAULT '[]',
                affected_record_keys_json TEXT NOT NULL DEFAULT '[]',
                review_status TEXT NOT NULL DEFAULT 'Open',
                reviewed_by INTEGER REFERENCES users(user_id),
                reviewed_at TEXT,
                reviewer_notes TEXT,
                detected_at TEXT NOT NULL
            );
            INSERT INTO users VALUES (1, 'steward');
            INSERT INTO logical_datasets VALUES (1, 'DS-0001', 'Test');
            INSERT INTO datasets VALUES (1, 1);
            INSERT INTO data_quality_issues VALUES (
                'ISS-001', 1, 'country', 'Completeness', 'COMP_REQ_NULL', 3, 'High',
                'Missing country', 'Fill country', '[6,14,25]', '["SUP-0007"]',
                'Reviewed', 1, '2026-01-01T00:00:00Z', 'Checked', '2026-01-01T00:00:00Z'
            );
            """
        )
        applied1 = apply_migrations(conn)
        applied2 = apply_migrations(conn)
        conn.commit()
        assert "migrated_data_quality_issues_to_stage4" in applied1
        assert applied2 == []
        migrated = conn.execute("SELECT * FROM data_quality_issues WHERE issue_id = 'ISS-001'").fetchone()
        assert migrated["review_status"] == "Under Review"
        assert migrated["affected_count"] == 3
    finally:
        conn.close()
