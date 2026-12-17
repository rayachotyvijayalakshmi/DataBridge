"""Environment-aware configuration validation and secret-safe inspection for DataBridge."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.config import (
    BASE_DIR,
    DATA_DIR,
    DB_PATH,
    LOGS_DIR,
    MAX_UPLOAD_SIZE_MB,
    RAW_UPLOADS_DIR,
)
from core.exceptions import ConfigurationError

VALID_ENVIRONMENTS: tuple[str, ...] = ("development", "testing", "production")
VALID_LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ConfigurationError(f"Invalid boolean configuration value '{raw}'.")


def _parse_int(raw: str | None, default: int, name: str, minimum: int, maximum: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError as exc:
        raise ConfigurationError(f"Configuration '{name}' must be an integer.") from exc
    if parsed < minimum or parsed > maximum:
        raise ConfigurationError(f"Configuration '{name}' must be between {minimum} and {maximum}.")
    return parsed


@dataclass(frozen=True)
class RuntimeSettings:
    """Resolved runtime configuration across development, testing, and production."""

    environment: str
    db_path: Path
    uploads_dir: Path
    backups_dir: Path
    logs_dir: Path
    log_level: str
    log_max_bytes: int
    log_backup_count: int
    max_upload_mb: int
    backup_interval_hours: int
    min_disk_free_mb: int
    session_timeout_minutes: int
    enable_demo_workspace: bool
    enable_scheduler: bool
    external_alerts_enabled: bool


def load_runtime_settings(
    *,
    strict_production: bool = False,
) -> RuntimeSettings:
    """Load and validate environment settings without ever exposing secret values."""
    env = (os.environ.get("DATABRIDGE_ENV") or "development").strip().lower()
    if env not in VALID_ENVIRONMENTS:
        raise ConfigurationError(
            f"Invalid DATABRIDGE_ENV '{env}'. Allowed values: {', '.join(VALID_ENVIRONMENTS)}."
        )

    log_level = (os.environ.get("DATABRIDGE_LOG_LEVEL") or "INFO").strip().upper()
    if log_level not in VALID_LOG_LEVELS:
        raise ConfigurationError(
            f"Invalid DATABRIDGE_LOG_LEVEL '{log_level}'. Allowed values: {', '.join(VALID_LOG_LEVELS)}."
        )

    db_path = Path(os.environ.get("DATABRIDGE_DB_PATH") or DB_PATH)
    uploads_dir = Path(os.environ.get("DATABRIDGE_UPLOADS_DIR") or RAW_UPLOADS_DIR)
    backups_dir = Path(os.environ.get("DATABRIDGE_BACKUPS_DIR") or (DATA_DIR / "backups"))
    logs_dir = Path(os.environ.get("DATABRIDGE_LOGS_DIR") or LOGS_DIR)

    max_upload_mb = _parse_int(os.environ.get("DATABRIDGE_MAX_UPLOAD_MB"), MAX_UPLOAD_SIZE_MB, "DATABRIDGE_MAX_UPLOAD_MB", 1, 500)
    log_max_bytes = _parse_int(os.environ.get("DATABRIDGE_LOG_MAX_BYTES"), 2 * 1024 * 1024, "DATABRIDGE_LOG_MAX_BYTES", 65536, 100 * 1024 * 1024)
    log_backup_count = _parse_int(os.environ.get("DATABRIDGE_LOG_BACKUP_COUNT"), 5, "DATABRIDGE_LOG_BACKUP_COUNT", 1, 30)
    backup_interval_hours = _parse_int(os.environ.get("DATABRIDGE_BACKUP_INTERVAL_HOURS"), 24, "DATABRIDGE_BACKUP_INTERVAL_HOURS", 1, 720)
    min_disk_free_mb = _parse_int(os.environ.get("DATABRIDGE_MIN_DISK_FREE_MB"), 500, "DATABRIDGE_MIN_DISK_FREE_MB", 10, 100000)
    session_timeout_minutes = _parse_int(os.environ.get("DATABRIDGE_SESSION_TIMEOUT_MINUTES"), 480, "DATABRIDGE_SESSION_TIMEOUT_MINUTES", 5, 1440)

    enable_demo = _parse_bool(os.environ.get("DATABRIDGE_ENABLE_DEMO_WORKSPACE"), default=(env != "production"))
    enable_sched = _parse_bool(os.environ.get("DATABRIDGE_ENABLE_SCHEDULER"), default=False)
    ext_alerts = _parse_bool(os.environ.get("DATABRIDGE_EXTERNAL_ALERTS_ENABLED"), default=False)

    if strict_production and env == "production":
        if log_level == "DEBUG":
            raise ConfigurationError("DATABRIDGE_LOG_LEVEL cannot be DEBUG in strict production mode.")
        if ext_alerts and not (os.environ.get("DATABRIDGE_ALERT_WEBHOOK_URL") or "").strip():
            raise ConfigurationError(
                "DATABRIDGE_EXTERNAL_ALERTS_ENABLED=true requires DATABRIDGE_ALERT_WEBHOOK_URL to be configured."
            )
        if not db_path.exists():
            raise ConfigurationError(
                f"Production database does not exist at configured DATABRIDGE_DB_PATH ({db_path.name}). "
                "Run 'python -m scripts.init_db' with initial RBAC password environment variables first."
            )

    return RuntimeSettings(
        environment=env,
        db_path=db_path,
        uploads_dir=uploads_dir,
        backups_dir=backups_dir,
        logs_dir=logs_dir,
        log_level=log_level,
        log_max_bytes=log_max_bytes,
        log_backup_count=log_backup_count,
        max_upload_mb=max_upload_mb,
        backup_interval_hours=backup_interval_hours,
        min_disk_free_mb=min_disk_free_mb,
        session_timeout_minutes=session_timeout_minutes,
        enable_demo_workspace=enable_demo,
        enable_scheduler=enable_sched,
        external_alerts_enabled=ext_alerts,
    )


def get_redacted_config_summary(settings: RuntimeSettings | None = None) -> dict[str, Any]:
    """Return non-sensitive runtime configuration summary for Operations UI and health checks."""
    cfg = settings or load_runtime_settings(strict_production=False)
    return {
        "environment": cfg.environment,
        "base_dir": str(BASE_DIR),
        "db_filename": cfg.db_path.name,
        "uploads_dir": cfg.uploads_dir.name,
        "backups_dir": cfg.backups_dir.name,
        "logs_dir": cfg.logs_dir.name,
        "log_level": cfg.log_level,
        "log_rotation": f"{cfg.log_max_bytes // 1024} KB x {cfg.log_backup_count} files",
        "max_upload_mb": cfg.max_upload_mb,
        "backup_interval_hours": cfg.backup_interval_hours,
        "min_disk_free_mb": cfg.min_disk_free_mb,
        "session_timeout_minutes": cfg.session_timeout_minutes,
        "demo_workspace_enabled": cfg.enable_demo_workspace,
        "scheduler_enabled": cfg.enable_scheduler,
        "external_alerts_enabled": cfg.external_alerts_enabled,
        "initial_password_env_vars_set": {
            var: bool((os.environ.get(var) or "").strip())
            for var in (
                "DATABRIDGE_ADMIN_PASSWORD",
                "DATABRIDGE_STEWARD_PASSWORD",
                "DATABRIDGE_ANALYST_PASSWORD",
                "DATABRIDGE_VIEWER_PASSWORD",
            )
        },
    }
