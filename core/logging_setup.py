"""Privacy-safe structured rotating file logging with secret redaction for DataBridge."""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from core.config import LOGS_DIR

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(pbkdf2_sha256\$)[^\s'\"\\]+", re.IGNORECASE), r"\1[REDACTED]"),
    (
        re.compile(
            r"((?:password|passwd|pwd|secret|api_key|apikey|token|webhook_url)\s*[=:]\s*)(['\"]?)[^'\"\s,;]+\2",
            re.IGNORECASE,
        ),
        r"\1\2[REDACTED]\2",
    ),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(DATABRIDGE_[A-Z0-9_]*PASSWORD\s*[=:]\s*)[^\s,;]+", re.IGNORECASE), r"\1[REDACTED]"),
)


def redact_sensitive_text(text: str) -> str:
    """Scrub passwords, hashes, tokens, and secrets before writing logs or error output."""
    cleaned = text
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


class SecretRedactingFilter(logging.Filter):
    """Logging filter that guarantees secrets and credential hashes are scrubbed."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        scrubbed = redact_sensitive_text(msg)
        if scrubbed != msg:
            record.msg = scrubbed
            record.args = ()
        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)
        return True


def _resolve_log_level() -> int:
    raw = (os.environ.get("DATABRIDGE_LOG_LEVEL") or "INFO").strip().upper()
    return getattr(logging, raw, logging.INFO)


def get_logger(name: str, log_dir: Path | None = None) -> logging.Logger:
    """Return a configured logger writing structured operational and error logs cleanly.

    Args:
        name: Module or logger name.
        log_dir: Optional override directory for log files.
    """
    target_dir = Path(log_dir or os.environ.get("DATABRIDGE_LOGS_DIR") or LOGS_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    level = _resolve_log_level()
    logger.setLevel(level)

    try:
        max_bytes = int(os.environ.get("DATABRIDGE_LOG_MAX_BYTES") or (2 * 1024 * 1024))
    except ValueError:
        max_bytes = 2 * 1024 * 1024
    try:
        backup_count = int(os.environ.get("DATABRIDGE_LOG_BACKUP_COUNT") or 5)
    except ValueError:
        backup_count = 5

    env_name = (os.environ.get("DATABRIDGE_ENV") or "development").strip().lower()
    formatter = logging.Formatter(
        fmt=f"%(asctime)s | %(levelname)s | env={env_name} | %(name)s | %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )
    redactor = SecretRedactingFilter()

    app_handler = RotatingFileHandler(
        target_dir / "databridge.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    app_handler.setLevel(level)
    app_handler.setFormatter(formatter)
    app_handler.addFilter(redactor)
    logger.addHandler(app_handler)

    # Separate ERROR+ stream for administrative diagnostics (distinct from business audit logs)
    err_handler = RotatingFileHandler(
        target_dir / "databridge_errors.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    err_handler.setLevel(logging.ERROR)
    err_handler.setFormatter(formatter)
    err_handler.addFilter(redactor)
    logger.addHandler(err_handler)

    return logger


def safe_user_error_message(exc: Exception, *, fallback: str = "An unexpected operational error occurred.") -> str:
    """Return safe user-facing error text without exposing internal stack traces or secrets."""
    from core.exceptions import DataBridgeError

    if isinstance(exc, DataBridgeError):
        return redact_sensitive_text(str(exc))
    return fallback


def read_recent_error_entries(
    log_dir: Path | None = None,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Read recent redacted entries from databridge_errors.log for authorized admins."""
    target_dir = Path(log_dir or os.environ.get("DATABRIDGE_LOGS_DIR") or LOGS_DIR)
    err_file = target_dir / "databridge_errors.log"
    if not err_file.exists():
        return []
    lines = err_file.read_text(encoding="utf-8", errors="replace").splitlines()
    recent = [redact_sensitive_text(ln) for ln in lines[-limit:] if ln.strip()]
    parsed: list[dict[str, Any]] = []
    for ln in reversed(recent):
        parts = [p.strip() for p in ln.split("|", 4)]
        if len(parts) >= 5:
            parsed.append(
                {
                    "timestamp": parts[0],
                    "level": parts[1],
                    "env": parts[2].replace("env=", ""),
                    "logger": parts[3],
                    "message": parts[4],
                }
            )
        else:
            parsed.append(
                {
                    "timestamp": "-",
                    "level": "ERROR",
                    "env": "-",
                    "logger": "runtime",
                    "message": ln,
                }
            )
    return parsed
