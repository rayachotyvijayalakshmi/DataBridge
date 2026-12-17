"""Stage 0 database schema, initialization, credential security, and constraint tests."""

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path

import pytest

from core.exceptions import ConfigurationError
from core.security import (
    has_permission,
    hash_password,
    sanitize_filename,
    validate_password_strength,
    verify_password,
)
from db.connection import get_connection, transaction
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from scripts.manage_users import rotate_user_password

EXPECTED_TABLES = {
    "users",
    "logical_datasets",
    "datasets",
    "dataset_columns",
    "metadata",
    "classifications",
    "data_quality_issues",
    "relationships",
    "migration_assessments",
    "recommendations",
    "audit_logs",
    "scoring_config",
}


def _generate_temp_password() -> str:
    """Generate a strong, unique ephemeral password for test execution only."""
    return f"Tmp9!{secrets.token_urlsafe(12)}aB"


@pytest.fixture
def temp_seed_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Populate initial account env vars with ephemeral test-only credentials."""
    creds: dict[str, str] = {}
    for username, _, _, _, env_var in INITIAL_ACCOUNTS:
        pw = _generate_temp_password()
        monkeypatch.setenv(env_var, pw)
        creds[username] = pw
    return creds


def test_init_database_halts_safely_when_env_vars_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.delenv(env_var, raising=False)

    db_file = tmp_path / "missing_env.db"
    with pytest.raises(ConfigurationError) as exc_info:
        init_database(db_path=db_file)

    msg = str(exc_info.value)
    assert "DATABRIDGE_ADMIN_PASSWORD" in msg
    assert "DATABRIDGE_VIEWER_PASSWORD" in msg

    conn = get_connection(db_file)
    try:
        user_count = conn.execute("SELECT count(*) FROM users").fetchone()[0]
        assert user_count == 0
    finally:
        conn.close()


def test_init_database_creates_tables_and_is_idempotent_without_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_seed_env: dict[str, str]
) -> None:
    db_file = tmp_path / "test_databridge.db"
    init_database(db_path=db_file)

    # Clear env vars and re-run to confirm idempotency on an already-initialized DB
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.delenv(env_var, raising=False)
    init_database(db_path=db_file)

    conn = get_connection(db_file)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        found_tables = {r["name"] for r in rows}
        assert EXPECTED_TABLES.issubset(found_tables)

        users = conn.execute("SELECT username, role, password_hash FROM users").fetchall()
        assert len(users) == 4
        admin_row = next(u for u in users if u["username"] == "admin")
        assert admin_row["role"] == "Admin"
        assert verify_password(temp_seed_env["admin"], admin_row["password_hash"])
        assert not verify_password(_generate_temp_password(), admin_row["password_hash"])

        weights_row = conn.execute(
            "SELECT config_value_json FROM scoring_config WHERE config_key = 'weights'"
        ).fetchone()
        weights = json.loads(weights_row["config_value_json"])
        assert pytest.approx(sum(weights.values()), rel=1e-6) == 1.0
    finally:
        conn.close()


def test_rotate_user_password_preserves_records_and_redacts_logs(
    tmp_path: Path, temp_seed_env: dict[str, str]
) -> None:
    db_file = tmp_path / "rotate_test.db"
    init_database(db_path=db_file)

    conn = get_connection(db_file)
    try:
        before = conn.execute(
            "SELECT user_id, role, created_at, password_hash FROM users WHERE username = 'admin'"
        ).fetchone()
    finally:
        conn.close()

    new_secret = _generate_temp_password()
    rotate_user_password("admin", new_secret, db_path=db_file)

    conn = get_connection(db_file)
    try:
        after = conn.execute(
            "SELECT user_id, role, created_at, password_hash FROM users WHERE username = 'admin'"
        ).fetchone()
        assert after["user_id"] == before["user_id"]
        assert after["role"] == before["role"]
        assert after["created_at"] == before["created_at"]
        assert after["password_hash"] != before["password_hash"]
        assert verify_password(new_secret, after["password_hash"])
        assert not verify_password(temp_seed_env["admin"], after["password_hash"])

        audit_rows = conn.execute(
            "SELECT action_type, summary FROM audit_logs WHERE action_type = 'ROTATE_PASSWORD'"
        ).fetchall()
        assert len(audit_rows) == 1
        assert new_secret not in audit_rows[0]["summary"]
        assert "pbkdf2_sha256" not in audit_rows[0]["summary"]
    finally:
        conn.close()


def test_foreign_key_enforcement_and_version_constraints(
    tmp_path: Path, temp_seed_env: dict[str, str]
) -> None:
    db_file = tmp_path / "fk_test.db"
    init_database(db_path=db_file)

    with pytest.raises(sqlite3.IntegrityError):
        with transaction(db_file) as conn:
            conn.execute(
                """
                INSERT INTO datasets (
                    logical_dataset_id, version_number, original_filename, stored_filepath,
                    file_extension, file_size_bytes, file_hash_sha256, row_count, column_count, uploaded_at
                ) VALUES (9999, 1, 'bad.csv', 'data/raw_uploads/bad.csv', '.csv', 10, 'abc', 1, 1, '2026-01-01T00:00:00Z')
                """
            )


def test_empty_dataset_and_not_assessed_referential_constraints(
    tmp_path: Path, temp_seed_env: dict[str, str]
) -> None:
    db_file = tmp_path / "assessment_test.db"
    init_database(db_path=db_file)

    with transaction(db_file) as conn:
        conn.execute(
            "INSERT INTO logical_datasets (dataset_code, logical_name, created_at) VALUES ('DS-0001', 'EmptyTest', '2026-01-01T00:00:00Z')"
        )
        lid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO datasets (
                logical_dataset_id, version_number, original_filename, stored_filepath,
                file_extension, file_size_bytes, file_hash_sha256, row_count, column_count,
                business_key_columns_json, uploaded_at
            ) VALUES (?, 1, 'empty.csv', 'data/raw_uploads/empty.csv', '.csv', 0, 'hash0', 0, 2, '["id"]', '2026-01-01T00:00:00Z')
            """,
            (lid,),
        )
        did = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

        conn.execute(
            """
            INSERT INTO migration_assessments (
                dataset_id, completeness_score, uniqueness_score, validity_score,
                consistency_score, referential_score, overall_readiness_score,
                readiness_tier, evidence_json, weights_snapshot_json, recommended_actions, assessed_at
            ) VALUES (?, NULL, NULL, NULL, NULL, NULL, NULL, 'Cannot Assess - No Records', '{}', '{}', 'Upload non-empty data', '2026-01-01T00:00:00Z')
            """,
            (did,),
        )
        row = conn.execute(
            "SELECT readiness_tier, overall_readiness_score, referential_score FROM migration_assessments WHERE dataset_id = ?",
            (did,),
        ).fetchone()
        assert row["readiness_tier"] == "Cannot Assess - No Records"
        assert row["overall_readiness_score"] is None
        assert row["referential_score"] is None


def test_password_policy_salting_and_security_helpers() -> None:
    sample = _generate_temp_password()
    h1 = hash_password(sample)
    h2 = hash_password(sample)
    assert h1.startswith("pbkdf2_sha256$")
    assert h1 != h2  # Unique random salts
    assert verify_password(sample, h1)
    assert verify_password(sample, h2)

    with pytest.raises(ValueError):
        validate_password_strength("short1A", "test")
    with pytest.raises(ValueError):
        validate_password_strength("alllowercasepassword123", "test")

    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("Suppliers v1 (final).xlsx") == "Suppliers_v1__final_.xlsx"
    assert has_permission("Admin", "manage_settings")
    assert has_permission("Data Steward", "approve_governance")
    assert not has_permission("Viewer", "upload")


def test_init_database_honors_env_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_seed_env: dict[str, str]) -> None:
    custom_db = tmp_path / "env_custom.db"
    custom_up = tmp_path / "env_uploads"
    custom_logs = tmp_path / "env_logs"
    custom_backups = tmp_path / "env_backups"
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(custom_db))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(custom_up))
    monkeypatch.setenv("DATABRIDGE_LOGS_DIR", str(custom_logs))
    monkeypatch.setenv("DATABRIDGE_BACKUPS_DIR", str(custom_backups))

    resolved = init_database()
    assert resolved == custom_db
    assert custom_db.exists()
    assert custom_up.exists()
    assert custom_logs.exists()
    assert custom_backups.exists()


def test_env_path_resolution_local_and_render_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    from core.config import (
        BASE_DIR,
        DATA_DIR,
        RENDER_DATA_DIR,
        SAMPLE_DATASETS_DIR,
        get_backups_dir,
        get_db_path,
        get_logs_dir,
        get_uploads_dir,
    )

    for var in (
        "DATABRIDGE_DB_PATH",
        "DATABRIDGE_UPLOADS_DIR",
        "DATABRIDGE_LOGS_DIR",
        "DATABRIDGE_BACKUPS_DIR",
        "DATABRIDGE_STORAGE_ROOT",
        "RENDER",
        "RENDER_SERVICE_ID",
    ):
        monkeypatch.delenv(var, raising=False)

    # Local Windows development defaults
    assert get_db_path() == DATA_DIR / "databridge.db"
    assert get_uploads_dir() == DATA_DIR / "raw_uploads"
    assert get_logs_dir() == BASE_DIR / "logs"
    assert get_backups_dir() == DATA_DIR / "backups"
    assert SAMPLE_DATASETS_DIR == DATA_DIR / "sample_datasets"

    # Render runtime defaults (/var/data persistent disk, while sample datasets remain in repo)
    monkeypatch.setenv("RENDER", "true")
    assert get_db_path() == RENDER_DATA_DIR / "databridge.db"
    assert get_uploads_dir() == RENDER_DATA_DIR / "raw_uploads"
    assert get_logs_dir() == RENDER_DATA_DIR / "logs"
    assert get_backups_dir() == RENDER_DATA_DIR / "backups"
    assert SAMPLE_DATASETS_DIR == DATA_DIR / "sample_datasets"


def test_render_style_env_paths_end_to_end_and_idempotent_reinit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_seed_env: dict[str, str]
) -> None:
    from core.settings import load_runtime_settings
    from db.connection import get_connection
    from services.backup_service import create_database_backup
    from services.dataset_service import ingest_uploaded_bytes, list_active_datasets

    persistent_root = tmp_path / "var_data"
    db_file = persistent_root / "databridge.db"
    uploads_dir = persistent_root / "raw_uploads"
    logs_dir = persistent_root / "logs"
    backups_dir = persistent_root / "backups"

    monkeypatch.setenv("DATABRIDGE_ENV", "production")
    monkeypatch.setenv("DATABRIDGE_DB_PATH", str(db_file))
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(uploads_dir))
    monkeypatch.setenv("DATABRIDGE_LOGS_DIR", str(logs_dir))
    monkeypatch.setenv("DATABRIDGE_BACKUPS_DIR", str(backups_dir))

    # First boot initialization with empty persistent disk
    init_database()
    cfg = load_runtime_settings(strict_production=True)
    assert cfg.db_path == db_file
    assert cfg.uploads_dir == uploads_dir
    assert cfg.logs_dir == logs_dir
    assert cfg.backups_dir == backups_dir

    # Connections, dataset uploads, and backups resolve configured env paths automatically
    conn = get_connection()
    try:
        admin_id = int(conn.execute("SELECT user_id FROM users WHERE username = 'admin'").fetchone()["user_id"])
    finally:
        conn.close()

    res = ingest_uploaded_bytes(
        "render_vendors.csv",
        b"supplier_id,supplier_name\nSUP-1,Alpine Cocoa\n",
        logical_name="Render Vendors",
        uploaded_by=admin_id,
    )
    assert res.stored_filepath.parent == uploads_dir

    backup = create_database_backup(actor_user_id=admin_id)
    assert Path(backup["backup_filepath"]).parent == backups_dir

    # Subsequent restart/redeploy without password env vars preserves users and datasets cleanly
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.delenv(env_var, raising=False)

    init_database()
    active = list_active_datasets()
    assert len(active) == 1 and active[0]["logical_name"] == "Render Vendors"


def test_core_config_api_backward_compatibility_and_dynamic_ingestion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import core.config as cfg_mod
    from engines.ingestion import save_uploaded_bytes

    expected_exports = {
        "DATA_DIR",
        "DB_PATH",
        "RAW_UPLOADS_DIR",
        "LOGS_DIR",
        "BACKUPS_DIR",
        "SAMPLE_DATASETS_DIR",
        "get_storage_root",
        "get_db_path",
        "get_uploads_dir",
        "get_logs_dir",
        "get_backups_dir",
    }
    assert expected_exports <= set(cfg_mod.__all__)
    for sym in expected_exports:
        assert hasattr(cfg_mod, sym)

    # Backward-compatible module constants are Path instances
    assert isinstance(cfg_mod.DATA_DIR, Path)
    assert isinstance(cfg_mod.DB_PATH, Path)
    assert isinstance(cfg_mod.RAW_UPLOADS_DIR, Path)

    # Dynamic upload path resolution works even for engines.ingestion after env changes
    custom_uploads = tmp_path / "dyn_uploads"
    monkeypatch.setenv("DATABRIDGE_UPLOADS_DIR", str(custom_uploads))
    saved_path = save_uploaded_bytes("check.csv", b"a,b\n1,2\n")
    assert saved_path.parent == custom_uploads
    assert saved_path.exists()

