"""Operational health monitoring service (DB integrity, disk storage, backups, errors)."""

from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.logging_setup import get_logger, read_recent_error_entries
from core.settings import get_redacted_config_summary, load_runtime_settings
from db import repositories as repo
from db.connection import get_connection
from db.migrations import apply_migrations

logger = get_logger(__name__)

HEALTH_STATES: tuple[str, ...] = ("Healthy", "Warning", "Critical", "Unknown / Not Assessed")


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def collect_system_health(
    *,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    backups_dir: Path | None = None,
    logs_dir: Path | None = None,
) -> dict[str, Any]:
    """Inspect real runtime health without ever inventing monitoring metrics."""
    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    target_uploads = uploads_dir or cfg.uploads_dir
    target_backups = backups_dir or cfg.backups_dir
    target_logs = logs_dir or cfg.logs_dir

    components: list[dict[str, Any]] = []

    # 1. Database connectivity & integrity
    db_status = "Healthy"
    db_detail = "SQLite WAL connectivity and integrity verified."
    db_metrics: dict[str, Any] = {
        "exists": target_db.exists(),
        "size_bytes": target_db.stat().st_size if target_db.exists() else 0,
        "integrity_check": "Unknown",
        "foreign_key_violations": None,
        "table_count": 0,
        "dataset_count": 0,
        "user_count": 0,
    }
    backups: list[dict[str, Any]] = []
    active_alerts: list[dict[str, Any]] = []
    recent_logins: list[dict[str, Any]] = []

    if not target_db.exists():
        db_status = "Critical"
        db_detail = f"Database file '{target_db.name}' does not exist."
    else:
        try:
            conn = get_connection(target_db)
            try:
                apply_migrations(conn)
                conn.execute("SELECT 1").fetchone()
                integ = str(conn.execute("PRAGMA integrity_check;").fetchone()[0])
                fk_viols = conn.execute("PRAGMA foreign_key_check;").fetchall()
                tbl_cnt = int(conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0])
                ds_cnt = int(conn.execute("SELECT COUNT(*) FROM datasets WHERE is_current = 1").fetchone()[0])
                usr_cnt = int(conn.execute("SELECT COUNT(*) FROM users WHERE is_active = 1").fetchone()[0])

                db_metrics.update(
                    {
                        "integrity_check": integ,
                        "foreign_key_violations": len(fk_viols),
                        "table_count": tbl_cnt,
                        "dataset_count": ds_cnt,
                        "user_count": usr_cnt,
                    }
                )
                if integ.lower() != "ok" or len(fk_viols) > 0:
                    db_status = "Critical"
                    db_detail = f"integrity='{integ}', fk_violations={len(fk_viols)}"
                else:
                    backups = repo.list_backup_records(conn, limit=10)
                    active_alerts = repo.list_system_alerts(conn, status="Active", limit=50)
                    audits = repo.list_audit_logs(conn, limit=50)
                    recent_logins = [
                        a for a in audits if a["action_type"] in ("LOGIN_SUCCESS", "LOGOUT", "LOGIN_FAILED")
                    ][:10]
            finally:
                conn.close()
        except (sqlite3.DatabaseError, OSError) as exc:
            db_status = "Critical"
            db_detail = f"Database connectivity error: {exc}"
            logger.error("Health check DB failure: %s", exc)

    components.append(
        {
            "component": "Database Connectivity & Integrity",
            "status": db_status,
            "detail": db_detail,
            "metrics": db_metrics,
        }
    )

    # 2. Disk & Dataset Storage Availability
    disk_target = target_db.parent if target_db.parent.exists() else Path.cwd()
    disk = shutil.disk_usage(str(disk_target))
    free_mb = round(disk.free / (1024 * 1024), 2)
    total_gb = round(disk.total / (1024 * 1024 * 1024), 2)
    uploads_bytes = _dir_size_bytes(target_uploads)
    backups_bytes = _dir_size_bytes(target_backups)
    logs_bytes = _dir_size_bytes(target_logs)

    if free_mb < 100.0:
        storage_status = "Critical"
        storage_detail = f"Critically low disk space: {free_mb:.1f} MB free."
    elif free_mb < float(cfg.min_disk_free_mb):
        storage_status = "Warning"
        storage_detail = f"Free disk space ({free_mb:.1f} MB) below threshold ({cfg.min_disk_free_mb} MB)."
    else:
        storage_status = "Healthy"
        storage_detail = f"{free_mb:.1f} MB free of {total_gb:.1f} GB total volume."

    storage_metrics = {
        "free_disk_mb": free_mb,
        "total_disk_gb": total_gb,
        "uploads_bytes": uploads_bytes,
        "backups_bytes": backups_bytes,
        "logs_bytes": logs_bytes,
        "min_disk_free_mb": cfg.min_disk_free_mb,
    }
    components.append(
        {
            "component": "Storage & Uploaded Datasets",
            "status": storage_status,
            "detail": storage_detail,
            "metrics": storage_metrics,
        }
    )

    # 3. Backup Readiness
    verified_backups = [
        b for b in backups if b["integrity_status"] == "Verified" and b["status"] in ("Completed", "Restored")
    ]
    last_verified = verified_backups[0] if verified_backups else None
    if not backups:
        backup_status = "Unknown / Not Assessed"
        backup_detail = "No database backup recorded yet. Create an initial verified backup."
        last_backup_at = None
    elif backups[0]["status"] == "Failed":
        backup_status = "Critical"
        backup_detail = f"Latest backup attempt '{backups[0]['backup_filename']}' failed."
        last_backup_at = last_verified["created_at"] if last_verified else None
    else:
        last_backup_at = last_verified["created_at"] if last_verified else None
        dt_last = _parse_iso_utc(last_backup_at)
        if dt_last is None:
            backup_status = "Unknown / Not Assessed"
            backup_detail = "Unable to determine last backup timestamp."
        else:
            age_hours = (datetime.now(timezone.utc) - dt_last).total_seconds() / 3600.0
            if age_hours > float(cfg.backup_interval_hours) * 1.5:
                backup_status = "Warning"
                backup_detail = f"Last verified backup is {age_hours:.1f}h old (interval {cfg.backup_interval_hours}h)."
            else:
                backup_status = "Healthy"
                backup_detail = f"Last verified backup '{last_verified['backup_filename']}' ({age_hours:.1f}h ago)."

    components.append(
        {
            "component": "Database Backup Freshness",
            "status": backup_status,
            "detail": backup_detail,
            "metrics": {"last_verified_backup_at": last_backup_at, "recorded_backups": len(backups)},
        }
    )

    # 4. Application Error Stream & Alerts
    recent_errors = read_recent_error_entries(target_logs, limit=25)
    crit_alerts = sum(1 for a in active_alerts if a["severity"] == "Critical")
    warn_alerts = sum(1 for a in active_alerts if a["severity"] == "Warning")
    if crit_alerts > 0:
        alert_status = "Critical"
        alert_detail = f"{crit_alerts} active Critical alert(s), {warn_alerts} Warning alert(s)."
    elif warn_alerts > 0 or len(recent_errors) >= 10:
        alert_status = "Warning"
        alert_detail = f"{warn_alerts} active Warning alert(s); {len(recent_errors)} recent error log entry(ies)."
    else:
        alert_status = "Healthy"
        alert_detail = f"No active critical/warning alerts ({len(recent_errors)} recent error entries)."

    components.append(
        {
            "component": "Alerts & Error Monitoring",
            "status": alert_status,
            "detail": alert_detail,
            "metrics": {
                "active_critical_alerts": crit_alerts,
                "active_warning_alerts": warn_alerts,
                "recent_error_log_count": len(recent_errors),
            },
        }
    )

    # Compute overall rollup without letting Unknown mask Critical
    statuses = [c["status"] for c in components]
    if "Critical" in statuses:
        overall_status = "Critical"
    elif "Warning" in statuses:
        overall_status = "Warning"
    elif all(s in ("Healthy", "Unknown / Not Assessed") for s in statuses) and any(s == "Healthy" for s in statuses):
        overall_status = "Healthy"
    else:
        overall_status = "Unknown / Not Assessed"

    return {
        "overall_status": overall_status,
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "components": components,
        "database_metrics": db_metrics,
        "storage_metrics": storage_metrics,
        "last_verified_backup": last_verified,
        "active_alerts_count": len(active_alerts),
        "recent_errors_count": len(recent_errors),
        "recent_auth_events": recent_logins,
        "config_summary": get_redacted_config_summary(cfg),
    }


def evaluate_http_health_payload(
    *,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    backups_dir: Path | None = None,
    logs_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Evaluate machine-readable health JSON payload and HTTP status code (200 vs 503).

    Returns HTTP 503 whenever configuration fails, database connectivity/integrity fails,
    or overall_status is 'Critical' so unhealthy conditions never appear healthy.
    """
    try:
        cfg = load_runtime_settings(strict_production=False)
        health = collect_system_health(
            db_path=db_path or cfg.db_path,
            uploads_dir=uploads_dir or cfg.uploads_dir,
            backups_dir=backups_dir or cfg.backups_dir,
            logs_dir=logs_dir or cfg.logs_dir,
        )
    except Exception as exc:
        return 503, {
            "status": "Critical",
            "overall_status": "Critical",
            "http_status": 503,
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "error": str(exc),
            "components": [],
        }

    overall = str(health["overall_status"])
    http_status = 503 if overall == "Critical" else 200
    return http_status, {
        "status": overall,
        "overall_status": overall,
        "http_status": http_status,
        "checked_at": health["checked_at"],
        "environment": health["config_summary"]["environment"],
        "database": {
            "status": health["components"][0]["status"],
            "integrity_check": health["database_metrics"]["integrity_check"],
            "foreign_key_violations": health["database_metrics"]["foreign_key_violations"],
        },
        "components": [
            {"component": c["component"], "status": c["status"], "detail": c["detail"]}
            for c in health["components"]
        ],
    }
