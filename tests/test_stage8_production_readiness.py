"""Stage 8 tests for Config, Secret Redaction, Backups, Restore, Monitoring, Alerts, Automation & UI."""

from __future__ import annotations

import logging
import secrets
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import (
    AuthorizationError,
    ConfigurationError,
    DatabaseError,
    ValidationError,
)
from core.logging_setup import get_logger, read_recent_error_entries, redact_sensitive_text
from core.settings import get_redacted_config_summary, load_runtime_settings
from db.connection import get_connection
from scripts.healthcheck import main as healthcheck_main
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from scripts.run_ops_task import main as ops_cli_main
from services.backup_service import (
    create_database_backup,
    list_backups,
    restore_database_backup,
    validate_sqlite_backup_file,
)
from services.dataset_service import ingest_and_profile_file
from services.monitoring_service import collect_system_health
from services.operations_service import (
    emit_alert,
    list_alerts,
    list_operational_task_history,
    run_operational_task,
    update_alert_status,
)


@pytest.fixture
def stage8_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    passwords: dict[str, str] = {}
    for uname, _, _, _, env_var in INITIAL_ACCOUNTS:
        pw = f"Tmp9!{secrets.token_urlsafe(10)}aB"
        monkeypatch.setenv(env_var, pw)
        passwords[uname] = pw

    db_file = tmp_path / "stage8.db"
    uploads_dir = tmp_path / "raw_uploads"
    backups_dir = tmp_path / "backups"
    logs_dir = tmp_path / "logs"

    monkeypatch.setenv("DATABRIDGE_ENV", "testing")
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(db_file))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("DATABRIDGE_BACKUPS_DIR", str(backups_dir))
    monkeypatch.setenv("DATABRIDGE_LOGS_DIR", str(logs_dir))
    monkeypatch.setenv("DATABRIDGE_LOG_LEVEL", "INFO")

    init_database(db_path=db_file)
    conn = get_connection(db_file)
    try:
        users = {
            r["username"]: int(r["user_id"])
            for r in conn.execute("SELECT user_id, username FROM users").fetchall()
        }
    finally:
        conn.close()

    return {
        "db_file": db_file,
        "uploads_dir": uploads_dir,
        "backups_dir": backups_dir,
        "logs_dir": logs_dir,
        "users": users,
        "passwords": passwords,
    }


def test_production_config_validation_and_secret_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage8_env: dict,
) -> None:
    # Invalid DATABRIDGE_ENV rejected
    monkeypatch.setenv("DATABRIDGE_ENV", "staging_invalid")
    with pytest.raises(ConfigurationError, match="DATABRIDGE_ENV"):
        load_runtime_settings()

    # Strict production mode rejects DEBUG log level and missing webhook if external alerts enabled
    monkeypatch.setenv("DATABRIDGE_ENV", "production")
    monkeypatch.setenv("DATABRIDGE_LOG_LEVEL", "DEBUG")
    with pytest.raises(ConfigurationError, match="DEBUG"):
        load_runtime_settings(strict_production=True)

    monkeypatch.setenv("DATABRIDGE_LOG_LEVEL", "INFO")
    monkeypatch.setenv("DATABRIDGE_EXTERNAL_ALERTS_ENABLED", "true")
    monkeypatch.delenv("DATABRIDGE_ALERT_WEBHOOK_URL", raising=False)
    with pytest.raises(ConfigurationError, match="DATABRIDGE_ALERT_WEBHOOK_URL"):
        load_runtime_settings(strict_production=True)

    monkeypatch.setenv("DATABRIDGE_EXTERNAL_ALERTS_ENABLED", "false")
    cfg = load_runtime_settings(strict_production=True)
    summary = get_redacted_config_summary(cfg)
    assert summary["environment"] == "production"
    # Never expose actual secret values in redacted summary
    summary_text = str(summary)
    for secret_pw in stage8_env["passwords"].values():
        assert secret_pw not in summary_text

    # Test log secret redaction
    scrubbed = redact_sensitive_text(
        f"password={stage8_env['passwords']['admin']} pbkdf2_sha256$salt$deadbeef Bearer tok_abc123"
    )
    assert stage8_env["passwords"]["admin"] not in scrubbed
    assert "deadbeef" not in scrubbed
    assert "tok_abc123" not in scrubbed

    logger_name = f"test.stage8.redaction.{secrets.token_hex(4)}"
    log = get_logger(logger_name, log_dir=stage8_env["logs_dir"])
    log.error("Failed auth password=%s token=supersecret99", stage8_env["passwords"]["admin"])
    for h in log.handlers:
        h.flush()
    entries = read_recent_error_entries(stage8_env["logs_dir"], limit=10)
    assert entries
    joined = "\n".join(e["message"] for e in entries)
    assert stage8_env["passwords"]["admin"] not in joined
    assert "supersecret99" not in joined


def test_wal_backup_integrity_validation_and_confirmed_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage8_env: dict,
) -> None:
    db_file = stage8_env["db_file"]
    uploads_dir = stage8_env["uploads_dir"]
    backups_dir = stage8_env["backups_dir"]
    users = stage8_env["users"]

    # Non-Admin cannot create or restore backups
    with pytest.raises(AuthorizationError):
        create_database_backup(
            actor_user_id=users["steward"],
            db_path=db_file,
            backups_dir=backups_dir,
        )

    # Ingest v1 before backup
    sup_v1 = ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers.csv",
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    bak1 = create_database_backup(
        actor_user_id=users["admin"],
        notes="Pre-v2 baseline checkpoint",
        db_path=db_file,
        backups_dir=backups_dir,
    )
    assert bak1["integrity_status"] == "Verified"
    assert Path(bak1["backup_filepath"]).exists()

    # Ingest v2 AFTER backup
    ingest_and_profile_file(
        SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        uploaded_by=users["analyst"],
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    conn = get_connection(db_file)
    assert int(conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]) == 2
    conn.close()

    # Restore without exact confirmation phrase must fail safely without altering DB
    with pytest.raises(ValidationError, match="confirmation phrase"):
        restore_database_backup(
            backup_id=bak1["backup_id"],
            confirmation_phrase="wrong phrase",
            actor_user_id=users["admin"],
            db_path=db_file,
            backups_dir=backups_dir,
        )

    # Corrupted backup file rejected safely before restore
    bad_bak = backups_dir / "corrupt.db"
    bad_bak.write_bytes(b"not a valid sqlite database")
    with pytest.raises(DatabaseError):
        validate_sqlite_backup_file(bad_bak)

    # Non-Admin cannot restore
    with pytest.raises(AuthorizationError):
        restore_database_backup(
            backup_id=bak1["backup_id"],
            confirmation_phrase=f"RESTORE {bak1['backup_filename']}",
            actor_user_id=users["analyst"],
            db_path=db_file,
            backups_dir=backups_dir,
        )

    # Admin restores bak1 -> takes automatic Pre-Restore Safety Snapshot & restores dataset count to 1
    res_restore = restore_database_backup(
        backup_id=bak1["backup_id"],
        confirmation_phrase=f"RESTORE {bak1['backup_filename']}",
        actor_user_id=users["admin"],
        db_path=db_file,
        backups_dir=backups_dir,
    )
    assert res_restore["post_integrity_check"] == "ok"
    assert res_restore["post_foreign_key_violations"] == 0
    assert (backups_dir / res_restore["safety_snapshot"]).exists()

    conn = get_connection(db_file)
    try:
        ds_cnt = int(conn.execute("SELECT COUNT(*) FROM datasets").fetchone()[0])
        assert ds_cnt == 1
        assert conn.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()

    # Simulate backup failure -> records Failed status & emits Critical Backup alert
    def fail_backup(*args, **kwargs):
        raise RuntimeError("Simulated disk I/O error")

    monkeypatch.setattr("services.backup_service.validate_sqlite_backup_file", fail_backup)
    with pytest.raises(RuntimeError, match="Simulated disk I/O error"):
        create_database_backup(actor_user_id=users["admin"], db_path=db_file, backups_dir=backups_dir)
    alerts = list_alerts(db_path=db_file)
    assert any(a["alert_category"] == "Backup" and a["severity"] == "Critical" for a in alerts)
    assert len(list_backups(db_path=db_file)) >= 2


def test_monitoring_automation_duplicate_prevention_alerts_and_cli(
    monkeypatch: pytest.MonkeyPatch,
    stage8_env: dict,
) -> None:
    db_file = stage8_env["db_file"]
    uploads_dir = stage8_env["uploads_dir"]
    backups_dir = stage8_env["backups_dir"]
    logs_dir = stage8_env["logs_dir"]
    users = stage8_env["users"]

    # Health check before any backup -> backup freshness is "Unknown / Not Assessed"
    h0 = collect_system_health(
        db_path=db_file,
        uploads_dir=uploads_dir,
        backups_dir=backups_dir,
        logs_dir=logs_dir,
    )
    assert h0["components"][0]["status"] == "Healthy"
    assert h0["components"][2]["status"] == "Unknown / Not Assessed"
    assert healthcheck_main() == 0

    # Scheduled task CLI disabled cleanly when flag is false
    monkeypatch.setenv("DATABRIDGE_ENABLE_SCHEDULER", "false")
    assert ops_cli_main(["--task", "health_check", "--trigger", "Scheduled"]) == 0

    # Enable scheduler -> run scheduled backup -> duplicate second run in window is skipped
    monkeypatch.setenv("DATABRIDGE_ENABLE_SCHEDULER", "true")
    first = run_operational_task(
        "database_backup",
        actor_user_id=users["admin"],
        trigger_type="Scheduled",
        schedule_key="daily-2026-12-16",
        schedule_window_minutes=60,
        db_path=db_file,
        backups_dir=backups_dir,
    )
    assert first["status"] == "Succeeded"

    second = run_operational_task(
        "database_backup",
        actor_user_id=users["admin"],
        trigger_type="Scheduled",
        schedule_key="daily-2026-12-16",
        schedule_window_minutes=60,
        db_path=db_file,
        backups_dir=backups_dir,
    )
    assert second["status"] == "Skipped - Duplicate"
    assert len(list_operational_task_history(db_path=db_file)) >= 2

    # Alerting workflow + RBAC
    alert = emit_alert(
        alert_category="Storage",
        severity="Warning",
        title="Disk Threshold Advisory",
        message="Test storage alert",
        source_component="test_stage8",
        db_path=db_file,
    )
    with pytest.raises(AuthorizationError):
        update_alert_status(alert["alert_id"], new_status="Acknowledged", actor_user_id=users["analyst"], db_path=db_file)
    ack = update_alert_status(alert["alert_id"], new_status="Acknowledged", actor_user_id=users["admin"], db_path=db_file)
    assert ack["status"] == "Acknowledged"

    # Health check after verified backup -> overall Healthy
    h1 = collect_system_health(
        db_path=db_file,
        uploads_dir=uploads_dir,
        backups_dir=backups_dir,
        logs_dir=logs_dir,
    )
    assert h1["components"][2]["status"] == "Healthy"


def test_operations_health_ui_page_and_healthz_probe(stage8_env: dict) -> None:
    passwords = stage8_env["passwords"]

    # 1. Healthz query parameter check without logging in (exposes no secrets/data)
    at_hz = AppTest.from_file("app/main.py", default_timeout=20)
    at_hz.query_params["healthz"] = "1"
    at_hz.run()
    assert not at_hz.exception
    assert len(at_hz.json) == 1
    assert "overall_status" in at_hz.json[0].value

    # 2. Admin renders Operations & System Health cleanly
    at = AppTest.from_file("app/main.py", default_timeout=20)
    at.run()
    at.text_input[0].set_value("admin")
    at.text_input[1].set_value(passwords["admin"])
    at.button[0].click().run()
    assert not at.exception

    at.session_state["active_page"] = "Operations & System Health"
    at.run()
    assert not at.exception

    # 3. Non-Admin (Viewer) sees read-only Operations page cleanly with controls disabled
    at_v = AppTest.from_file("app/main.py", default_timeout=20)
    at_v.run()
    at_v.text_input[0].set_value("viewer")
    at_v.text_input[1].set_value(passwords["viewer"])
    at_v.button[0].click().run()
    at_v.session_state["active_page"] = "Operations & System Health"
    at_v.run()
    assert not at_v.exception
    bak_btns = [b for b in at_v.button if b.key == "ops_create_bak_btn"]
    assert bak_btns and bak_btns[0].disabled is True


def test_http_healthz_middleware_returns_json_200_and_503_on_unhealthy_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage8_env: dict,
) -> None:
    """Verify genuine ASGI /healthz and /?healthz=1 return JSON + 200 vs 503 on DB failure."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from scripts.serve import HealthCheckASGIMiddleware

    async def fallback_root(request):
        return PlainTextResponse("spa-html")

    dummy_app = Starlette(routes=[Route("/", fallback_root)])
    dummy_app.add_middleware(HealthCheckASGIMiddleware)
    client = TestClient(dummy_app)

    # Normal UI route still passes through
    r_spa = client.get("/")
    assert r_spa.status_code == 200 and r_spa.text == "spa-html"

    # Healthy database -> HTTP 200 + application/json
    for endpoint in ("/healthz", "/?healthz=1"):
        resp = client.get(endpoint)
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        data = resp.json()
        assert data["overall_status"] == "Healthy"
        assert data["http_status"] == 200
        assert data["database"]["integrity_check"] == "ok"
    assert healthcheck_main() == 0

    # Missing database -> HTTP 503 + Critical status (and CLI exit code 1)
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(tmp_path / "missing.db"))
    resp_missing = client.get("/?healthz=1")
    assert resp_missing.status_code == 503
    assert resp_missing.json()["overall_status"] == "Critical"
    assert healthcheck_main() == 1

    # Corrupted database -> HTTP 503 + Critical status (and CLI exit code 1)
    corrupt_db = tmp_path / "corrupt_live.db"
    corrupt_db.write_bytes(b"corrupted binary header bytes")
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(corrupt_db))
    resp_corrupt = client.get("/healthz")
    assert resp_corrupt.status_code == 503
    assert resp_corrupt.json()["overall_status"] == "Critical"
    assert healthcheck_main() == 1


def test_wal_backup_and_restore_with_active_connections_and_wal_shm_safety(
    stage8_env: dict,
) -> None:
    """Verify backup and restore safety while WAL mode is active and another connection is open."""
    db_file = stage8_env["db_file"]
    uploads_dir = stage8_env["uploads_dir"]
    backups_dir = stage8_env["backups_dir"]
    users = stage8_env["users"]

    # Keep an active WAL-mode connection open across backup and restore
    active_reader = get_connection(db_file)
    try:
        jmode = str(active_reader.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        assert jmode == "wal"

        # Checkpoint baseline before taking v1
        ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / "suppliers.csv",
            logical_name="Suppliers",
            is_demo_data=True,
            uploaded_by=users["analyst"],
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
        assert int(active_reader.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]) == 1

        # Create WAL-safe backup while active_reader connection remains open
        bak = create_database_backup(
            actor_user_id=users["admin"],
            notes="WAL active connection baseline",
            db_path=db_file,
            backups_dir=backups_dir,
        )
        assert bak["integrity_status"] == "Verified"

        # Mutate DB (v2 upload) -> generates active WAL frames & -wal/-shm sidecars
        ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / "suppliers_v2.csv",
            logical_name="Suppliers",
            confirm_new_version=True,
            is_demo_data=True,
            uploaded_by=users["analyst"],
            db_path=db_file,
            uploads_dir=uploads_dir,
        )
        assert Path(f"{db_file}-wal").exists() or Path(f"{db_file}-shm").exists()
        assert int(active_reader.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]) == 2

        # Restore while active_reader is still open (idle read state)
        restore_res = restore_database_backup(
            backup_id=bak["backup_id"],
            confirmation_phrase=f"RESTORE {bak['backup_filename']}",
            actor_user_id=users["admin"],
            db_path=db_file,
            backups_dir=backups_dir,
        )
        assert restore_res["post_integrity_check"] == "ok"
        assert restore_res["post_foreign_key_violations"] == 0
        assert (backups_dir / restore_res["safety_snapshot"]).exists()

        # Verify active connection sees restored point-in-time state cleanly & PRAGMAs pass
        assert int(active_reader.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]) == 1
        assert active_reader.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
        assert active_reader.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        active_reader.close()
