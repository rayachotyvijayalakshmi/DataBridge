"""Stage 1 automated tests for synthetic SnackSphere Foods datasets and expected_issues.json."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from core.config import DATA_DIR, SAMPLE_DATASETS_DIR
from scripts.generate_sample_data import generate_all_sample_data
from scripts.verify_sample_suite import verify_sample_suite


def test_sample_datasets_exist_and_match_expected_issues() -> None:
    manifest_path = DATA_DIR / "expected_issues.json"
    assert manifest_path.exists()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["datasets"]) == 11  # 10 v1 datasets + suppliers_v2.csv

    result = verify_sample_suite(SAMPLE_DATASETS_DIR, manifest_path)
    assert result["mismatches"] == [], f"Unexpected mismatches: {result['mismatches']}"
    assert result["passed"] is True


def test_generation_is_deterministic_and_free_of_real_pii(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    manifest_a = tmp_path / "exp_a.json"
    manifest_b = tmp_path / "exp_b.json"

    generate_all_sample_data(output_dir=dir_a, manifest_path=manifest_a)
    generate_all_sample_data(output_dir=dir_b, manifest_path=manifest_b)

    assert manifest_a.read_text(encoding="utf-8") == manifest_b.read_text(encoding="utf-8")

    # CSV outputs must be byte-for-byte identical across fixed-seed runs
    for csv_file in dir_a.glob("*.csv"):
        assert csv_file.read_bytes() == (dir_b / csv_file.name).read_bytes()

    # Check synthetic email domains only (no real consumer domains)
    suppliers_df = pd.read_csv(dir_a / "suppliers.csv")
    customers_df = pd.read_csv(dir_a / "customers.csv")
    valid_domains = ("@vendor-demo.example", "@retail-demo.example")
    for email in suppliers_df["contact_email"].dropna():
        if "@" in str(email) and "." in str(email).split("@")[-1]:
            assert str(email).endswith(valid_domains)
    for email in customers_df["billing_email"].dropna():
        if "@" in str(email) and "." in str(email).split("@")[-1] and " " not in str(email):
            assert str(email).endswith(valid_domains)


def test_suppliers_v2_remediates_all_v1_issues() -> None:
    v1 = pd.read_csv(SAMPLE_DATASETS_DIR / "suppliers.csv")
    v2 = pd.read_csv(SAMPLE_DATASETS_DIR / "suppliers_v2.csv")

    assert list(v1.columns) == list(v2.columns)
    assert len(v2) == 35
    assert v2["supplier_id"].nunique() == 35
    assert v2["country"].isna().sum() == 0
    assert not v2["country"].isin(["USA", "U.S.A.", "UK", "DE"]).any()
