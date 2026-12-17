"""Stage 6 Streamlit UI, AppTest navigation, RBAC, charts, and report integration tests."""

from __future__ import annotations

import secrets
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.components.charts import (
    build_classification_scores_chart,
    build_donut_distribution_chart,
    build_quality_dimensions_bar_chart,
    build_relationship_graph,
    build_severity_bar_chart,
)
from core.exceptions import AuthorizationError, ValidationError
from db.connection import get_connection
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.auth_service import authenticate_user, list_users_directory
from services.dashboard_service import get_overview_metrics, get_settings_state, update_scoring_settings
from services.demo_workspace_service import initialize_demo_workspace
from services.report_service import REPORT_TYPES, generate_report_payload


@pytest.fixture
def stage6_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    passwords: dict[str, str] = {}
    for uname, _, _, _, env_var in INITIAL_ACCOUNTS:
        pw = f"Tmp9!{secrets.token_urlsafe(10)}aB"
        monkeypatch.setenv(env_var, pw)
        passwords[uname] = pw

    prod_db = tmp_path / "prod.db"
    prod_up = tmp_path / "prod_up"
    demo_db = tmp_path / "demo.db"
    demo_up = tmp_path / "demo_up"

    init_database(db_path=prod_db)
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(prod_db))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(prod_up))
    monkeypatch.setenv("DATABRIDGE_DEMO_DB_PATH", str(demo_db))
    monkeypatch.setenv("DATABRIDGE_DEMO_UPLOADS_DIR", str(demo_up))

    conn = get_connection(prod_db)
    try:
        users = {
            r["username"]: int(r["user_id"])
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
    finally:
        conn.close()

    return {
        "prod_db": prod_db,
        "prod_up": prod_up,
        "demo_db": demo_db,
        "demo_up": demo_up,
        "passwords": passwords,
        "users": users,
    }


def test_auth_login_rbac_settings_and_no_password_exposure(stage6_env: dict) -> None:
    prod_db = stage6_env["prod_db"]
    passwords = stage6_env["passwords"]
    users = stage6_env["users"]

    with pytest.raises(AuthorizationError):
        authenticate_user("admin", "WrongPassword123", db_path=prod_db)

    admin_ctx = authenticate_user("admin", passwords["admin"], db_path=prod_db)
    assert admin_ctx["role"] == "Admin"
    assert "password_hash" not in admin_ctx

    roster = list_users_directory(actor_user_id=admin_ctx["user_id"], db_path=prod_db)
    assert len(roster) == 4
    assert all("password_hash" not in u for u in roster)

    # RBAC: non-Admin cannot update scoring settings
    with pytest.raises(AuthorizationError):
        update_scoring_settings(
            actor_user_id=users["steward"],
            weights={"completeness": 0.25, "uniqueness": 0.20, "validity": 0.20, "consistency": 0.15, "referential_integrity": 0.20},
            thresholds={"ready_min_score": 85.0, "remediation_min_score": 60.0},
            db_path=prod_db,
        )

    # Sum != 1.0 rejected cleanly
    with pytest.raises(ValidationError, match="sum to 1.00"):
        update_scoring_settings(
            actor_user_id=users["admin"],
            weights={"completeness": 0.50, "uniqueness": 0.20, "validity": 0.20, "consistency": 0.20, "referential_integrity": 0.20},
            thresholds={"ready_min_score": 85.0, "remediation_min_score": 60.0},
            db_path=prod_db,
        )

    updated = update_scoring_settings(
        actor_user_id=users["admin"],
        weights={"completeness": 0.30, "uniqueness": 0.20, "validity": 0.20, "consistency": 0.15, "referential_integrity": 0.15},
        thresholds={"ready_min_score": 88.0, "remediation_min_score": 62.0},
        db_path=prod_db,
    )
    assert updated["weights"]["completeness"] == pytest.approx(0.30)
    assert get_settings_state(db_path=prod_db)["thresholds"]["ready_min_score"] == 88.0


def test_apptest_startup_login_logout_and_all_11_pages_empty_state(stage6_env: dict) -> None:
    passwords = stage6_env["passwords"]
    at = AppTest.from_file("app/main.py", default_timeout=20)
    at.run()
    assert not at.exception
    # Login screen displayed first
    assert any("Sign In" in sub.value for sub in at.subheader)

    # Failed login displays error banner cleanly
    at.text_input[0].set_value("analyst")
    at.text_input[1].set_value("WrongPass999")
    at.button[0].click().run()
    assert not at.exception
    assert len(at.error) >= 1

    # Valid login lands on Overview Dashboard empty state
    at.text_input[0].set_value("analyst")
    at.text_input[1].set_value(passwords["analyst"])
    at.button[0].click().run()
    assert not at.exception
    assert at.session_state["auth_user"]["username"] == "analyst"

    # Navigate across all 11 pages on empty DB without any crash
    pages = [
        "Overview Dashboard",
        "Dataset Explorer",
        "Data Profiling",
        "Classification",
        "Data Quality",
        "Issue Explorer",
        "Metadata Catalogue",
        "Relationships",
        "Migration Readiness",
        "Migration Workbench",
        "Reports",
        "Advanced Analytics",
        "Settings",
        "Operations & System Health",
    ]
    for page_name in pages:
        at.session_state["active_page"] = page_name
        at.run()
        assert not at.exception, f"Page '{page_name}' crashed on empty DB: {at.exception}"

    # Logout clears session cleanly
    logout_btn = next(b for b in at.sidebar.button if b.key == "sb_logout_btn")
    logout_btn.click().run()
    assert not at.exception
    assert "auth_user" not in at.session_state


def test_isolated_demo_workspace_all_11_pages_charts_and_reports(stage6_env: dict) -> None:
    prod_db = stage6_env["prod_db"]
    demo_db = stage6_env["demo_db"]
    demo_up = stage6_env["demo_up"]
    passwords = stage6_env["passwords"]
    users = stage6_env["users"]

    # Initialize isolated demo workspace from SnackSphere sample datasets
    res = initialize_demo_workspace(
        actor_user_id=users["analyst"],
        source_db_path=prod_db,
        demo_db_path=demo_db,
        demo_uploads_dir=demo_up,
    )
    assert res["datasets_loaded"] == 11

    # Production DB must remain strictly empty (zero demo pollution!)
    prod_metrics = get_overview_metrics(db_path=prod_db)
    assert prod_metrics["total_datasets"] == 0

    demo_metrics = get_overview_metrics(db_path=demo_db)
    assert demo_metrics["total_datasets"] == 10  # 10 active logical datasets (suppliers v2 supersedes v1)
    assert demo_metrics["avg_quality_score"] is not None

    # Verify all 6 report types export cleanly in CSV, XLSX, PDF without errors
    for r_type in REPORT_TYPES:
        for fmt in ("csv", "xlsx", "pdf"):
            payload = generate_report_payload(
                report_type=r_type,
                file_format=fmt,
                actor_user_id=users["viewer"],
                dataset_id=None,
                db_path=demo_db,
            )
            assert len(payload["bytes"]) > 50

    # Verify chart builders handle Not Assessed distinctly from 0%
    dim_fig = build_quality_dimensions_bar_chart(
        [
            {"dimension_name": "Completeness", "score": 95.0, "status": "Assessed", "effective_weight": 0.30},
            {"dimension_name": "Referential Integrity", "score": None, "status": "Not Assessed", "effective_weight": 0.0},
        ]
    )
    assert list(dim_fig.data[0].text) == ["95.0%", "Not Assessed"]
    assert build_donut_distribution_chart("Health", demo_metrics["health_distribution"]) is not None
    assert build_severity_bar_chart({"Critical": 2, "High": 1}) is not None
    assert build_classification_scores_chart({"Master Data": 85.0, "Transactional Data": 20.0}) is not None
    assert build_relationship_graph(
        [
            {
                "parent_dataset_name": "Suppliers",
                "parent_column": "supplier_id",
                "child_dataset_name": "Supplier-Ingredient Mapping",
                "child_column": "supplier_id",
                "validation_status": "Broken / Orphans Found",
                "discovery_confidence_score": 98.0,
                "referential_integrity_pct": 97.33,
                "orphan_count": 2,
            }
        ]
    ) is not None

    # Render all 11 Streamlit pages on populated demo workspace as Data Steward
    at = AppTest.from_file("app/main.py", default_timeout=25)
    at.run()
    at.text_input[0].set_value("steward")
    at.text_input[1].set_value(passwords["steward"])
    at.button[0].click().run()
    assert not at.exception

    at.session_state["workspace_mode"] = "demo"
    pages = [
        "Overview Dashboard",
        "Dataset Explorer",
        "Data Profiling",
        "Classification",
        "Data Quality",
        "Issue Explorer",
        "Metadata Catalogue",
        "Relationships",
        "Migration Readiness",
        "Migration Workbench",
        "Reports",
        "Advanced Analytics",
        "Settings",
        "Operations & System Health",
    ]
    for page_name in pages:
        at.session_state["active_page"] = page_name
        at.run()
        assert not at.exception, f"Page '{page_name}' crashed on populated demo workspace: {at.exception}"


def test_viewer_rbac_upload_preview_and_service_actions_integration(
    tmp_path: Path,
    stage6_env: dict,
) -> None:
    from core.exceptions import DuplicateDatasetError, FileValidationError
    from services.classification_service import classify_and_save_dataset
    from services.dataset_service import ingest_uploaded_bytes, inspect_upload
    from services.metadata_service import approve_metadata, propose_or_update_metadata
    from services.migration_service import assess_migration_readiness
    from services.quality_service import get_issues, get_latest_assessment, run_quality_assessment, update_issue_review_status
    from services.relationship_service import confirm_relationship, propose_relationship

    prod_db = stage6_env["prod_db"]
    prod_up = stage6_env["prod_up"]
    passwords = stage6_env["passwords"]
    users = stage6_env["users"]

    # 1. Viewer login in AppTest -> Upload CTA must be disabled
    at_v = AppTest.from_file("app/main.py", default_timeout=20)
    at_v.run()
    at_v.text_input[0].set_value("viewer")
    at_v.text_input[1].set_value(passwords["viewer"])
    at_v.button[0].click().run()
    assert not at_v.exception
    upload_ctas = [b for b in at_v.button if b.key == "overview_upload_cta"]
    assert upload_ctas and upload_ctas[0].disabled is True

    # 2. Preview & Upload error handling + version confirmation guard
    sample_csv = tmp_path / "vendors_preview.csv"
    sample_csv.write_text("supplier_id,supplier_name,country\nSUP-1,Alpha Foods,USA\nSUP-2,,DE\n", encoding="utf-8")
    prev = inspect_upload(sample_csv)
    assert prev.row_count == 2 and prev.column_count == 3

    with pytest.raises(FileValidationError):
        ingest_uploaded_bytes("bad.txt", b"a,b\n1,2", db_path=prod_db, uploads_dir=prod_up)
    with pytest.raises(FileValidationError):
        ingest_uploaded_bytes("empty.csv", b"", db_path=prod_db, uploads_dir=prod_up)

    v1 = ingest_uploaded_bytes(
        "vendors_preview.csv",
        sample_csv.read_bytes(),
        logical_name="Vendors Demo",
        uploaded_by=users["analyst"],
        db_path=prod_db,
        uploads_dir=prod_up,
    )
    with pytest.raises(DuplicateDatasetError):
        ingest_uploaded_bytes(
            "vendors_preview.csv",
            sample_csv.read_bytes(),
            logical_name="Vendors Demo",
            confirm_new_version=False,
            uploaded_by=users["analyst"],
            db_path=prod_db,
            uploads_dir=prod_up,
        )

    # 3. End-to-end backend actions triggered from UI workflows
    cls = classify_and_save_dataset(v1.dataset_id, actor_user_id=users["analyst"], db_path=prod_db)
    assert cls["review_status"] == "Pending Review"

    propose_or_update_metadata(
        v1.dataset_id,
        actor_user_id=users["analyst"],
        updates={
            "description": "UI uploaded vendor file",
            "business_domain": "Procurement",
            "business_owner": "Elena Vance",
            "data_steward": "Marcus Chen",
            "source_system": "Upload",
            "target_system": "ERP",
        },
        submit_for_review=True,
        db_path=prod_db,
    )
    meta_app = approve_metadata(v1.dataset_id, reviewer_id=users["steward"], db_path=prod_db)
    assert meta_app["approval_status"] == "Approved"

    qa_before = run_quality_assessment(v1.dataset_id, actor_user_id=users["analyst"], db_path=prod_db)
    issues = get_issues(dataset_id=v1.dataset_id, db_path=prod_db)
    if issues:
        update_issue_review_status(
            issues[0]["issue_id"],
            reviewer_id=users["steward"],
            new_status="Resolved",
            reviewer_notes="Reviewed in UI test",
            db_path=prod_db,
        )
    qa_after = get_latest_assessment(v1.dataset_id, db_path=prod_db)
    assert qa_after["overall_quality_score"] == qa_before["overall_quality_score"]

    child_csv = b"line_id,supplier_id\nL-1,SUP-1\nL-2,SUP-99\n"
    child_v1 = ingest_uploaded_bytes(
        "vendor_lines.csv",
        child_csv,
        logical_name="Vendor Lines",
        uploaded_by=users["analyst"],
        db_path=prod_db,
        uploads_dir=prod_up,
    )
    rel = propose_relationship(
        parent_dataset_id=v1.dataset_id,
        parent_column="supplier_id",
        child_dataset_id=child_v1.dataset_id,
        child_column="supplier_id",
        actor_user_id=users["analyst"],
        db_path=prod_db,
    )
    assert rel["discovery_confidence_score"] != rel["referential_integrity_pct"]
    rel_conf = confirm_relationship(rel["relationship_id"], reviewer_id=users["steward"], db_path=prod_db)
    assert rel_conf["validation_status"] == "Broken / Orphans Found"

    mr = assess_migration_readiness(v1.dataset_id, actor_user_id=users["analyst"], db_path=prod_db)
    assert mr["readiness_outcome"] in ("Ready with Conditions", "Needs Remediation", "Not Ready", "Ready for Migration")


def test_issue_explorer_and_reports_none_dataset_selection_regression(stage6_env: dict) -> None:
    """Verify None, missing ID, valid ID, and empty dataset states across Issue Explorer and Reports."""
    from app.components.ui_elements import resolve_dataset_index
    from services.dashboard_service import get_explorer_dataset_rows

    # 1. Pure selector resolver unit checks (all 5 edge cases)
    assert resolve_dataset_index([None], None) == 0
    assert resolve_dataset_index([None], 9999) == 0
    assert resolve_dataset_index([None, 2, 5], None) == 0
    assert resolve_dataset_index([None, 2, 5], 5) == 2
    assert resolve_dataset_index([None, 2, 5], "2") == 1
    assert resolve_dataset_index([None, 2, 5], 9999) == 0
    assert resolve_dataset_index([None, 2, 5], "invalid") == 0

    prod_db = stage6_env["prod_db"]
    demo_db = stage6_env["demo_db"]
    demo_up = stage6_env["demo_up"]
    passwords = stage6_env["passwords"]
    users = stage6_env["users"]

    # 2. AppTest on empty DB with explicit selected_dataset_id=None and invalid ID
    at_empty = AppTest.from_file("app/main.py", default_timeout=20)
    at_empty.run()
    at_empty.text_input[0].set_value("steward")
    at_empty.text_input[1].set_value(passwords["steward"])
    at_empty.button[0].click().run()
    assert not at_empty.exception

    for state_val in (None, 99999, "bad_id"):
        at_empty.session_state["selected_dataset_id"] = state_val
        at_empty.session_state["active_page"] = "Issue Explorer"
        at_empty.run()
        assert not at_empty.exception
        assert any("No Datasets Available" in m.value for m in at_empty.markdown)

        at_empty.session_state["active_page"] = "Reports"
        at_empty.run()
        assert not at_empty.exception
        assert any("No Data to Export" in m.value for m in at_empty.markdown)

    # 3. Populated Demo Workspace: Issue Explorer & Reports with None, invalid ID, and valid ID
    initialize_demo_workspace(
        actor_user_id=users["analyst"],
        source_db_path=prod_db,
        demo_db_path=demo_db,
        demo_uploads_dir=demo_up,
    )
    active_rows = get_explorer_dataset_rows(db_path=demo_db)
    valid_did = int(active_rows[0]["dataset_id"])

    at_demo = AppTest.from_file("app/main.py", default_timeout=25)
    at_demo.run()
    at_demo.text_input[0].set_value("steward")
    at_demo.text_input[1].set_value(passwords["steward"])
    at_demo.button[0].click().run()
    assert not at_demo.exception

    at_demo.session_state["workspace_mode"] = "demo"
    for state_val in (None, 99999, valid_did):
        at_demo.session_state["selected_dataset_id"] = state_val
        for target_page in ("Issue Explorer", "Reports", "Dataset Explorer", "Metadata Catalogue"):
            at_demo.session_state["active_page"] = target_page
            at_demo.run()
            assert not at_demo.exception, (
                f"Page '{target_page}' crashed with selected_dataset_id={state_val!r}: {at_demo.exception}"
            )


def test_login_handles_uninitialized_db_without_raw_sqlite_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing schema/users table must show clean ConfigurationError guidance rather than raw SQLite errors."""
    from core.exceptions import ConfigurationError
    from scripts.init_db import INITIAL_ACCOUNTS

    empty_db = tmp_path / "uninitialized.db"
    empty_db.touch()
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(empty_db))
    for _, _, _, _, ev in INITIAL_ACCOUNTS:
        monkeypatch.delenv(ev, raising=False)

    # Direct service check stays protected against raw OperationalError
    with pytest.raises(ConfigurationError, match="not initialized"):
        authenticate_user("admin", "AnyPass123!", db_path=empty_db)

    # UI startup with uninitialized DB and no setup secrets/env vars displays actionable instructions cleanly
    at = AppTest.from_file("app/main.py", default_timeout=20)
    at.run()
    assert not at.exception
    assert any("DATABRIDGE_ADMIN_PASSWORD" in e.value for e in at.error)


def test_streamlit_cloud_first_boot_auto_init_from_st_secrets_and_repeated_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """First boot auto-initializes DB from st.secrets; repeated startups preserve existing accounts & data."""
    from scripts.init_db import INITIAL_ACCOUNTS
    from services.dataset_service import ingest_uploaded_bytes

    cloud_db = tmp_path / "cloud_boot.db"
    cloud_uploads = tmp_path / "cloud_uploads"
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(cloud_db))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(cloud_uploads))

    secret_passwords: dict[str, str] = {}
    for uname, _, _, _, ev in INITIAL_ACCOUNTS:
        monkeypatch.delenv(ev, raising=False)
        secret_passwords[ev] = f"Cloud9!{secrets.token_urlsafe(10)}zQ"

    # 1. First-time startup on completely missing DB file using Streamlit secrets only
    at1 = AppTest.from_file("app/main.py", default_timeout=25)
    for ev, val in secret_passwords.items():
        at1.secrets[ev] = val
    at1.run()
    assert not at1.exception
    assert not at1.error
    assert cloud_db.exists()

    # Sign in as admin initialized from st.secrets
    at1.text_input[0].set_value("admin")
    at1.text_input[1].set_value(secret_passwords["DATABRIDGE_ADMIN_PASSWORD"])
    at1.button[0].click().run()
    assert not at1.exception
    assert not at1.error

    # Capture existing user password hash & seed a record to verify preservation on repeated boot
    conn = get_connection(cloud_db)
    try:
        admin_row = conn.execute("SELECT user_id, password_hash FROM users WHERE username = 'admin'").fetchone()
        assert admin_row is not None
        admin_id = int(admin_row["user_id"])
        original_hash = str(admin_row["password_hash"])
    finally:
        conn.close()

    ingest_uploaded_bytes(
        "cloud_check.csv",
        b"supplier_id,supplier_name\nSUP-100,Alpine\n",
        logical_name="Cloud Check",
        uploaded_by=admin_id,
        db_path=cloud_db,
        uploads_dir=cloud_uploads,
    )

    # 2. Repeated application startup with DIFFERENT secrets and NO env vars must NEVER reset accounts/data
    at2 = AppTest.from_file("app/main.py", default_timeout=25)
    at2.secrets["DATABRIDGE_ADMIN_PASSWORD"] = "DifferentIgnoredPass999"
    at2.run()
    assert not at2.exception
    assert not at2.error

    conn2 = get_connection(cloud_db)
    try:
        row2 = conn2.execute("SELECT password_hash FROM users WHERE username = 'admin'").fetchone()
        ds_cnt = int(conn2.execute("SELECT COUNT(*) FROM datasets").fetchone()[0])
        assert str(row2["password_hash"]) == original_hash
        assert ds_cnt == 1
    finally:
        conn2.close()

    # Signing in with the original password succeeds; ignored replacement password fails
    at2.text_input[0].set_value("admin")
    at2.text_input[1].set_value("DifferentIgnoredPass999")
    at2.button[0].click().run()
    assert any("Invalid username or password" in e.value for e in at2.error)

    at2.text_input[1].set_value(secret_passwords["DATABRIDGE_ADMIN_PASSWORD"])
    at2.button[0].click().run()
    assert not at2.exception
    assert at2.session_state["auth_user"]["username"] == "admin"




