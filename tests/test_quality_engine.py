"""Stage 4 unit tests for database-independent Data Quality Engine and scoring formulas."""

from __future__ import annotations

import pandas as pd
import pytest

from core.config import SAMPLE_DATASETS_DIR
from engines.profiler import profile_dataframe
from engines.quality import (
    ConfirmedRelationshipCheck,
    QualityEvaluationInput,
    evaluate_dataset_quality,
)


def _evaluate(
    df: pd.DataFrame,
    name: str = "TestDataset",
    bkeys: list[str] | None = None,
    required_cols: set[str] | None = None,
    confirmed_rels: list[ConfirmedRelationshipCheck] | None = None,
    weights: dict[str, float] | None = None,
    overrides: dict | None = None,
):
    prof = profile_dataframe(df, dataset_name=name)
    cols_meta = []
    for c in prof.columns:
        d = c.__dict__.copy()
        if required_cols is not None:
            d["is_required"] = c.column_name in required_cols
        cols_meta.append(d)
    keys = bkeys if bkeys is not None else prof.business_key_columns
    return evaluate_dataset_quality(
        QualityEvaluationInput(
            dataset_id=1,
            dataset_name=name,
            df=df,
            columns_meta=cols_meta,
            business_key_columns=keys,
            confirmed_relationships=confirmed_rels or [],
            weights=weights,
            rule_overrides=overrides or {},
        )
    )


def test_completeness_null_empty_whitespace_and_no_double_counting() -> None:
    df = pd.DataFrame(
        {
            "supplier_id": ["SUP-0001", "SUP-0002", "SUP-0003", "SUP-0004"],
            "contact_email": [None, "", "   ", "ops@vendor-demo.example"],
        }
    )
    res = _evaluate(df, bkeys=["supplier_id"], required_cols={"supplier_id", "contact_email"})
    # 8 required cells: 4 present in supplier_id + 1 present in contact_email = 5/8 = 62.5%
    assert res.completeness_score == pytest.approx(62.5)
    # Missing email cells MUST NOT be penalized again in Validity
    assert res.validity_score == pytest.approx(100.0)
    assert res.consistency_score == pytest.approx(100.0)
    assert res.referential_score is None
    assert res.dimensions["Referential Integrity"].assessment_status == "Not Assessed"


def test_completely_clean_dataset_scores_100() -> None:
    df = pd.DataFrame(
        {
            "supplier_id": ["SUP-0001", "SUP-0002", "SUP-0003"],
            "supplier_name": ["Alpine Cocoa Co", "Nordic Oat Co", "Rhein Dairy Co"],
            "country": ["Switzerland", "Germany", "Netherlands"],
            "contact_email": ["a@vendor-demo.example", "b@vendor-demo.example", "c@vendor-demo.example"],
        }
    )
    res = _evaluate(df, bkeys=["supplier_id"], required_cols=set(df.columns))
    assert res.completeness_score == 100.0
    assert res.uniqueness_score == 100.0
    assert res.validity_score == 100.0
    assert res.consistency_score == 100.0
    assert res.referential_score is None
    assert res.overall_quality_score == 100.0
    assert res.readiness_tier == "Ready"
    assert res.issues == []


def test_uniqueness_duplicate_rows_ids_and_composite_keys() -> None:
    # Exact row duplicate + duplicate ID
    df_dup = pd.DataFrame(
        {
            "plant_id": ["PLT-001", "PLT-002", "PLT-001"],
            "plant_name": ["Zurich Plant", "Munich Plant", "Zurich Plant"],
        }
    )
    res_dup = _evaluate(df_dup, bkeys=["plant_id"], required_cols={"plant_id", "plant_name"})
    rule_ids = {i.rule_id for i in res_dup.issues}
    assert {"UNIQ_EXACT_ROW", "UNIQ_DUP_ID"}.issubset(rule_ids)
    # Union of failing rows {0, 2} = 2 failing out of 3 -> 33.33% (NOT 4/3 double-counted!)
    assert res_dup.dimensions["Uniqueness"].failing_count == 2
    assert res_dup.uniqueness_score == pytest.approx(33.33, abs=0.01)

    # Composite business key
    df_comp = pd.DataFrame(
        {
            "mapping_id": ["MAP-01", "MAP-02", "MAP-03", "MAP-04"],
            "supplier_id": ["SUP-001", "SUP-001", "SUP-002", "SUP-001"],
            "ingredient_id": ["ING-001", "ING-002", "ING-001", "ING-001"],
        }
    )
    res_comp = _evaluate(df_comp, bkeys=["supplier_id", "ingredient_id"])
    assert any(i.rule_id == "UNIQ_COMPOSITE_DUP" and i.affected_row_indices == [0, 3] for i in res_comp.issues)
    assert res_comp.uniqueness_score == pytest.approx(50.0)


def test_validity_and_union_prevents_double_counting() -> None:
    # Row 0 fails BOTH email AND numeric range; Row 1 fails date; Rows 2,3 valid -> 2/4 passing = 50%
    df = pd.DataFrame(
        {
            "product_id": ["PRD-0001", "PRD-0002", "PRD-0003", "PRD-0004"],
            "contact_email": ["bad-email", "ok@demo.example", "ok2@demo.example", "ok3@demo.example"],
            "launch_date": ["2025-01-01", "2025-15-99", "2025-02-01", "2025-03-01"],
            "unit_weight_g": [-10.0, 50.0, 75.0, 100.0],
            "qa_status": ["Passed", "Passed", "Passed", "InvalidState"],
        }
    )
    res = _evaluate(
        df,
        bkeys=["product_id"],
        overrides={"allowed_values": {"qa_status": ["Passed", "Hold", "Released"]}},
    )
    # Rows 0, 1, 3 fail Validity (Row 0 failed 2 rules -> counted once!) => 1/4 = 25%
    assert res.dimensions["Validity"].failing_count == 3
    assert res.validity_score == pytest.approx(25.0)
    assert any(i.rule_id == "VAL_ALLOWED_VALUES" and i.affected_row_indices == [3] for i in res.issues)


def test_consistency_units_countries_dates_and_cross_column() -> None:
    df = pd.DataFrame(
        {
            "batch_id": ["B-01", "B-02", "B-03", "B-04"],
            "country": ["United States", "USA", "Germany", "DE"],
            "unit_of_measure": ["kg", "KG", "kg", "Kilograms"],
            "production_date": ["2026-01-01", "2026-01-02", "03/01/2026", "2026-01-04"],
            "min_qty": [10, 50, 20, 15],
            "max_qty": [100, 30, 80, 90],  # Row 1 violates min_qty <= max_qty
        }
    )
    res = _evaluate(
        df,
        bkeys=["batch_id"],
        overrides={"cross_column_rules": [{"type": "lt_or_eq", "left": "min_qty", "right": "max_qty"}]},
    )
    rule_ids = {i.rule_id for i in res.issues}
    assert {"CONS_COUNTRY_VARIANT", "CONS_UNIT_VARIANT", "CONS_DATE_FORMAT", "CONS_CROSS_COLUMN"}.issubset(rule_ids)
    # Failing rows across Consistency rules: {1, 2, 3} -> 3 failing out of 4 = 25% passing
    assert res.dimensions["Consistency"].failing_count == 3
    assert res.consistency_score == pytest.approx(25.0)


def test_referential_integrity_confirmed_vs_zero_non_null_vs_unmapped() -> None:
    df = pd.DataFrame(
        {
            "mapping_id": ["M-1", "M-2", "M-3", "M-4"],
            "supplier_id": ["SUP-001", "SUP-999", None, "SUP-002"],
        }
    )
    # Case 1: Confirmed relationship with 1 orphan out of 3 non-null FKs -> 2/3 = 66.67%
    rel = ConfirmedRelationshipCheck(
        relationship_id=1,
        parent_dataset_id=10,
        parent_dataset_name="Suppliers",
        parent_column="supplier_id",
        child_column="supplier_id",
        parent_valid_keys={"SUP-001", "SUP-002"},
    )
    res_conf = _evaluate(df, bkeys=["mapping_id"], required_cols={"mapping_id"}, confirmed_rels=[rel])
    assert res_conf.referential_score == pytest.approx(66.67, abs=0.01)
    assert res_conf.dimensions["Referential Integrity"].effective_weight == pytest.approx(0.20)

    # Case 2: Relationship exists, but ALL FK values are NULL -> Not Assessed (no ZeroDivisionError!)
    df_all_null_fk = pd.DataFrame({"mapping_id": ["M-1", "M-2"], "supplier_id": [None, ""]})
    res_null_fk = _evaluate(df_all_null_fk, bkeys=["mapping_id"], required_cols={"mapping_id"}, confirmed_rels=[rel])
    assert res_null_fk.referential_score is None
    assert res_null_fk.dimensions["Referential Integrity"].assessment_status == "Not Assessed"
    assert res_null_fk.dimensions["Referential Integrity"].effective_weight is None
    # Remaining 4 weights (0.25+0.20+0.20+0.15 = 0.80) renormalize cleanly to 1.0 -> overall 100.0%
    assert res_null_fk.overall_quality_score == pytest.approx(100.0)

    # Case 3: No confirmed relationships -> Not Assessed + dynamic weight renormalization
    res_unmapped = _evaluate(
        df,
        bkeys=["mapping_id"],
        required_cols={"mapping_id"},
        confirmed_rels=[],
        weights={"completeness": 0.4, "uniqueness": 0.2, "validity": 0.2, "consistency": 0.1, "referential_integrity": 0.1},
    )
    assert res_unmapped.referential_score is None
    eff_weights = [d.effective_weight for d in res_unmapped.dimensions.values() if d.effective_weight is not None]
    assert sum(eff_weights) == pytest.approx(1.0, abs=1e-3)


def test_empty_zero_row_dataset_returns_null_scores_and_cannot_assess() -> None:
    empty_df = pd.DataFrame(columns=["supplier_id", "supplier_name", "country"])
    res = _evaluate(empty_df, bkeys=["supplier_id"])
    assert res.total_rows == 0
    assert res.completeness_score is None
    assert res.uniqueness_score is None
    assert res.validity_score is None
    assert res.consistency_score is None
    assert res.referential_score is None
    assert res.overall_quality_score is None
    assert res.readiness_tier == "Cannot Assess - No Records"
    assert all(d.assessment_status == "Cannot Assess - No Records" for d in res.dimensions.values())


def test_suppliers_v2_improves_over_suppliers_v1() -> None:
    v1_df = pd.read_csv(SAMPLE_DATASETS_DIR / "suppliers.csv")
    v2_df = pd.read_csv(SAMPLE_DATASETS_DIR / "suppliers_v2.csv")

    res_v1 = _evaluate(v1_df, name="Suppliers", bkeys=["supplier_id"], required_cols=set(v1_df.columns))
    res_v2 = _evaluate(v2_df, name="Suppliers", bkeys=["supplier_id"], required_cols=set(v2_df.columns))

    assert res_v1.total_issues_count >= 5
    assert res_v1.critical_issues_count >= 1
    assert res_v2.total_issues_count == 0
    assert res_v2.overall_quality_score == 100.0
    assert res_v2.overall_quality_score > (res_v1.overall_quality_score or 0.0)
    assert res_v2.readiness_tier == "Ready"


def test_fuzzy_duplicate_precision_configurable_cutoff_and_evidence() -> None:
    # Genuinely different similar names MUST NOT be flagged as duplicates
    df_distinct = pd.DataFrame(
        {
            "supplier_id": ["SUP-01", "SUP-02", "SUP-03", "SUP-04"],
            "supplier_name": [
                "Green Valley Oats Ltd",
                "Green Valley Nuts Ltd",
                "East Coast Foods Co",
                "West Coast Foods Co",
            ],
        }
    )
    res_distinct = _evaluate(df_distinct, bkeys=["supplier_id"])
    assert not any(i.rule_id == "UNIQ_FUZZY_ENTITY" for i in res_distinct.issues)

    # Genuine duplicates (legal suffix + minor typo) MUST be flagged with candidate_pairs evidence
    df_dups = pd.DataFrame(
        {
            "supplier_id": ["SUP-01", "SUP-02", "SUP-03", "SUP-04"],
            "supplier_name": [
                "Alpine Cocoa Mills Ltd",
                "Alpine Cocoa Mills Limited",
                "Nordic Oat Milling Co",
                "Nordic Oat Miling Co",
            ],
        }
    )
    res_dups = _evaluate(df_dups, bkeys=["supplier_id"])
    fuzzy_issues = [i for i in res_dups.issues if i.rule_id == "UNIQ_FUZZY_ENTITY"]
    assert len(fuzzy_issues) == 1
    assert fuzzy_issues[0].affected_row_indices == [0, 1, 2, 3]
    assert len(fuzzy_issues[0].evidence["candidate_pairs"]) == 2
    assert all("similarity" in p and "reason" in p for p in fuzzy_issues[0].evidence["candidate_pairs"])


def test_numeric_range_configurability_and_no_unwanted_assumptions() -> None:
    # Unknown numeric column 'sensor_offset' with negative values must NOT trigger false range errors
    # credit_limit_usd = 0.0 must be valid (>= 0)
    df = pd.DataFrame(
        {
            "customer_id": ["CUST-01", "CUST-02", "CUST-03"],
            "sensor_offset": [-12.5, 0.0, 4.5],
            "credit_limit_usd": [0.0, 5000.0, 12000.0],
        }
    )
    res_default = _evaluate(df, bkeys=["customer_id"])
    assert not any(i.rule_id == "VAL_NUM_RANGE" for i in res_default.issues)

    # Disabling default domain ranges allows negative values in 'quantity' unless explicitly configured
    df_qty = pd.DataFrame({"txn_id": ["T-1", "T-2"], "quantity": [-5, 10]})
    res_no_defaults = _evaluate(df_qty, bkeys=["txn_id"], overrides={"use_default_domain_ranges": False})
    assert not any(i.rule_id == "VAL_NUM_RANGE" for i in res_no_defaults.issues)

    # Explicit configured range overrides defaults cleanly
    res_custom = _evaluate(
        df,
        bkeys=["customer_id"],
        overrides={"numeric_ranges": {"sensor_offset": {"min": -10.0, "max": 10.0, "rationale": "Sensor calibration window [-10, 10]"}}},
    )
    num_issues = [i for i in res_custom.issues if i.rule_id == "VAL_NUM_RANGE"]
    assert len(num_issues) == 1
    assert num_issues[0].column_name == "sensor_offset"
    assert num_issues[0].evidence["rule_source"] == "configured_column_rule"


def test_readiness_tier_boundaries_and_severity_gating() -> None:
    # 1. Score >= 85% with a High severity issue MUST gate down to Needs Remediation with explicit rationale
    df_high_gate = pd.DataFrame(
        {
            "supplier_id": [f"SUP-{i:04d}" for i in range(1, 21)],
            "contact_email": ["bad-email"] + [f"ops{i}@vendor-demo.example" for i in range(2, 21)],
        }
    )
    res_high = _evaluate(df_high_gate, bkeys=["supplier_id"])
    assert res_high.overall_quality_score is not None and res_high.overall_quality_score >= 85.0
    assert res_high.critical_issues_count == 0
    assert res_high.evidence["high_issues_count"] == 1
    assert res_high.readiness_tier == "Needs Remediation"
    assert res_high.evidence["high_gate_applied"] is True
    assert "High severity" in res_high.evidence["tier_rationale"]

    # 2. >= 3 Critical issues escalate to Not Ready even if overall score >= 60%
    df_3crit = pd.DataFrame(
        {
            "batch_id": ["B-01", "B-01", "B-03", "B-04", "B-05", "B-06", "B-07", "B-08", "B-09", "B-10"],
            "supplier_id": ["SUP-01", "SUP-02", "SUP-99", "SUP-01", "SUP-02", "SUP-01", "SUP-02", "SUP-01", "SUP-02", "SUP-01"],
            "production_date": ["2026-02-01"] * 10,
            "expiry_date": ["2025-01-01"] + ["2026-10-01"] * 9,
        }
    )
    rel = ConfirmedRelationshipCheck(
        relationship_id=1,
        parent_dataset_id=10,
        parent_dataset_name="Suppliers",
        parent_column="supplier_id",
        child_column="supplier_id",
        parent_valid_keys={"SUP-01", "SUP-02"},
    )
    res_3crit = _evaluate(df_3crit, bkeys=["batch_id"], confirmed_rels=[rel])
    assert res_3crit.critical_issues_count == 3  # UNIQ_DUP_ID + VAL_DATE_ORDER + REF_ORPHAN_FK
    assert res_3crit.overall_quality_score is not None and res_3crit.overall_quality_score >= 60.0
    assert res_3crit.readiness_tier == "Not Ready"
    assert "Not Ready" in res_3crit.evidence["tier_rationale"]

    # 3. Score below 60% -> Not Ready
    df_low = pd.DataFrame(
        {
            "id": ["A-01", "A-02"],
            "email": ["bad1", "bad2"],
            "date": ["nope", "nope2"],
            "country": ["USA", "UK"],
        }
    )
    res_low = _evaluate(df_low, bkeys=["id"])
    assert res_low.overall_quality_score is not None and res_low.overall_quality_score < 60.0
    assert res_low.readiness_tier == "Not Ready"

    # 4. Score >= 85% with only Medium/Low issues -> Ready
    df_med_only = pd.DataFrame(
        {
            "cat_id": [f"CAT-{i:03d}" for i in range(1, 11)],
            "segment": ["Confectionery"] * 9 + ["confectionery"],
        }
    )
    res_ready = _evaluate(df_med_only, bkeys=["cat_id"])
    assert res_ready.overall_quality_score is not None and res_ready.overall_quality_score >= 85.0
    assert res_ready.readiness_tier == "Ready"
