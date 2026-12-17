"""Controlled operational automation and extensible system alerting service."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.logging_setup import get_logger
from core.security import has_permission
from core.settings import load_runtime_settings
from db import repositories as repo
from db.connection import get_connection, transaction
from db.migrations import apply_migrations
from services.backup_service import create_database_backup
from services.monitoring_service import collect_system_health

logger = get_logger(__name__)

OPERATIONAL_TASKS: tuple[str, ...] = ("database_backup", "health_check", "storage_audit")
ALERT_CATEGORIES: tuple[str, ...] = (
    "Backup",
    "Database Integrity",
    "Application Error",
    "Storage",
    "Scheduled Task",
    "Configuration",
)
ALERT_SEVERITIES: tuple[str, ...] = ("Critical", "Warning", "Info")


class ExternalAlertDispatcher(Protocol):
    """Extension hook for external alert channels (disabled unless explicitly configured)."""

    def dispatch(self, alert: dict[str, Any]) -> bool:
        ...


class NoOpAlertDispatcher:
    """Default safe external dispatcher keeping external API integrations disabled."""

    def dispatch(self, alert: dict[str, Any]) -> bool:
        return False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _authorize_admin(conn: sqlite3.Connection, actor_user_id: int | None, *, allow_system: bool = False) -> dict[str, Any] | None:
    if actor_user_id is None:
        if allow_system:
            return None
        raise AuthorizationError("Administrator authentication is required for operational automation.")
    user = repo.get_user_by_id(conn, actor_user_id)
    if user is None or int(user["is_active"]) != 1:
        raise AuthorizationError("Active authenticated user account is required.")
    if not has_permission(user["role"], "manage_settings"):
        raise AuthorizationError(f"Role '{user['role']}' is not authorized to perform operational controls.")
    return user


def emit_alert(
    *,
    alert_category: str,
    severity: str,
    title: str,
    message: str,
    source_component: str,
    db_path: Path | None = None,
    dispatcher: ExternalAlertDispatcher | None = None,
) -> dict[str, Any]:
    """Record an internal system alert and dispatch externally only when explicitly enabled."""
    if alert_category not in ALERT_CATEGORIES:
        raise ValidationError(f"Invalid alert_category '{alert_category}'.")
    if severity not in ALERT_SEVERITIES:
        raise ValidationError(f"Invalid alert severity '{severity}'.")

    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        apply_migrations(conn)
        aid = repo.insert_system_alert(
            conn,
            alert_category=alert_category,
            severity=severity,
            title=title.strip(),
            message=message.strip(),
            source_component=source_component.strip(),
            created_at=now,
        )
        rows = repo.list_system_alerts(conn, limit=50)
        created = next(r for r in rows if int(r["alert_id"]) == aid)

    if cfg.external_alerts_enabled and dispatcher is not None:
        try:
            dispatcher.dispatch(created)
        except Exception as exc:
            logger.error("External alert dispatcher error: %s", exc)
    else:
        _ = NoOpAlertDispatcher().dispatch(created)

    return created


def list_alerts(
    *,
    status: str | None = None,
    db_path: Path | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    cfg = load_runtime_settings(strict_production=False)
    conn = get_connection(db_path or cfg.db_path)
    try:
        apply_migrations(conn)
        return repo.list_system_alerts(conn, status=status, limit=limit)
    finally:
        conn.close()


def update_alert_status(
    alert_id: int,
    *,
    new_status: str,
    actor_user_id: int,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Acknowledge or resolve an active system alert (Admin only)."""
    if new_status not in ("Acknowledged", "Resolved"):
        raise ValidationError(f"Invalid alert status transition '{new_status}'.")
    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    now = _utc_now_iso()

    with transaction(target_db) as conn:
        apply_migrations(conn)
        actor = _authorize_admin(conn, actor_user_id, allow_system=False)
        assert actor is not None
        updated = repo.update_system_alert_status(
            conn,
            alert_id=alert_id,
            new_status=new_status,
            acknowledged_by=int(actor["user_id"]),
            acknowledged_at=now,
        )
        if updated is None:
            raise NotFoundError(f"System alert ID {alert_id} not found.")
        repo.insert_audit_log(
            conn,
            user_id=actor["user_id"],
            action_type="UPDATE_SYSTEM_ALERT",
            entity_type="system_alert",
            entity_id=str(alert_id),
            summary=f"Marked alert_id={alert_id} as '{new_status}'",
            created_at=now,
        )
        return updated


def run_operational_task(
    task_name: str,
    *,
    actor_user_id: int | None = None,
    trigger_type: str = "Manual",
    schedule_key: str | None = None,
    schedule_window_minutes: int = 60,
    allow_system_scheduler: bool = False,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    backups_dir: Path | None = None,
    logs_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute a controlled operational task with duplicate-scheduler protection."""
    if task_name not in OPERATIONAL_TASKS:
        raise ValidationError(f"Unsupported operational task '{task_name}'.")
    if trigger_type not in ("Manual", "Scheduled"):
        raise ValidationError(f"Invalid trigger_type '{trigger_type}'.")

    cfg = load_runtime_settings(strict_production=False)
    target_db = db_path or cfg.db_path
    started_dt = _utc_now()
    started_iso = started_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    t0 = time.monotonic()

    with transaction(target_db) as conn:
        apply_migrations(conn)
        actor = _authorize_admin(conn, actor_user_id, allow_system=(trigger_type == "Scheduled" and allow_system_scheduler))
        actor_id = int(actor["user_id"]) if actor else None

        if trigger_type == "Scheduled":
            window_start = (started_dt - timedelta(minutes=schedule_window_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
            existing = repo.find_recent_scheduled_task_run(
                conn,
                task_name=task_name,
                schedule_key=schedule_key,
                window_start_iso=window_start,
            )
            if existing is not None:
                skip_id = repo.insert_operational_task_run(
                    conn,
                    task_name=task_name,
                    schedule_key=schedule_key,
                    trigger_type=trigger_type,
                    status="Skipped - Duplicate",
                    started_at=started_iso,
                    finished_at=started_iso,
                    duration_ms=0,
                    summary=f"Skipped duplicate scheduled run (matched task_run_id={existing['task_run_id']}).",
                    error_message=None,
                    actor_user_id=actor_id,
                )
                return {
                    "task_run_id": skip_id,
                    "task_name": task_name,
                    "trigger_type": trigger_type,
                    "status": "Skipped - Duplicate",
                    "summary": f"Duplicate scheduled run prevented (previous task_run_id={existing['task_run_id']}).",
                }

        run_id = repo.insert_operational_task_run(
            conn,
            task_name=task_name,
            schedule_key=schedule_key,
            trigger_type=trigger_type,
            status="Running",
            started_at=started_iso,
            finished_at=None,
            duration_ms=0,
            summary=f"Started '{task_name}' ({trigger_type})",
            error_message=None,
            actor_user_id=actor_id,
        )

    try:
        result_payload: dict[str, Any]
        if task_name == "database_backup":
            b_rec = create_database_backup(
                actor_user_id=actor_id,
                trigger_type=trigger_type,
                notes=f"Executed via operational task_run_id={run_id}",
                db_path=target_db,
                backups_dir=backups_dir,
                allow_system=(actor_id is None),
            )
            summary_txt = f"Created verified backup '{b_rec['backup_filename']}' ({b_rec['file_size_bytes']} bytes)."
            result_payload = {"backup": b_rec}
        else:
            health = collect_system_health(
                db_path=target_db,
                uploads_dir=uploads_dir,
                backups_dir=backups_dir,
                logs_dir=logs_dir,
            )
            overall = health["overall_status"]
            if task_name == "storage_audit":
                sm = health["storage_metrics"]
                summary_txt = (
                    f"Storage audit: {sm['free_disk_mb']} MB free; "
                    f"uploads={sm['uploads_bytes']} B, backups={sm['backups_bytes']} B, logs={sm['logs_bytes']} B."
                )
                if health["components"][1]["status"] in ("Warning", "Critical"):
                    emit_alert(
                        alert_category="Storage",
                        severity="Critical" if health["components"][1]["status"] == "Critical" else "Warning",
                        title="Storage Threshold Alert",
                        message=health["components"][1]["detail"],
                        source_component="services.operations_service",
                        db_path=target_db,
                    )
            else:
                summary_txt = f"Health check completed: overall_status='{overall}'."
                if health["components"][0]["status"] == "Critical":
                    emit_alert(
                        alert_category="Database Integrity",
                        severity="Critical",
                        title="Database Integrity Failure Detected",
                        message=health["components"][0]["detail"],
                        source_component="services.operations_service",
                        db_path=target_db,
                    )
            result_payload = {"health": health}

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        finished_iso = _utc_now_iso()
        with transaction(target_db) as write_conn:
            repo.update_operational_task_run(
                write_conn,
                task_run_id=run_id,
                status="Succeeded",
                finished_at=finished_iso,
                duration_ms=elapsed_ms,
                summary=summary_txt,
                error_message=None,
            )
            repo.insert_audit_log(
                write_conn,
                user_id=actor_id,
                action_type="RUN_OPERATIONAL_TASK",
                entity_type="operational_task",
                entity_id=str(run_id),
                summary=f"Completed '{task_name}' ({trigger_type}): {summary_txt}",
                created_at=finished_iso,
            )

        return {
            "task_run_id": run_id,
            "task_name": task_name,
            "trigger_type": trigger_type,
            "status": "Succeeded",
            "summary": summary_txt,
            "duration_ms": elapsed_ms,
            "details": result_payload,
        }
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        finished_iso = _utc_now_iso()
        with transaction(target_db) as err_conn:
            repo.update_operational_task_run(
                err_conn,
                task_run_id=run_id,
                status="Failed",
                finished_at=finished_iso,
                duration_ms=elapsed_ms,
                summary=f"Operational task '{task_name}' failed.",
                error_message=str(exc),
            )
            repo.insert_system_alert(
                err_conn,
                alert_category="Scheduled Task" if trigger_type == "Scheduled" else "Application Error",
                severity="Critical",
                title=f"Operational Task '{task_name}' Failed",
                message=str(exc),
                source_component="services.operations_service",
                created_at=finished_iso,
            )
        logger.error("Operational task '%s' failed: %s", task_name, exc)
        raise


def list_operational_task_history(*, db_path: Path | None = None, limit: int = 50) -> list[dict[str, Any]]:
    cfg = load_runtime_settings(strict_production=False)
    conn = get_connection(db_path or cfg.db_path)
    try:
        apply_migrations(conn)
        return repo.list_operational_task_runs(conn, limit=limit)
    finally:
        conn.close()
