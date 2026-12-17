"""Stage 3 comprehensive tests for classification engine, persistence, RBAC, and history."""

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from core.config import DATA_CATEGORIES, SAMPLE_DATASETS_DIR
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from db import repositories as repo
from db.connection import get_connection, transaction
from db.migrations import apply_migrations
from engines.classification import ENGINE_VERSION, ClassificationInput, classify_dataset
from engines.profiler import profile_dataframe
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.classification_service import (
    classify_and_save_dataset,
    confirm_classification,
    get_classification_history,
    get_dataset_classification,
    list_classifications,
    override_classification,
    reject_classification,
)
from services.dataset_service import ingest_and_profile_file


@pytest.fixture
def stage3_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, int]]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage3.db"
    uploads_dir = tmp_path / "raw_uploads"
    init_database(db_path=db_file)

    conn = get_connection(db_file)
    try:
        user_ids = {
            r["username"]: int(r["user_id"])
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
    finally:
        conn.close()
    return db_file, uploads_dir, user_ids


def _ingest_all_11_samples(db_file: Path, uploads_dir: Path, actor_id: int) -> dict[str, int]:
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
    dataset_ids: dict[str, int] = {}
    for fname, logical_name, sheet, is_v2 in specs:
        res = ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / fname,
            logical_name=logical_name,
            sheet_name=sheet,
            confirm_new_version=is_v2,
            is_demo_data=True,
            uploaded_by=actor_id,
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
        dataset_ids[fname] = res.dataset_id
    return dataset_ids


def test_classify_all_11_snacksphere_datasets_and_v2_fresh_assessment(
    stage3_db: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage3_db
    ds_ids = _ingest_all_11_samples(db_file, uploads_dir, users["analyst"])

    # Confirm suppliers v1 before classifying v2 to prove v2 gets a fresh Pending Review
    classify_and_save_dataset(ds_ids["suppliers.csv"], actor_user_id=users["analyst"], db_path=db_file)
    confirm_classification(ds_ids["suppliers.csv"], reviewer_id=users["steward"], db_path=db_file)

    expected_categories = {
        "suppliers.csv": "Master Data",
        "suppliers_v2.csv": "Master Data",
        "products.xlsx": "Master Data",
        "ingredients.csv": "Master Data",
        "manufacturing_plants.csv": "Master Data",
        "product_categories.csv": "Reference Data",
        "supplier_ingredient_mapping.csv": "Relational / Mapping Data",
        "product_ingredient_mapping.xlsx": "Relational / Mapping Data",
        "customers.csv": "Master Data",
        "sales_transactions.csv": "Transactional Data",
        "production_batches.xlsx": "Transactional Data",
    }

    for fname, expected_cat in expected_categories.items():
        if fname == "suppliers.csv":
            rec = get_dataset_classification(ds_ids[fname], db_path=db_file)
            assert rec is not None and rec["review_status"] == "Confirmed"
        else:
            rec = classify_and_save_dataset(ds_ids[fname], actor_user_id=users["analyst"], db_path=db_file)
            assert rec["review_status"] == "Pending Review"
            assert rec["final_category"] is None
        assert rec["recommended_category"] == expected_cat, f"{fname} classified as {rec['recommended_category']}"
        assert set(rec["category_scores"].keys()) == set(DATA_CATEGORIES)
        assert rec["engine_version"] == ENGINE_VERSION
        assert 15.0 <= rec["confidence_score"] <= 98.0
        assert len(rec["positive_evidence"]) >= 1
        assert len(rec["explanation"]) > 20

    # Verify v1 remained Confirmed while v2 is Pending Review
    v1_cls = get_dataset_classification(ds_ids["suppliers.csv"], db_path=db_file)
    v2_cls = get_dataset_classification(ds_ids["suppliers_v2.csv"], db_path=db_file)
    assert v1_cls is not None and v1_cls["review_status"] == "Confirmed"
    assert v2_cls is not None and v2_cls["review_status"] == "Pending Review"
    assert len(list_classifications(db_path=db_file)) == 10  # 10 active current logical datasets


def test_historical_and_configuration_dataset_classification() -> None:
    hist_df = pd.DataFrame(
        {
            "legacy_id": ["ARC-001", "ARC-002", "ARC-003"],
            "snapshot_date": ["2021-06-30", "2021-12-31", "2022-03-15"],
            "archived_at": ["2022-04-01", "2022-04-01", "2022-04-01"],
            "fiscal_year": [2021, 2021, 2022],
        }
    )
    hist_prof = profile_dataframe(hist_df, dataset_name="Legacy Sales Archive 2021")
    hist_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Legacy Sales Archive 2021",
            original_filename="legacy_sales_archive_2021.csv",
            row_count=hist_prof.row_count,
            column_count=hist_prof.column_count,
            columns=[c.__dict__ for c in hist_prof.columns],
            business_key_columns=hist_prof.business_key_columns,
            metadata={"refresh_frequency": "Legacy/Static", "dataset_status": "Archived"},
        )
    )
    assert hist_rec.recommended_category == "Historical / Archival Data"
    assert hist_rec.confidence_score >= 70.0

    cfg_df = pd.DataFrame(
        {
            "param_key": ["COCOA_TEMP_RANGE", "OAT_HUMIDITY_LIMIT", "LINE_SPEED_MAX"],
            "min_temp_c": [12.0, 30.0, 100.0],
            "max_temp_c": [18.0, 55.0, 240.0],
            "tolerance": [0.5, 2.0, 5.0],
            "is_enabled": ["Yes", "Yes", "No"],
        }
    )
    cfg_prof = profile_dataframe(cfg_df, dataset_name="Plant Threshold Configuration")
    cfg_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Plant Threshold Configuration",
            original_filename="plant_threshold_configuration.csv",
            row_count=cfg_prof.row_count,
            column_count=cfg_prof.column_count,
            columns=[c.__dict__ for c in cfg_prof.columns],
            business_key_columns=cfg_prof.business_key_columns,
        )
    )
    assert cfg_rec.recommended_category == "Configuration / Operational Data"
    assert cfg_rec.confidence_score >= 70.0


def test_ambiguous_missing_metadata_confidence_and_alternatives() -> None:
    ambig_df = pd.DataFrame(
        {
            "col_a": ["X1", "X2", "X3", "X4"],
            "col_b": [10, 20, 30, 40],
        }
    )
    ambig_prof = profile_dataframe(ambig_df, dataset_name="Misc Extract")
    ambig_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Misc Extract",
            original_filename="misc_extract.csv",
            row_count=ambig_prof.row_count,
            column_count=ambig_prof.column_count,
            columns=[c.__dict__ for c in ambig_prof.columns],
            business_key_columns=ambig_prof.business_key_columns,
            metadata={},
        )
    )
    assert ambig_rec.is_ambiguous is True
    assert ambig_rec.confidence_score < 45.0
    assert len(ambig_rec.contradictory_evidence) == 0 or ambig_rec.confidence_score < 45.0

    # Mixed Master vs Transactional signals -> should yield alternatives & lower confidence than clean master
    mixed_df = pd.DataFrame(
        {
            "supplier_id": ["SUP-001", "SUP-001", "SUP-002", "SUP-003"],
            "product_id": ["PRD-001", "PRD-002", "PRD-001", "PRD-002"],
            "transaction_date": ["2025-05-01", "2025-05-02", "2025-05-03", "2025-05-04"],
            "quantity": [10, 20, 15, 25],
            "contact_email": ["a@vendor-demo.example", "b@vendor-demo.example", "c@vendor-demo.example", "d@vendor-demo.example"],
        }
    )
    mixed_prof = profile_dataframe(mixed_df, dataset_name="Supplier Activity")
    mixed_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Supplier Activity",
            original_filename="supplier_activity.csv",
            row_count=mixed_prof.row_count,
            column_count=mixed_prof.column_count,
            columns=[c.__dict__ for c in mixed_prof.columns],
            business_key_columns=mixed_prof.business_key_columns,
            metadata={},
        )
    )
    assert len(mixed_rec.alternatives) >= 1
    assert mixed_rec.confidence_score < 85.0


def test_human_review_workflow_override_reject_history_and_audit(
    stage3_db: tuple[Path, Path, dict[str, int]],
) -> None:
    db_file, uploads_dir, users = stage3_db
    res = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    ds_id = res.dataset_id

    initial = classify_and_save_dataset(ds_id, actor_user_id=users["analyst"], db_path=db_file)
    assert initial["review_status"] == "Pending Review"
    assert initial["final_category"] is None

    # Confirm
    confirmed = confirm_classification(ds_id, reviewer_id=users["steward"], db_path=db_file)
    assert confirmed["review_status"] == "Confirmed"
    assert confirmed["final_category"] == "Master Data"
    assert confirmed["reviewer_username"] == "steward"

    # Override validation errors
    with pytest.raises(ValidationError, match="override reason"):
        override_classification(
            ds_id, reviewer_id=users["admin"], new_category="Reference Data", reason="  ", db_path=db_file
        )
    with pytest.raises(ValidationError, match="Invalid classification category"):
        override_classification(
            ds_id, reviewer_id=users["admin"], new_category="Made Up Category", reason="Valid reason", db_path=db_file
        )

    # Valid override
    overridden = override_classification(
        ds_id,
        reviewer_id=users["admin"],
        new_category="Reference Data",
        reason="Used solely as an approved vendor lookup list in legacy ERP.",
        db_path=db_file,
    )
    assert overridden["review_status"] == "Overridden"
    assert overridden["final_category"] == "Reference Data"
    assert "approved vendor lookup" in overridden["override_reason"]

    # Rejection workflow preserves history
    with pytest.raises(ValidationError, match="rejection reason"):
        reject_classification(ds_id, reviewer_id=users["steward"], reason="", db_path=db_file)

    rejected = reject_classification(
        ds_id,
        reviewer_id=users["steward"],
        reason="Requires schema split before assigning governance category.",
        db_path=db_file,
    )
    assert rejected["review_status"] == "Rejected"
    assert rejected["final_category"] is None

    # Re-assess after rejection
    reassessed = classify_and_save_dataset(ds_id, actor_user_id=users["analyst"], db_path=db_file)
    assert reassessed["review_status"] == "Pending Review"

    history = get_classification_history(ds_id, db_path=db_file)
    assert [h["event_type"] for h in history] == [
        "RECOMMENDED",
        "CONFIRMED",
        "OVERRIDDEN",
        "REJECTED",
        "REASSESSED",
    ]
    assert history[3]["override_reason"] == "Requires schema split before assigning governance category."

    conn = get_connection(db_file)
    try:
        logs = repo.list_audit_logs(conn, limit=20)
        actions = {log["action_type"] for log in logs}
        assert {
            "CLASSIFY_DATASET",
            "CONFIRM_CLASSIFICATION",
            "OVERRIDE_CLASSIFICATION",
            "REJECT_CLASSIFICATION",
        }.issubset(actions)
        for log in logs:
            assert "pbkdf2_sha256" not in log["summary"]
    finally:
        conn.close()


def test_rbac_authorization_and_rollback(
    stage3_db: tuple[Path, Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file, uploads_dir, users = stage3_db
    res = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "product_categories.csv",
        logical_name="Product Categories",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    ds_id = res.dataset_id

    # Viewer cannot generate classification
    with pytest.raises(AuthorizationError):
        classify_and_save_dataset(ds_id, actor_user_id=users["viewer"], db_path=db_file)

    # Analyst CAN generate recommendation
    classify_and_save_dataset(ds_id, actor_user_id=users["analyst"], db_path=db_file)

    # Analyst and Viewer CANNOT confirm, override, or reject
    for unauthorized_id in (users["analyst"], users["viewer"]):
        with pytest.raises(AuthorizationError):
            confirm_classification(ds_id, reviewer_id=unauthorized_id, db_path=db_file)
        with pytest.raises(AuthorizationError):
            override_classification(
                ds_id, reviewer_id=unauthorized_id, new_category="Master Data", reason="Test override", db_path=db_file
            )
        with pytest.raises(AuthorizationError):
            reject_classification(ds_id, reviewer_id=unauthorized_id, reason="Test reject", db_path=db_file)

    # Missing dataset raises NotFoundError
    with pytest.raises(NotFoundError):
        classify_and_save_dataset(99999, actor_user_id=users["admin"], db_path=db_file)

    # Transaction rollback test: force failure after upsert inside transaction
    def boom(*args, **kwargs):
        raise RuntimeError("Simulated DB failure")

    monkeypatch.setattr(repo, "insert_audit_log", boom)
    with pytest.raises(RuntimeError, match="Simulated DB failure"):
        confirm_classification(ds_id, reviewer_id=users["admin"], db_path=db_file)

    # Review status must remain Pending Review (rolled back cleanly)
    current = get_dataset_classification(ds_id, db_path=db_file)
    assert current is not None and current["review_status"] == "Pending Review"


def test_legacy_classifications_table_migrates_safely(tmp_path: Path) -> None:
    legacy_db = tmp_path / "legacy_stage0.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE users (user_id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL);
            CREATE TABLE logical_datasets (logical_dataset_id INTEGER PRIMARY KEY, dataset_code TEXT, logical_name TEXT);
            CREATE TABLE datasets (dataset_id INTEGER PRIMARY KEY, logical_dataset_id INTEGER);
            CREATE TABLE classifications (
                classification_id INTEGER PRIMARY KEY AUTOINCREMENT,
                dataset_id INTEGER UNIQUE NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                suggested_category TEXT NOT NULL,
                confirmed_category TEXT,
                confidence_score REAL NOT NULL,
                rationale TEXT NOT NULL,
                status TEXT NOT NULL,
                reviewed_by INTEGER REFERENCES users(user_id),
                reviewed_at TEXT
            );
            INSERT INTO users (user_id, username) VALUES (1, 'steward');
            INSERT INTO logical_datasets VALUES (1, 'DS-0001', 'Legacy Map');
            INSERT INTO datasets VALUES (1, 1);
            INSERT INTO classifications VALUES (
                1, 1, 'Mapping Data', 'Mapping Data', 0.91, 'Legacy rule match', 'Confirmed', 1, '2026-01-01T00:00:00Z'
            );
            """
        )
        applied = apply_migrations(conn)
        conn.commit()
        assert "migrated_classifications_to_stage3" in applied
        migrated = conn.execute("SELECT * FROM classifications WHERE dataset_id = 1").fetchone()
        assert migrated["recommended_category"] == "Relational / Mapping Data"
        assert migrated["final_category"] == "Relational / Mapping Data"
        assert migrated["confidence_score"] == pytest.approx(91.0)
        assert migrated["review_status"] == "Confirmed"
    finally:
        conn.close()


def test_confidence_calibration_across_all_seven_scenarios() -> None:
    # 1. Clear supplier dataset with multiple supporting signals (+ with relationship boost)
    sup_df = pd.read_csv(SAMPLE_DATASETS_DIR / "suppliers.csv")
    sup_prof = profile_dataframe(sup_df, dataset_name="Suppliers")
    sup_5fam = classify_dataset(
        ClassificationInput(
            dataset_name="Suppliers",
            original_filename="suppliers.csv",
            row_count=sup_prof.row_count,
            column_count=sup_prof.column_count,
            columns=[c.__dict__ for c in sup_prof.columns],
            business_key_columns=sup_prof.business_key_columns,
        )
    )
    sup_6fam = classify_dataset(
        ClassificationInput(
            dataset_name="Suppliers",
            original_filename="suppliers.csv",
            row_count=sup_prof.row_count,
            column_count=sup_prof.column_count,
            columns=[c.__dict__ for c in sup_prof.columns],
            business_key_columns=sup_prof.business_key_columns,
            relationship_summary={"incoming_count": 2, "outgoing_count": 0},
        )
    )
    assert sup_5fam.recommended_category == "Master Data"
    assert sup_5fam.confidence_breakdown["supporting_family_count"] == 5
    assert sup_6fam.confidence_breakdown["supporting_family_count"] == 6
    assert sup_6fam.confidence_score > sup_5fam.confidence_score

    # 2. Dataset named suppliers.csv containing unrelated transactional columns
    txn_cols_df = pd.DataFrame(
        {
            "transaction_id": [f"TXN-{i:04d}" for i in range(1, 25)],
            "transaction_date": ["2026-01-10"] * 24,
            "customer_id": [f"CUST-{(i % 4) + 1:03d}" for i in range(24)],
            "product_id": [f"PRD-{(i % 5) + 1:03d}" for i in range(24)],
            "quantity": [10 + i for i in range(24)],
            "total_amount_usd": [100.0 + i for i in range(24)],
        }
    )
    mis_prof = profile_dataframe(txn_cols_df, dataset_name="Suppliers")
    mis_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Suppliers",
            original_filename="suppliers.csv",
            row_count=mis_prof.row_count,
            column_count=mis_prof.column_count,
            columns=[c.__dict__ for c in mis_prof.columns],
            business_key_columns=mis_prof.business_key_columns,
        )
    )
    clean_txn_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Sales Transactions",
            original_filename="sales_transactions.csv",
            row_count=mis_prof.row_count,
            column_count=mis_prof.column_count,
            columns=[c.__dict__ for c in mis_prof.columns],
            business_key_columns=mis_prof.business_key_columns,
        )
    )
    assert mis_rec.recommended_category == "Transactional Data"
    assert mis_rec.confidence_score < clean_txn_rec.confidence_score
    assert len(mis_rec.contradictory_evidence) >= 1

    # 3. Dataset with misleading historical naming but active 2026 operational columns
    hist_prof = profile_dataframe(txn_cols_df, dataset_name="Historical Archive 2022")
    hist_mis = classify_dataset(
        ClassificationInput(
            dataset_name="Historical Archive 2022",
            original_filename="historical_archive_2022.csv",
            row_count=hist_prof.row_count,
            column_count=hist_prof.column_count,
            columns=[c.__dict__ for c in hist_prof.columns],
            business_key_columns=hist_prof.business_key_columns,
        )
    )
    assert hist_mis.is_ambiguous is True
    assert hist_mis.confidence_score < clean_txn_rec.confidence_score
    assert any(a["category"] == "Historical / Archival Data" for a in hist_mis.alternatives)

    # 4. Dataset with insufficient column metadata (and name-only suppliers.csv)
    sparse_df = pd.DataFrame({"col_1": ["A", "B", "C"], "col_2": [1, 2, 3]})
    sparse_prof = profile_dataframe(sparse_df, dataset_name="Suppliers")
    name_only_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Suppliers",
            original_filename="suppliers.csv",
            row_count=sparse_prof.row_count,
            column_count=sparse_prof.column_count,
            columns=[c.__dict__ for c in sparse_prof.columns],
            business_key_columns=sparse_prof.business_key_columns,
        )
    )
    assert name_only_rec.is_ambiguous is True
    assert name_only_rec.confidence_breakdown["non_name_family_count"] == 0
    assert name_only_rec.confidence_score <= 38.0

    # 5. Conflicting master and transactional signals
    conflict_df = pd.DataFrame(
        {
            "supplier_id": ["SUP-001", "SUP-001", "SUP-002", "SUP-003"],
            "product_id": ["PRD-001", "PRD-002", "PRD-001", "PRD-002"],
            "transaction_date": ["2026-02-01", "2026-02-02", "2026-02-03", "2026-02-04"],
            "quantity": [12, 18, 9, 30],
            "contact_email": [
                "a@vendor-demo.example",
                "b@vendor-demo.example",
                "c@vendor-demo.example",
                "d@vendor-demo.example",
            ],
        }
    )
    conf_prof = profile_dataframe(conflict_df, dataset_name="Supplier Registry")
    conf_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Supplier Registry",
            original_filename="supplier_registry.csv",
            row_count=conf_prof.row_count,
            column_count=conf_prof.column_count,
            columns=[c.__dict__ for c in conf_prof.columns],
            business_key_columns=conf_prof.business_key_columns,
        )
    )
    assert len(conf_rec.contradictory_evidence) >= 1
    assert conf_rec.confidence_score < sup_5fam.confidence_score

    # 6. Strong mapping keys and mapping attributes
    map_df = pd.read_csv(SAMPLE_DATASETS_DIR / "supplier_ingredient_mapping.csv")
    map_prof = profile_dataframe(map_df, dataset_name="Supplier-Ingredient Mapping")
    map_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Supplier-Ingredient Mapping",
            original_filename="supplier_ingredient_mapping.csv",
            row_count=map_prof.row_count,
            column_count=map_prof.column_count,
            columns=[c.__dict__ for c in map_prof.columns],
            business_key_columns=map_prof.business_key_columns,
        )
    )
    map_with_rels = classify_dataset(
        ClassificationInput(
            dataset_name="Supplier-Ingredient Mapping",
            original_filename="supplier_ingredient_mapping.csv",
            row_count=map_prof.row_count,
            column_count=map_prof.column_count,
            columns=[c.__dict__ for c in map_prof.columns],
            business_key_columns=map_prof.business_key_columns,
            relationship_summary={"incoming_count": 0, "outgoing_count": 2},
        )
    )
    assert map_rec.recommended_category == "Relational / Mapping Data"
    assert "business_key" in map_rec.confidence_breakdown["supporting_families"]
    assert map_with_rels.confidence_score > map_rec.confidence_score

    # 7. Removing independent supporting evidence progressively lowers confidence
    no_name_sup = classify_dataset(
        ClassificationInput(
            dataset_name="Extract 01",
            original_filename="extract_01.csv",
            row_count=sup_prof.row_count,
            column_count=sup_prof.column_count,
            columns=[c.__dict__ for c in sup_prof.columns],
            business_key_columns=sup_prof.business_key_columns,
        )
    )
    reduced_cols_df = sup_df[["supplier_id", "supplier_name"]].copy()
    reduced_prof = profile_dataframe(reduced_cols_df, dataset_name="Extract 01")
    reduced_rec = classify_dataset(
        ClassificationInput(
            dataset_name="Extract 01",
            original_filename="extract_01.csv",
            row_count=reduced_prof.row_count,
            column_count=reduced_prof.column_count,
            columns=[c.__dict__ for c in reduced_prof.columns],
            business_key_columns=reduced_prof.business_key_columns,
        )
    )
    assert sup_6fam.confidence_score > sup_5fam.confidence_score
    assert sup_5fam.confidence_score > no_name_sup.confidence_score
    assert no_name_sup.confidence_score > reduced_rec.confidence_score
    assert reduced_rec.confidence_score > name_only_rec.confidence_score
