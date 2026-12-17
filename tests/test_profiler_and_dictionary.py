"""Stage 2 tests for automated profiling, semantic types, composite keys, and privacy-safe Data Dictionary."""

from __future__ import annotations

import secrets
from pathlib import Path

import pandas as pd
import pytest

from core.config import SAMPLE_DATASETS_DIR
from db.connection import get_connection
from engines.profiler import profile_dataframe
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.dataset_service import (
    get_data_dictionary,
    get_version_history,
    ingest_and_profile_file,
    list_active_datasets,
    update_business_keys,
)


@pytest.fixture
def profiled_sample_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "profiled_samples.db"
    uploads_dir = tmp_path / "raw_uploads"
    init_database(db_path=db_file)

    sample_specs = [
        ("suppliers.csv", "Suppliers", None),
        ("products.xlsx", "Products", "Products_Master"),
        ("ingredients.csv", "Ingredients", None),
        ("manufacturing_plants.csv", "Manufacturing Plants", None),
        ("product_categories.csv", "Product Categories", None),
        ("supplier_ingredient_mapping.csv", "Supplier-Ingredient Mapping", None),
        ("product_ingredient_mapping.xlsx", "Product-Ingredient Mapping", "BOM_Mappings"),
        ("customers.csv", "Customers", None),
        ("sales_transactions.csv", "Sales Transactions", None),
        ("production_batches.xlsx", "Production Batches", "Batches"),
    ]
    for fname, logical_name, sheet in sample_specs:
        ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / fname,
            logical_name=logical_name,
            sheet_name=sheet,
            is_demo_data=True,
            uploaded_by=1,
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
    return db_file


def test_all_10_sample_datasets_profiled_and_persisted(profiled_sample_db: Path) -> None:
    active = list_active_datasets(db_path=profiled_sample_db)
    assert len(active) == 10

    by_name = {d["logical_name"]: d for d in active}

    # Check composite keys on mapping datasets
    assert by_name["Supplier-Ingredient Mapping"]["business_key_columns_json"] == '["supplier_id", "ingredient_id"]'
    assert by_name["Product-Ingredient Mapping"]["business_key_columns_json"] == '["product_id", "ingredient_id"]'
    assert by_name["Suppliers"]["business_key_columns_json"] == '["supplier_id"]'
    assert by_name["Products"]["business_key_columns_json"] == '["product_id"]'

    # Check Ingredients empty column, numeric bounds, and allergen_flag semantic type
    ing_cols = {c["column_name"]: c for c in get_data_dictionary(by_name["Ingredients"]["dataset_id"], db_path=profiled_sample_db)}
    assert ing_cols["legacy_notes"]["is_empty_column"] == 1
    assert ing_cols["legacy_notes"]["detected_dtype"] == "Empty"
    assert ing_cols["allergen_flag"]["detected_dtype"] == "Text"
    assert ing_cols["allergen_flag"]["semantic_type"] == "Category / Attribute"
    assert ing_cols["shelf_life_days"]["detected_dtype"] == "Numeric"
    assert ing_cols["shelf_life_days"]["min_value"] == "-10"
    assert ing_cols["unit_of_measure"]["semantic_type"] == "Unit of Measure"

    # Check genuine Boolean flags remain Boolean Flag
    prod_cols = {c["column_name"]: c for c in get_data_dictionary(by_name["Products"]["dataset_id"], db_path=profiled_sample_db)}
    assert prod_cols["is_active"]["detected_dtype"] == "Boolean"
    assert prod_cols["is_active"]["semantic_type"] == "Boolean Flag"

    # Check Suppliers duplicate_freq and semantic types
    sup_cols = {c["column_name"]: c for c in get_data_dictionary(by_name["Suppliers"]["dataset_id"], db_path=profiled_sample_db)}
    assert sup_cols["supplier_id"]["duplicate_freq"] == 4
    assert sup_cols["contact_email"]["semantic_type"] == "Email Address"
    assert sup_cols["country"]["semantic_type"] == "Geographic Country"
    assert sup_cols["country"]["missing_count"] == 3

    # Check Product Categories constant column
    cat_cols = {c["column_name"]: c for c in get_data_dictionary(by_name["Product Categories"]["dataset_id"], db_path=profiled_sample_db)}
    assert cat_cols["brand_group"]["is_constant_column"] == 1


def test_data_dictionary_never_leaks_sensitive_values(profiled_sample_db: Path) -> None:
    conn = get_connection(profiled_sample_db)
    try:
        rows = conn.execute("SELECT column_name, example_format FROM dataset_columns").fetchall()
    finally:
        conn.close()

    forbidden_substrings = (
        "@vendor-demo.example",
        "@retail-demo.example",
        "Alpine Cocoa",
        "MetroRetail",
        "SUP-0001",
        "CUST-0001",
    )
    for row in rows:
        fmt = row["example_format"]
        for forbidden in forbidden_substrings:
            assert forbidden not in fmt, f"Sensitive value '{forbidden}' leaked in example_format for {row['column_name']}: {fmt}"


def test_update_business_keys_updates_dataset_and_columns(profiled_sample_db: Path) -> None:
    active = list_active_datasets(db_path=profiled_sample_db)
    sup = next(d for d in active if d["logical_name"] == "Suppliers")
    update_business_keys(
        dataset_id=sup["dataset_id"],
        key_columns=["supplier_id", "country"],
        updated_by=1,
        db_path=profiled_sample_db,
    )
    cols = {c["column_name"]: c for c in get_data_dictionary(sup["dataset_id"], db_path=profiled_sample_db)}
    assert cols["supplier_id"]["is_business_key"] == 1
    assert cols["supplier_id"]["key_order"] == 1
    assert cols["country"]["is_business_key"] == 1
    assert cols["country"]["key_order"] == 2


def test_all_11_stage1_sample_files_including_suppliers_v2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "all_11_samples.db"
    uploads_dir = tmp_path / "raw_uploads"
    init_database(db_path=db_file)

    v1_specs = [
        ("suppliers.csv", "Suppliers", None, 35),
        ("products.xlsx", "Products", "Products_Master", 45),
        ("ingredients.csv", "Ingredients", None, 50),
        ("manufacturing_plants.csv", "Manufacturing Plants", None, 12),
        ("product_categories.csv", "Product Categories", None, 10),
        ("supplier_ingredient_mapping.csv", "Supplier-Ingredient Mapping", None, 75),
        ("product_ingredient_mapping.xlsx", "Product-Ingredient Mapping", "BOM_Mappings", 110),
        ("customers.csv", "Customers", None, 60),
        ("sales_transactions.csv", "Sales Transactions", None, 250),
        ("production_batches.xlsx", "Production Batches", "Batches", 120),
    ]
    results_count = 0
    sup_logical_id = None
    for fname, logical_name, sheet, expected_rows in v1_specs:
        res = ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / fname,
            logical_name=logical_name,
            sheet_name=sheet,
            is_demo_data=True,
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
        assert res.profile.row_count == expected_rows
        assert res.version_number == 1
        results_count += 1
        if logical_name == "Suppliers":
            sup_logical_id = res.logical_dataset_id

    # 11th file: suppliers_v2.csv ingested as Version 2 of Suppliers
    res_v2 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    results_count += 1
    assert results_count == 11
    assert res_v2.version_number == 2
    assert res_v2.profile.row_count == 35

    versions = get_version_history(sup_logical_id, db_path=db_file)
    assert [v["version_number"] for v in versions] == [2, 1]

    v2_cols = {c["column_name"]: c for c in get_data_dictionary(res_v2.dataset_id, db_path=db_file)}
    assert v2_cols["supplier_id"]["duplicate_freq"] == 0
    assert v2_cols["country"]["missing_count"] == 0


def test_boolean_flag_vs_multiclass_text_flag() -> None:
    df = pd.DataFrame(
        {
            "is_active": ["Yes", "No", "Yes", "No"],
            "preferred_flag": [True, False, True, False],
            "numeric_flag": [1, 0, 1, 0],
            "allergen_flag": ["No Allergen", "Milk", "Soy", "Gluten"],
            "is_stage_flag": ["Draft", "Review", "Approved", "Hold"],
        }
    )
    prof = profile_dataframe(df, dataset_name="FlagTest")
    by_col = {c.column_name: c for c in prof.columns}

    assert by_col["is_active"].detected_dtype == "Boolean"
    assert by_col["is_active"].semantic_type == "Boolean Flag"

    assert by_col["preferred_flag"].detected_dtype == "Boolean"
    assert by_col["preferred_flag"].semantic_type == "Boolean Flag"

    assert by_col["numeric_flag"].detected_dtype == "Boolean"
    assert by_col["numeric_flag"].semantic_type == "Boolean Flag"

    assert by_col["allergen_flag"].detected_dtype == "Text"
    assert by_col["allergen_flag"].semantic_type == "Category / Attribute"

    assert by_col["is_stage_flag"].detected_dtype == "Text"
    assert by_col["is_stage_flag"].semantic_type == "Category / Attribute"
