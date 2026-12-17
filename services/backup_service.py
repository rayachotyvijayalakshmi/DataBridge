"""WAL-safe SQLite database backup, integrity verification, and confirmed restore service."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import DATA_DIR, DB_PATH
from core.exceptions import AuthorizationError, DatabaseError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from core.settings import load_runtime_settings
from db import repositories as repo
from db.connection import get_connection, transaction
from db.migrations import apply_migrations

logger = get_logger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")


def _compute_file_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _authorize_admin(conn: sqlite3.Connection, actor_user_id: int | None, *, allow_system: bool = False) -> dict[str, Any] | None:
    if actor_user_id is None:
        if allow_system:
            return None
        raise AuthorizationError("Administrator authentication is required for backup/recovery operations.")
    user = repo.get_user_by_id(conn, actor_user_id)
    if user is None or int(user["is_active"]) != 1:
        raise AuthorizationError("Active authenticated user account is required.")
    if not has_permission(user["role"], "manage_settings"):
        raise AuthorizationError(f"Role '{user['role']}' is not authorized to manage database backups or restores.")
    return user


def validate_sqlite_backup_file(
    backup_path: Path,
    *,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate existence, optional SHA-256 checksum, SQLite integrity_check, and foreign_key_check."""
    if not backup_path.exists() or not backup_path.is_file():
        raise NotFoundError(f"Backup file not found: {backup_path.name}")
    if backup_path.stat().st_size == 0:
        raise ValidationError(f"Backup file '{backup_path.name}' is empty (0 bytes).")

    actual_hash = _compute_file_sha256(backup_path)
    if expected_sha256 and actual_hash != expected_sha256:
        raise ValidationError(
            f"Backup checksum mismatch for '{backup_path.name}'; file may have been corrupted or altered."
        )

    conn = sqlite3.connect(str(backup_path), timeout=10.0)
    try:
        integrity_row = conn.execute("PRAGMA integrity_check;").fetchone()
        integrity_msg = str(integrity_row[0]) if integrity_row else "unknown"
        if integrity_msg.lower() != "ok":
            raise DatabaseError(f"Backup failed PRAGMA integrity_check: {integrity_msg}")

        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            raise DatabaseError(
                f"Backup failed PRAGMA foreign_key_check ({len(fk_violations)} violation(s))."
            )
        table_count = int(
            conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0]
        )
    except sqlite3.DatabaseError as exc:
        raise DatabaseError(f"Backup '{backup_path.name}' is not a valid SQLite database: {exc}") from exc
    finally:
        conn.close()

    return {
        "valid": True,
        "sha256_hash": actual_hash,
        "file_size_bytes": int(backup_path.stat().st_size),
        "integrity_check": "ok",
        "foreign_key_violations": 0,
        "table_count": table_count,
    }


def create_database_backup(
    *,
    actor_user_id: int | None,
    trigger_type: str = "Manual",
    notes: str | None = None,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
    allow_system: bool = False,
) -> dict[str, Any]:
    """Create a timestamped WAL-safe SQLite backup, verify integrity, and record history."""
    if trigger_type not in ("Manual", "Scheduled", "Pre-Restore Safety Snapshot"):
        raise ValidationError(f"Invalid backup trigger_type '{trigger_type}'.")

    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    target_dir = backups_dir or (DATA_DIR / "backups" if db_path is not None and backups_dir is None else cfg.backups_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        apply_migrations(conn)
        actor = _authorize_admin(conn, actor_user_id, allow_system=allow_system)
        actor_id = int(actor["user_id"]) if actor else None
    finally:
        conn.close()

    stem = target_db.stem or "databridge"
    prefix = "pre_restore_" if trigger_type == "Pre-Restore Safety Snapshot" else ""
    backup_filename = f"{prefix}{stem}_{_timestamp_slug()}.db"
    backup_path = target_dir / backup_filename

    try:
        src_conn = get_connection(target_db)
        dst_conn = sqlite3.connect(str(backup_path), timeout=15.0)
        try:
            # SQLite Online Backup API safely captures consistent WAL-mode snapshots
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()

        validation = validate_sqlite_backup_file(backup_path)
        with transaction(target_db) as write_conn:
            backup_id = repo.insert_backup_record(
                write_conn,
                backup_filename=backup_filename,
                backup_filepath=str(backup_path),
                file_size_bytes=validation["file_size_bytes"],
                sha256_hash=validation["sha256_hash"],
                integrity_status="Verified",
                source_db_path=str(target_db),
                trigger_type=trigger_type,
                status="Completed",
                notes=(notes or "").strip() or None,
                created_by=actor_id,
                created_at=now,
            )
            repo.insert_audit_log(
                write_conn,
                user_id=actor_id,
                action_type="CREATE_DATABASE_BACKUP",
                entity_type="backup",
                entity_id=str(backup_id),
                summary=f"Created verified WAL-safe backup '{backup_filename}' ({trigger_type})",
                created_at=now,
            )
            record = repo.get_backup_record_by_id(write_conn, backup_id)
        logger.info("Created verified database backup '%s' (%d bytes)", backup_filename, validation["file_size_bytes"])
        assert record is not None
        return record
    except Exception as exc:
        if backup_path.exists():
            backup_path.unlink(missing_ok=True)
        try:
            with transaction(target_db) as err_conn:
                repo.insert_backup_record(
                    err_conn,
                    backup_filename=backup_filename,
                    backup_filepath=str(backup_path),
                    file_size_bytes=0,
                    sha256_hash="",
                    integrity_status="Failed",
                    source_db_path=str(target_db),
                    trigger_type=trigger_type,
                    status="Failed",
                    notes=str(exc),
                    created_by=actor_id,
                    created_at=now,
                )
                repo.insert_system_alert(
                    err_conn,
                    alert_category="Backup",
                    severity="Critical",
                    title="Database Backup Failed",
                    message=f"Backup '{backup_filename}' failed: {exc}",
                    source_component="services.backup_service",
                    created_at=now,
                )
        except Exception:
            logger.exception("Unable to persist backup failure alert cleanly")
        logger.error("Database backup failed: %s", exc)
        raise


def restore_database_backup(
    *,
    backup_id: int | None = None,
    backup_filepath: Path | None = None,
    confirmation_phrase: str,
    actor_user_id: int,
    db_path: Path | None = None,
    backups_dir: Path | None = None,
) -> dict[str, Any]:
    """Restore active SQLite database safely after explicit confirmation and pre-restore snapshot."""
    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    target_dir = backups_dir or (DATA_DIR / "backups" if db_path is not None and backups_dir is None else cfg.backups_dir)

    conn = get_connection(target_db)
    try:
        apply_migrations(conn)
        actor = _authorize_admin(conn, actor_user_id, allow_system=False)
        assert actor is not None
        recorded = repo.get_backup_record_by_id(conn, backup_id) if backup_id is not None else None
    finally:
        conn.close()

    if backup_id is not None:
        if recorded is None:
            raise NotFoundError(f"Backup record ID {backup_id} not found.")
        src_path = Path(recorded["backup_filepath"])
        expected_hash = str(recorded["sha256_hash"]) or None
    elif backup_filepath is not None:
        src_path = backup_filepath
        expected_hash = None
    else:
        raise ValidationError("Either 'backup_id' or 'backup_filepath' must be provided to restore.")

    expected_phrase = f"RESTORE {src_path.name}"
    if (confirmation_phrase or "").strip() != expected_phrase:
        raise ValidationError(
            f"Explicit confirmation phrase mismatch. Type '{expected_phrase}' to authorize database restore."
        )

    # 1. Verify selected backup BEFORE altering active database
    val_info = validate_sqlite_backup_file(src_path, expected_sha256=expected_hash)

    # 2. Take Pre-Restore Safety Snapshot so active DB state is never lost
    safety_snap = create_database_backup(
        actor_user_id=actor_user_id,
        trigger_type="Pre-Restore Safety Snapshot",
        notes=f"Automatic pre-restore safety snapshot before restoring '{src_path.name}'",
        db_path=target_db,
        backups_dir=target_dir,
    )

    pre_conn = get_connection(target_db)
    try:
        pre_restore_backups = repo.list_backup_records(pre_conn, limit=200)
    finally:
        pre_conn.close()

    now = _utc_now_iso()
    # 3. Restore via SQLite Online Backup API (WAL-safe target replacement)
    src_conn = sqlite3.connect(str(src_path), timeout=15.0)
    dst_conn = get_connection(target_db)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
        dst_conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
    finally:
        dst_conn.close()
        src_conn.close()

    # 4. Re-apply migrations cleanly, preserve backup ledger across restore, and audit-log event
    with transaction(target_db) as post_conn:
        apply_migrations(post_conn)
        existing_names = {
            r["backup_filename"]
            for r in repo.list_backup_records(post_conn, limit=500)
        }
        for old_b in reversed(pre_restore_backups):
            if old_b["backup_filename"] not in existing_names:
                b_status = "Restored" if old_b["backup_filename"] == src_path.name else old_b["status"]
                repo.insert_backup_record(
                    post_conn,
                    backup_filename=old_b["backup_filename"],
                    backup_filepath=old_b["backup_filepath"],
                    file_size_bytes=int(old_b["file_size_bytes"]),
                    sha256_hash=old_b["sha256_hash"],
                    integrity_status=old_b["integrity_status"],
                    source_db_path=old_b["source_db_path"],
                    trigger_type=old_b["trigger_type"],
                    status=b_status,
                    notes=old_b.get("notes"),
                    created_by=old_b.get("created_by"),
                    created_at=old_b["created_at"],
                )
        post_integrity = str(post_conn.execute("PRAGMA integrity_check;").fetchone()[0])
        post_fk = post_conn.execute("PRAGMA foreign_key_check;").fetchall()
        repo.insert_audit_log(
            post_conn,
            user_id=actor["user_id"],
            action_type="RESTORE_DATABASE_BACKUP",
            entity_type="backup",
            entity_id=str(backup_id or src_path.name),
            summary=(
                f"Restored database from '{src_path.name}' "
                f"(safety_snapshot='{safety_snap['backup_filename']}', integrity='{post_integrity}')"
            ),
            created_at=now,
        )
        repo.insert_system_alert(
            post_conn,
            alert_category="Backup",
            severity="Info",
            title="Database Restored from Backup",
            message=f"Database restored cleanly from '{src_path.name}'. Pre-restore snapshot '{safety_snap['backup_filename']}' preserved.",
            source_component="services.backup_service",
            created_at=now,
        )

    logger.info("Restored database from backup '%s' (safety snapshot='%s')", src_path.name, safety_snap["backup_filename"])
    return {
        "restored_from": src_path.name,
        "safety_snapshot": safety_snap["backup_filename"],
        "post_integrity_check": post_integrity,
        "post_foreign_key_violations": len(post_fk),
        "validated_sha256": val_info["sha256_hash"],
    }


def list_backups(*, db_path: Path | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """Return recorded backup history annotated with live file existence on disk."""
    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    conn = get_connection(target_db)
    try:
        apply_migrations(conn)
        rows = repo.list_backup_records(conn, limit=limit)
    finally:
        conn.close()

    for r in rows:
        r["file_exists_on_disk"] = Path(r["backup_filepath"]).exists()
    return rows
