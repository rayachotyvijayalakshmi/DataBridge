"""Stage 9 tests: Enterprise Migration Planning & Execution Workbench."""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from core.exceptions import AuthorizationError, ValidationError
from db.connection import get_connection
from engines.migration_mapping import evaluate_mapping, suggest_column_mappings, validate_target_schema_fields
from engines.transformations import apply_transformations, validate_transformation_rules
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.dataset_service import ingest_uploaded_bytes
from services.migration_export_service import generate_migration_export_package
from services.migration_workbench_service import (
    approve_batch_for_export,
    approve_mapping,
    create_migration_batch,
    create_target_schema,
    ensure_preset_target_schemas,
    fail_migration_batch,
    get_batch_details,
    get_exception_history,
    get_simulation_details,
    list_exceptions,
    list_mappings,
    list_simulations,
    preview_transformations,
    reject_mapping,
    run_dry_run_simulation,
    save_mapping,
    save_transformation_config,
    submit_batch_for_review,
    submit_mapping_for_review,
    update_exception_review,
)


@pytest.fixture
def stage9_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    passwords: dict[str, str] = {}
    for uname, _, _, _, env_var in INITIAL_ACCOUNTS:
        pw = f"Tmp9!{secrets.token_urlsafe(10)}aB"
        monkeypatch.setenv(env_var, pw)
        passwords[uname] = pw

    db_path = tmp_path / "stage9_test.db"
    uploads_dir = tmp_path / "uploads"
    demo_db = tmp_path / "demo.db"
    demo_up = tmp_path / "demo_up"

    init_database(db_path=db_path)
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(db_path))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("DATABRIDGE_DEMO_DB_PATH", str(demo_db))
    monkeypatch.setenv("DATABRIDGE_DEMO_UPLOADS_DIR", str(demo_up))

    conn = get_connection(db_path)
    try:
        users = {
            r["username"]: int(r["user_id"])
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
    finally:
        conn.close()

    return {
        "db_path": db_path,
        "uploads_dir": uploads_dir,
        "demo_db": demo_db,
        "demo_up": demo_up,
        "passwords": passwords,
        "users": users,
        "tmp_path": tmp_path,
    }


def test_mapping_evaluation_mandatory_types_and_composite_keys() -> None:
    target_fields = validate_target_schema_fields(
        [
            {"field_name": "supplier_id", "data_type": "identifier", "mandatory": True, "is_business_key": True},
            {"field_name": "ingredient_id", "data_type": "identifier", "mandatory": True, "is_business_key": True},
            {"field_name": "lead_time_days", "data_type": "integer", "mandatory": True},
            {"field_name": "notes", "data_type": "string", "mandatory": False},
        ]
    )
    src_cols = [
        {"column_name": "supplier_id", "semantic_type": "Identifier", "detected_dtype": "string"},
        {"column_name": "ingredient_id", "semantic_type": "Identifier", "detected_dtype": "string"},
        {"column_name": "lead_time_days", "semantic_type": "General Text", "detected_dtype": "string"},
        {"column_name": "legacy_extra", "semantic_type": "General Text", "detected_dtype": "string"},
    ]

    # Draft suggestion covers matching columns
    draft = suggest_column_mappings(src_cols, target_fields)
    assert len(draft) == 3

    # Evaluate missing mandatory target + incompatible type without transformation
    partial = [m for m in draft if m["target_column"] != "ingredient_id"]
    ev_partial = evaluate_mapping(
        src_cols,
        target_fields,
        partial,
        composite_key_columns=["supplier_id", "ingredient_id"],
    )
    assert "ingredient_id" in ev_partial["unmapped_mandatory_targets"]
    assert "legacy_extra" in ev_partial["unmapped_source_columns"]
    assert ev_partial["mapping_completeness_pct"] == pytest.approx(66.67, abs=0.1)
    assert ev_partial["key_issues"]
    assert ev_partial["is_ready_for_simulation"] is False

    # Adding mapping + transformation satisfies compatibility and 100% mandatory completeness
    ev_full = evaluate_mapping(
        src_cols,
        target_fields,
        draft,
        composite_key_columns=["supplier_id", "ingredient_id"],
        transformation_targets={"lead_time_days"},
    )
    assert ev_full["unmapped_mandatory_targets"] == []
    assert ev_full["type_mismatches"] == []
    assert ev_full["mapping_completeness_pct"] == 100.0
    assert ev_full["is_ready_for_simulation"] is True


def test_transformations_engine_all_rules_preview_and_param_validation() -> None:
    src_df = pd.DataFrame(
        [
            {
                "first": " Alice ",
                "last": "Ng",
                "code": "LEG_A",
                "country": "u.s.a.",
                "dt": "15/03/2025",
                "amt": "$1,250.50",
                "composite": "CAT-FOOD",
                "status": None,
                "req_note": "ok",
            },
            {
                "first": "Bob",
                "last": "Lee",
                "code": "UNKNOWN_X",
                "country": "Canada",
                "dt": "not-a-date",
                "amt": "abc",
                "composite": "SINGLE",
                "status": "",
                "req_note": "",
            },
        ]
    )
    original_snapshot = src_df.copy(deep=True)

    rules = [
        {"rule_id": "R1", "transformation_type": "trim", "source_column": "first", "target_column": "first", "params": {}},
        {"rule_id": "R2", "transformation_type": "concatenate", "source_columns": ["first", "last"], "target_column": "full_name", "params": {"separator": " "}},
        {"rule_id": "R3", "transformation_type": "uppercase", "source_column": "full_name", "target_column": "full_name", "params": {}},
        {"rule_id": "R4", "transformation_type": "lowercase", "source_column": "country", "target_column": "country_lc", "params": {}},
        {"rule_id": "R5", "transformation_type": "standardize_categorical", "source_column": "country_lc", "target_column": "country_std", "params": {"canonical_map": {"u.s.a.": "United States", "canada": "Canada"}, "strict": True}},
        {"rule_id": "R6", "transformation_type": "lookup_replace", "source_column": "code", "target_column": "code", "params": {"lookup_table": {"LEG_A": "NEW_A"}, "unmatched_action": "reject"}},
        {"rule_id": "R7", "transformation_type": "date_convert", "source_column": "dt", "target_column": "dt", "params": {"input_formats": ["%d/%m/%Y"], "output_format": "%Y-%m-%d"}},
        {"rule_id": "R8", "transformation_type": "string_to_number", "source_column": "amt", "target_column": "amt", "params": {"target_subtype": "float"}},
        {"rule_id": "R9", "transformation_type": "split_column", "source_column": "composite", "target_column": "cat_part", "params": {"delimiter": "-", "part_index": 1, "strict": False}},
        {"rule_id": "R10", "transformation_type": "default_value", "source_column": "status", "target_column": "status", "params": {"authorized": True, "default_value": "Active"}},
        {"rule_id": "R11", "transformation_type": "null_handling", "source_column": "req_note", "target_column": "req_note", "params": {"strategy": "reject_if_null"}},
    ]

    res = apply_transformations(src_df, rules, preview_limit=2)
    out = res["transformed_df"]

    # Source DataFrame never mutated
    pd.testing.assert_frame_equal(src_df, original_snapshot)

    assert out.iloc[0]["full_name"] == "ALICE NG"
    assert out.iloc[0]["country_std"] == "United States"
    assert out.iloc[0]["code"] == "NEW_A"
    assert out.iloc[0]["dt"] == "2025-03-15"
    assert out.iloc[0]["amt"] == pytest.approx(1250.50)
    assert out.iloc[0]["cat_part"] == "FOOD"
    assert out.iloc[0]["status"] == "Active"

    # Row 1 invalid values retained + explicitly logged as errors/warnings (never dropped!)
    assert len(out) == 2
    assert out.iloc[1]["status"] == "Active"
    assert len(res["transformation_errors"]) == 4  # lookup reject, date_convert, string_to_number, null_handling
    assert len(res["transformation_warnings"]) == 1  # non-strict split missing part index 1
    assert len(res["preview_rows"]) == 2

    # Invalid parameters rejected explicitly
    with pytest.raises(ValueError, match="authorized=True"):
        validate_transformation_rules(
            [{"transformation_type": "default_value", "target_column": "status", "params": {"default_value": "Active"}}]
        )
    with pytest.raises(ValueError, match="delimiter"):
        validate_transformation_rules(
            [{"transformation_type": "split_column", "target_column": "composite", "params": {"delimiter": "", "part_index": 0}}]
        )
    with pytest.raises(ValueError, match="unsupported"):
        validate_transformation_rules(
            [{"transformation_type": "eval_script", "target_column": "x", "params": {}}]
        )


def test_end_to_end_workbench_dry_run_reconciliation_exceptions_batches_exports_and_rbac(stage9_env: dict[str, Any]) -> None:
    db_path = stage9_env["db_path"]
    uploads_dir = stage9_env["uploads_dir"]
    users = stage9_env["users"]

    # Source dataset with clean rows, one warning trigger, missing mandatory field, bad email, invalid number, and duplicate key
    csv_bytes = (
        "supplier_id,supplier_name,country,contact_email,payment_terms_days,status\n"
        "SUP-001, Alpine Cocoa AG ,Switzerland,ops@alpine.ch,30,Active\n"
        "SUP-002,Nordic Oats,Denmark,hello@nordic.dk,45,Active\n"
        "SUP-002,Nordic Oats Duplicate,Denmark,dup@nordic.dk,45,Active\n"
        "SUP-003,Bad Email Co,Germany,not-an-email,60,Active\n"
        "SUP-004,,France,no@name.fr,thirty,LEGACY_HOLD\n"
    ).encode("utf-8")
    source_sha = hashlib.sha256(csv_bytes).hexdigest()

    ds = ingest_uploaded_bytes(
        "suppliers_mig_test.csv",
        csv_bytes,
        logical_name="Suppliers Migration Test",
        uploaded_by=users["analyst"],
        db_path=db_path,
        uploads_dir=uploads_dir,
    )

    ensure_preset_target_schemas(actor_user_id=users["analyst"], db_path=db_path)
    schema = create_target_schema(
        user_id=users["analyst"],
        schema_name="Custom_Supplier_Load_v1",
        target_system="SAP S/4HANA",
        target_entity="VendorMaster",
        fields=[
            {"field_name": "supplier_id", "data_type": "identifier", "mandatory": True, "is_business_key": True},
            {"field_name": "supplier_name", "data_type": "string", "mandatory": True},
            {"field_name": "country", "data_type": "string", "mandatory": True},
            {"field_name": "contact_email", "data_type": "email", "mandatory": False},
            {"field_name": "payment_terms_days", "data_type": "integer", "mandatory": False},
            {"field_name": "status", "data_type": "string", "mandatory": True, "allowed_values": ["Active", "Inactive"]},
        ],
        db_path=db_path,
    )

    mappings = [
        {"source_column": "supplier_id", "target_column": "supplier_id"},
        {"source_column": "supplier_name", "target_column": "supplier_name"},
        {"source_column": "country", "target_column": "country"},
        {"source_column": "contact_email", "target_column": "contact_email"},
        {"source_column": "payment_terms_days", "target_column": "payment_terms_days", "transformation_requirement": "Required"},
        {"source_column": "status", "target_column": "status"},
    ]

    # MDM Analyst saves draft mapping (never auto-approved)
    m_v1 = save_mapping(
        user_id=users["analyst"],
        source_dataset_id=ds.dataset_id,
        target_schema_id=int(schema["target_schema_id"]),
        mapping_name="Supplier ERP Map",
        mappings=mappings,
        composite_key_columns=["supplier_id"],
        db_path=db_path,
    )
    assert m_v1["approval_status"] == "Draft"
    assert m_v1["mapping_completeness_pct"] == 100.0

    # RBAC: Analyst & Viewer CANNOT approve mapping
    with pytest.raises(AuthorizationError):
        approve_mapping(user_id=users["analyst"], mapping_id=int(m_v1["mapping_id"]), db_path=db_path)
    with pytest.raises(AuthorizationError):
        approve_mapping(user_id=users["viewer"], mapping_id=int(m_v1["mapping_id"]), db_path=db_path)

    # RBAC: Viewer CANNOT save mapping or reject mapping
    with pytest.raises(AuthorizationError):
        save_mapping(
            user_id=users["viewer"],
            source_dataset_id=ds.dataset_id,
            target_schema_id=int(schema["target_schema_id"]),
            mapping_name="Viewer Tamper",
            mappings=mappings,
            db_path=db_path,
        )

    m_v1 = submit_mapping_for_review(user_id=users["analyst"], mapping_id=int(m_v1["mapping_id"]), db_path=db_path)
    assert m_v1["approval_status"] == "Pending Review"

    # Rejection requires mandatory reason
    with pytest.raises(ValidationError):
        reject_mapping(user_id=users["steward"], mapping_id=int(m_v1["mapping_id"]), rejection_reason="  ", db_path=db_path)

    m_v1 = approve_mapping(user_id=users["steward"], mapping_id=int(m_v1["mapping_id"]), db_path=db_path)
    assert m_v1["approval_status"] == "Approved"

    # Editing an Approved mapping creates version 2 as Draft without mutating v1
    m_v2 = save_mapping(
        user_id=users["analyst"],
        source_dataset_id=ds.dataset_id,
        target_schema_id=int(schema["target_schema_id"]),
        mapping_name="Supplier ERP Map Updated",
        mappings=mappings,
        composite_key_columns=["supplier_id"],
        mapping_id=int(m_v1["mapping_id"]),
        db_path=db_path,
    )
    assert m_v2["version_number"] == 2
    assert m_v2["approval_status"] == "Draft"
    all_maps = list_mappings(source_dataset_id=ds.dataset_id, db_path=db_path)
    v1_after = [m for m in all_maps if m["version_number"] == 1][0]
    assert v1_after["approval_status"] == "Approved"

    # Configure transformations on v1 (trim + categorical warning on unknown country + integer parse)
    rules = [
        {"rule_id": "T_TRIM", "transformation_type": "trim", "source_column": "supplier_name", "target_column": "supplier_name", "params": {}},
        {
            "rule_id": "T_CTRY",
            "transformation_type": "standardize_categorical",
            "source_column": "country",
            "target_column": "country",
            "params": {"canonical_map": {"switzerland": "Switzerland", "denmark": "Denmark"}, "strict": True},
        },
        {
            "rule_id": "T_INT",
            "transformation_type": "to_numeric",
            "source_column": "payment_terms_days",
            "target_column": "payment_terms_days",
            "params": {"target_subtype": "int"},
        },
    ]
    prev = preview_transformations(
        dataset_id=ds.dataset_id,
        rules=rules,
        mapping_id=int(m_v1["mapping_id"]),
        db_path=db_path,
    )
    assert prev["preview_rows"][0]["supplier_name (after)"] == "Alpine Cocoa AG"

    tc = save_transformation_config(
        user_id=users["analyst"],
        mapping_id=int(m_v1["mapping_id"]),
        config_name="Vendor Cleansing v1",
        rules=rules,
        db_path=db_path,
    )

    # Dry-run simulation on v1
    sim = run_dry_run_simulation(
        user_id=users["analyst"],
        mapping_id=int(m_v1["mapping_id"]),
        transform_config_id=int(tc["transform_config_id"]),
        db_path=db_path,
    )
    assert sim["total_source_rows"] == 5
    # Row 0 (Alpine) + Row 1 (Nordic) = 2 Valid; Row 2 dup SUP-002 = Rejected; Row 3 bad email = Rejected; Row 4 missing name+bad int+bad lookup = Rejected
    assert sim["valid_count"] == 2
    assert sim["warning_count"] == 0
    assert sim["rejected_count"] == 3
    assert sim["duplicate_target_key_count"] == 1
    assert sim["transformation_error_count"] == 1
    assert sim["validation_success_pct"] == 40.0
    assert sim["reconciliation_status"] == "Matched with Differences"
    assert sim["reconciliation"]["simulation_only"] is True
    assert sim["reconciliation"]["target_extract_available"] is False
    assert sim["reconciliation"]["numeric_control_totals"]["payment_terms_days"]["source_total"] == pytest.approx(180.0)
    assert sim["reconciliation"]["numeric_control_totals"]["payment_terms_days"]["simulated_output_total"] == pytest.approx(75.0)

    # Re-run with v2 Draft & empty rules to ensure prior sim is never overwritten
    sim2 = run_dry_run_simulation(
        user_id=users["analyst"],
        mapping_id=int(m_v2["mapping_id"]),
        db_path=db_path,
    )
    assert sim2["simulation_id"] != sim["simulation_id"]
    assert len(list_simulations(source_dataset_id=ds.dataset_id, db_path=db_path)) == 2

    # Exception management: Viewer blocked; Analyst resolves one exception -> simulation metrics unchanged!
    exceptions = list_exceptions(simulation_id=int(sim["simulation_id"]), db_path=db_path)
    assert len(exceptions) >= 3
    first_ex_id = int(exceptions[0]["exception_id"])

    with pytest.raises(AuthorizationError):
        update_exception_review(
            user_id=users["viewer"],
            exception_id=first_ex_id,
            review_status="Resolved",
            reviewer_notes="Viewer attempt",
            db_path=db_path,
        )
    with pytest.raises(ValidationError):
        update_exception_review(
            user_id=users["analyst"],
            exception_id=first_ex_id,
            review_status="Resolved",
            reviewer_notes="",
            db_path=db_path,
        )

    updated_ex = update_exception_review(
        user_id=users["analyst"],
        exception_id=first_ex_id,
        review_status="Resolved",
        reviewer_notes="Confirmed source fix scheduled for v2 upload.",
        db_path=db_path,
    )
    assert updated_ex["review_status"] == "Resolved"
    assert len(get_exception_history(first_ex_id, db_path=db_path)) == 1

    # CRITICAL: simulation metrics must remain immutable
    sim_after_ex = get_simulation_details(int(sim["simulation_id"]), db_path=db_path)
    assert sim_after_ex["valid_count"] == 2
    assert sim_after_ex["rejected_count"] == 3
    assert sim_after_ex["validation_success_pct"] == 40.0

    # Batch governance: Draft batch tied to unapproved v2 mapping CANNOT be approved for export
    unapproved_batch = create_migration_batch(
        user_id=users["analyst"],
        simulation_id=int(sim2["simulation_id"]),
        batch_name="Unapproved Map Batch",
        db_path=db_path,
    )
    submit_batch_for_review(user_id=users["analyst"], batch_id=int(unapproved_batch["batch_id"]), db_path=db_path)
    with pytest.raises(ValidationError, match="Approved"):
        approve_batch_for_export(user_id=users["steward"], batch_id=int(unapproved_batch["batch_id"]), db_path=db_path)
    fail_migration_batch(user_id=users["steward"], batch_id=int(unapproved_batch["batch_id"]), reason="Mapping v2 unapproved", db_path=db_path)

    # Approved mapping batch lifecycle + exports
    batch = create_migration_batch(
        user_id=users["analyst"],
        simulation_id=int(sim["simulation_id"]),
        batch_name="Suppliers SAP S4 Batch 1",
        db_path=db_path,
    )
    with pytest.raises(ValidationError, match="Approved for Export"):
        generate_migration_export_package(user_id=users["analyst"], batch_id=int(batch["batch_id"]), export_format="json", db_path=db_path)

    submit_batch_for_review(user_id=users["analyst"], batch_id=int(batch["batch_id"]), db_path=db_path)
    with pytest.raises(AuthorizationError):
        approve_batch_for_export(user_id=users["analyst"], batch_id=int(batch["batch_id"]), db_path=db_path)

    batch = approve_batch_for_export(user_id=users["admin"], batch_id=int(batch["batch_id"]), db_path=db_path)
    assert batch["execution_status"] == "Approved for Export"

    # Viewer cannot generate batch export
    with pytest.raises(AuthorizationError):
        generate_migration_export_package(user_id=users["viewer"], batch_id=int(batch["batch_id"]), export_format="json", db_path=db_path)

    # JSON export checks
    json_pkg = generate_migration_export_package(
        user_id=users["analyst"],
        batch_id=int(batch["batch_id"]),
        export_format="json",
        db_path=db_path,
    )
    parsed_json = json.loads(json_pkg["file_bytes"].decode("utf-8"))
    assert len(parsed_json["valid_records"]) == 2
    assert len(parsed_json["rejected_records"]) == 3
    valid_ids = {r["supplier_id"] for r in parsed_json["valid_records"]}
    assert valid_ids == {"SUP-001", "SUP-002"}
    assert all(r["supplier_name"] != "Nordic Oats Duplicate" for r in parsed_json["valid_records"])
    assert parsed_json["batch_metadata"]["source_snapshot_hash"] == source_sha
    assert "password" not in json.dumps(parsed_json).lower()

    # CSV ZIP export checks
    csv_pkg = generate_migration_export_package(
        user_id=users["analyst"],
        batch_id=int(batch["batch_id"]),
        export_format="csv",
        db_path=db_path,
    )
    with zipfile.ZipFile(io.BytesIO(csv_pkg["file_bytes"])) as zf:
        names = set(zf.namelist())
        assert {"valid_records.csv", "warning_records.csv", "rejected_exceptions.csv", "mapping_documentation.csv", "batch_metadata.json"} <= names
        valid_csv_df = pd.read_csv(io.BytesIO(zf.read("valid_records.csv")))
        rej_csv_df = pd.read_csv(io.BytesIO(zf.read("rejected_exceptions.csv")))
        assert len(valid_csv_df) == 2
        assert len(rej_csv_df) == 3

    # XLSX export checks
    xlsx_pkg = generate_migration_export_package(
        user_id=users["analyst"],
        batch_id=int(batch["batch_id"]),
        export_format="xlsx",
        db_path=db_path,
    )
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_pkg["file_bytes"]))
    assert {"Valid_Records", "Warning_Records", "Rejected_Exceptions", "Mapping_Doc", "Transformations", "Reconciliation", "Batch_Metadata"} <= set(wb.sheetnames)
    assert wb["Valid_Records"].max_row == 3  # header + 2 valid
    assert wb["Rejected_Exceptions"].max_row == 4  # header + 3 rejected

    details = get_batch_details(int(batch["batch_id"]), db_path=db_path)
    assert details["batch"]["execution_status"] == "Exported"
    assert len(details["exports"]) == 3
    assert len(details["history"]) == 4

    # DB integrity checks after full lifecycle
    conn = get_connection(db_path)
    try:
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()


def test_empty_dataset_composite_keys_and_warning_separation(stage9_env: dict[str, Any]) -> None:
    db_path = stage9_env["db_path"]
    uploads_dir = stage9_env["uploads_dir"]
    users = stage9_env["users"]

    # 1. Empty dataset simulation -> Cannot Assess
    empty_ds = ingest_uploaded_bytes(
        "empty_map.csv",
        b"supplier_id,ingredient_id,lead_time_days\n",
        logical_name="Empty Mapping",
        uploaded_by=users["analyst"],
        db_path=db_path,
        uploads_dir=uploads_dir,
    )
    schemas = ensure_preset_target_schemas(actor_user_id=users["analyst"], db_path=db_path)
    map_schema = [s for s in schemas if s["schema_name"] == "SAP_S4_Supplier_Ingredient_Map_v1"][0]
    m_empty = save_mapping(
        user_id=users["analyst"],
        source_dataset_id=empty_ds.dataset_id,
        target_schema_id=int(map_schema["target_schema_id"]),
        mapping_name="Empty Map",
        mappings=[
            {"source_column": "supplier_id", "target_column": "supplier_id"},
            {"source_column": "ingredient_id", "target_column": "ingredient_id"},
        ],
        composite_key_columns=["supplier_id", "ingredient_id"],
        db_path=db_path,
    )
    sim_empty = run_dry_run_simulation(user_id=users["analyst"], mapping_id=int(m_empty["mapping_id"]), db_path=db_path)
    assert sim_empty["total_source_rows"] == 0
    assert sim_empty["validation_success_pct"] is None
    assert sim_empty["reconciliation_status"] == "Cannot Assess"

    # 2. Composite business keys + warnings separated from valid & excluded if flag False
    map_csv = (
        "supplier_id,ingredient_id,lead_time_days,unit_cost_usd,is_preferred\n"
        "SUP-1,ING-1,10,5.25,true\n"
        "SUP-1,ING-2,12,6.00,false\n"
        "SUP-1,ING-2,14,7.00,true\n"
    ).encode("utf-8")
    comp_ds = ingest_uploaded_bytes(
        "comp_map.csv",
        map_csv,
        logical_name="Composite Map",
        uploaded_by=users["analyst"],
        db_path=db_path,
        uploads_dir=uploads_dir,
    )
    m_comp = save_mapping(
        user_id=users["analyst"],
        source_dataset_id=comp_ds.dataset_id,
        target_schema_id=int(map_schema["target_schema_id"]),
        mapping_name="Composite Key Map",
        mappings=[
            {"source_column": "supplier_id", "target_column": "supplier_id"},
            {"source_column": "ingredient_id", "target_column": "ingredient_id"},
            {"source_column": "lead_time_days", "target_column": "lead_time_days"},
            {"source_column": "unit_cost_usd", "target_column": "unit_cost_usd"},
            {"source_column": "is_preferred", "target_column": "is_preferred"},
        ],
        composite_key_columns=["supplier_id", "ingredient_id"],
        db_path=db_path,
    )
    # Trigger a lookup warning on SUP-1,ING-2 first row via lookup_replace unmatched_action='warning'
    save_transformation_config(
        user_id=users["analyst"],
        mapping_id=int(m_comp["mapping_id"]),
        config_name="Lookup Warning Test",
        rules=[
            {
                "rule_id": "WARN_ING",
                "transformation_type": "lookup_replace",
                "source_column": "ingredient_id",
                "target_column": "ingredient_id",
                "params": {"lookup_table": {"ING-1": "ING-001"}, "unmatched_action": "warning"},
            }
        ],
        db_path=db_path,
    )
    sim_comp = run_dry_run_simulation(user_id=users["analyst"], mapping_id=int(m_comp["mapping_id"]), db_path=db_path)
    # Row 0 clean Valid; Row 1 Valid with Warnings; Row 2 duplicate (SUP-1, ING-2) Rejected
    assert sim_comp["valid_count"] == 1
    assert sim_comp["warning_count"] == 1
    assert sim_comp["rejected_count"] == 1
    assert sim_comp["duplicate_target_key_count"] == 1

    submit_mapping_for_review(user_id=users["analyst"], mapping_id=int(m_comp["mapping_id"]), db_path=db_path)
    approve_mapping(user_id=users["steward"], mapping_id=int(m_comp["mapping_id"]), db_path=db_path)
    batch = create_migration_batch(user_id=users["analyst"], simulation_id=int(sim_comp["simulation_id"]), batch_name="Comp Batch", db_path=db_path)
    submit_batch_for_review(user_id=users["analyst"], batch_id=int(batch["batch_id"]), db_path=db_path)
    approve_batch_for_export(user_id=users["steward"], batch_id=int(batch["batch_id"]), db_path=db_path)

    pkg_no_warn = generate_migration_export_package(
        user_id=users["analyst"],
        batch_id=int(batch["batch_id"]),
        export_format="json",
        include_warnings_in_valid_bundle=False,
        db_path=db_path,
    )
    parsed = json.loads(pkg_no_warn["file_bytes"].decode("utf-8"))
    assert len(parsed["valid_records"]) == 1
    assert len(parsed["warning_records"]) == 0
    assert len(parsed["rejected_records"]) == 1


def test_stage9_snacksphere_sample_and_ui_integration(stage9_env: dict[str, Any]) -> None:
    db_path = stage9_env["db_path"]
    uploads_dir = stage9_env["uploads_dir"]
    users = stage9_env["users"]
    passwords = stage9_env["passwords"]

    sample_suppliers = Path("data/sample_datasets/suppliers.csv")
    assert sample_suppliers.exists()
    raw_bytes = sample_suppliers.read_bytes()
    ds = ingest_uploaded_bytes(
        "suppliers.csv",
        raw_bytes,
        logical_name="SnackSphere Suppliers",
        uploaded_by=users["analyst"],
        db_path=db_path,
        uploads_dir=uploads_dir,
    )
    schemas = ensure_preset_target_schemas(actor_user_id=users["analyst"], db_path=db_path)
    sup_schema = [s for s in schemas if s["schema_name"] == "SAP_S4_Supplier_Master_v1"][0]

    # Suggest draft and run dry run against actual SnackSphere synthetic suppliers.csv
    from services.migration_workbench_service import suggest_mapping_draft

    draft = suggest_mapping_draft(dataset_id=ds.dataset_id, target_schema_id=int(sup_schema["target_schema_id"]), db_path=db_path)
    saved_map = save_mapping(
        user_id=users["analyst"],
        source_dataset_id=ds.dataset_id,
        target_schema_id=int(sup_schema["target_schema_id"]),
        mapping_name="SnackSphere Suppliers -> SAP",
        mappings=draft["suggested_mappings"],
        db_path=db_path,
    )
    sim = run_dry_run_simulation(user_id=users["analyst"], mapping_id=int(saved_map["mapping_id"]), db_path=db_path)
    assert sim["total_source_rows"] > 0
    assert sim["valid_count"] + sim["warning_count"] + sim["rejected_count"] == sim["total_source_rows"]

    # Streamlit AppTest: empty DB & populated DB rendering of Migration Workbench + Viewer RBAC
    at = AppTest.from_file("app/main.py", default_timeout=25)
    at.run()
    at.text_input[0].set_value("steward")
    at.text_input[1].set_value(passwords["steward"])
    at.button[0].click().run()
    assert not at.exception

    at.session_state["active_page"] = "Migration Workbench"
    at.run()
    assert not at.exception
    assert not at.error
    assert any("Migration Planning &amp; Execution Workbench" in m.value for m in at.markdown)

    # Viewer stays strictly read-only in UI (save/approve/export actions disabled)
    at_v = AppTest.from_file("app/main.py", default_timeout=25)
    at_v.run()
    at_v.text_input[0].set_value("viewer")
    at_v.text_input[1].set_value(passwords["viewer"])
    at_v.button[0].click().run()
    assert not at_v.exception
    at_v.session_state["active_page"] = "Migration Workbench"
    at_v.run()
    assert not at_v.exception
    assert not at_v.error
    assert any("Migration Planning &amp; Execution Workbench" in m.value for m in at_v.markdown)
    save_btns = [b for b in at_v.button if "Save Mapping" in b.label or "Generate Export" in b.label]
    assert save_btns and all(b.disabled for b in save_btns)


def test_stage9_ui_mixed_type_preview_and_autosuggest_refresh(stage9_env: dict[str, Any]) -> None:
    """Verify Tab 2 mixed-type preview DataFrame renders without ArrowInvalid and Tab 1 Auto-Suggest refreshes."""
    from app.pages_impl.migration_workbench import _arrow_safe_df

    db_path = stage9_env["db_path"]
    uploads_dir = stage9_env["uploads_dir"]
    users = stage9_env["users"]
    passwords = stage9_env["passwords"]

    mixed_df = pd.DataFrame(
        [
            {"id": "1", "num": "10"},
            {"id": "2", "num": "bad_int"},
        ]
    )
    safe = _arrow_safe_df(pd.DataFrame([{"col": 10}, {"col": "bad_int"}]))
    assert safe["col"].tolist() == ["10", "bad_int"]

    ds = ingest_uploaded_bytes(
        "mixed_ui.csv",
        mixed_df.to_csv(index=False).encode("utf-8"),
        logical_name="Mixed UI",
        uploaded_by=users["analyst"],
        db_path=db_path,
        uploads_dir=uploads_dir,
    )
    ensure_preset_target_schemas(actor_user_id=users["analyst"], db_path=db_path)

    at = AppTest.from_file("app/main.py", default_timeout=25)
    at.run()
    at.text_input[0].set_value("admin")
    at.text_input[1].set_value(passwords["admin"])
    at.button[0].click().run()
    assert not at.exception

    at.session_state["active_page"] = "Migration Workbench"
    at.session_state["selected_dataset_id"] = ds.dataset_id
    at.run()
    assert not at.exception

    [b for b in at.button if str(b.key).startswith("mig_auto_suggest_")][0].click().run()
    assert not at.exception and not at.error
    [b for b in at.button if b.label == "Save Mapping Version (Draft)"][0].click().run()
    assert not at.exception and not at.error

    tr_ta = [t for t in at.text_area if str(t.key).startswith("mig_tr_rules_json_")][0]
    tr_ta.set_value(
        json.dumps(
            [
                {
                    "rule_id": "MIX_NUM",
                    "transformation_type": "to_numeric",
                    "source_column": "num",
                    "target_column": "num",
                    "params": {"target_subtype": "int"},
                }
            ]
        )
    )
    [b for b in at.button if b.key == "mig_tr_preview_btn"][0].click().run()
    assert not at.exception and not at.error

