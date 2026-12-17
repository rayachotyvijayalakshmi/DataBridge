"""Initialize the DataBridge SQLite database, default config, and initial accounts."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from core.config import (
    DEFAULT_MANDATORY_METADATA_FIELDS,
    DEFAULT_SCORING_THRESHOLDS,
    DEFAULT_SCORING_WEIGHTS,
    SAMPLE_DATASETS_DIR,
    SCHEMA_PATH,
    get_backups_dir,
    get_db_path,
    get_logs_dir,
    get_uploads_dir,
)
from core.exceptions import ConfigurationError
from core.logging_setup import get_logger
from core.security import MIN_PASSWORD_LENGTH, hash_password, validate_password_strength
from db.connection import transaction
from db.migrations import apply_migrations
from engines.quality import DEFAULT_QUALITY_RULES

logger = get_logger(__name__)

# Environment variable mapping for initial RBAC account creation (zero hardcoded passwords)
INITIAL_ACCOUNTS: tuple[tuple[str, str, str, str, str], ...] = (
    ("admin", "Elena Vance (Admin)", "Admin", "Enterprise Data Governance", "DATABRIDGE_ADMIN_PASSWORD"),
    ("steward", "Marcus Chen (Data Steward)", "Data Steward", "Master Data Management", "DATABRIDGE_STEWARD_PASSWORD"),
    ("analyst", "Priya Patel (MDM Analyst)", "MDM Analyst", "Supply Chain Analytics", "DATABRIDGE_ANALYST_PASSWORD"),
    ("viewer", "Liam O'Connor (Viewer)", "Viewer", "Business Operations", "DATABRIDGE_VIEWER_PASSWORD"),
)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _missing_env_instructions(missing_vars: list[str]) -> str:
    """Build clear setup instructions without exposing or suggesting predictable passwords."""
    var_list = ", ".join(missing_vars)
    ps_examples = "\n".join(f'  $env:{var} = "<strong-unique-password>"' for var in missing_vars)
    return (
        f"Cannot create missing initial RBAC account(s); required environment variable(s) not set: {var_list}.\n"
        f"Password requirements: minimum {MIN_PASSWORD_LENGTH} characters with uppercase, lowercase, and digit(s).\n"
        "Set the environment variable(s) in your shell before running initialization, for example in PowerShell:\n"
        f"{ps_examples}\n"
        "Then re-run: python -m scripts.init_db\n"
        "To rotate passwords for already-created accounts safely, run: python -m scripts.manage_users --rotate-interactive"
    )


def init_database(db_path: Path | None = None, schema_path: Path | None = None) -> Path:
    """Create database schema and seed config and missing initial RBAC accounts.

    Idempotent: if accounts already exist, re-running preserves all existing records
    without requiring initial setup environment variables.
    """
    target_db = db_path or get_db_path()
    target_schema = schema_path or SCHEMA_PATH
    uploads_dir = get_uploads_dir()

    uploads_dir.mkdir(parents=True, exist_ok=True)
    get_logs_dir().mkdir(parents=True, exist_ok=True)
    get_backups_dir().mkdir(parents=True, exist_ok=True)
    SAMPLE_DATASETS_DIR.mkdir(parents=True, exist_ok=True)

    schema_sql = target_schema.read_text(encoding="utf-8")
    now = utc_now_iso()

    with transaction(target_db) as conn:
        conn.executescript(schema_sql)
        apply_migrations(conn)
        conn.execute("PRAGMA foreign_keys = ON;")

        seed_configs = [
            ("weights", json.dumps(DEFAULT_SCORING_WEIGHTS)),
            ("thresholds", json.dumps(DEFAULT_SCORING_THRESHOLDS)),
            ("metadata_required_fields", json.dumps(list(DEFAULT_MANDATORY_METADATA_FIELDS))),
        ]
        for key, val in seed_configs:
            conn.execute(
                """
                INSERT OR IGNORE INTO scoring_config (config_key, config_value_json, updated_by, updated_at)
                VALUES (?, ?, NULL, ?)
                """,
                (key, val, now),
            )

        for rule in DEFAULT_QUALITY_RULES:
            conn.execute(
                """
                INSERT OR IGNORE INTO quality_rules (
                    rule_id, rule_name, dimension, description, rule_type,
                    default_severity, is_enabled, config_json, updated_by, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    rule.rule_id,
                    rule.rule_name,
                    rule.dimension,
                    rule.description,
                    rule.rule_type,
                    rule.default_severity,
                    1 if rule.is_enabled else 0,
                    json.dumps(rule.config),
                    now,
                ),
            )

        existing_init_log = conn.execute(
            "SELECT log_id FROM audit_logs WHERE action_type = 'INIT_DATABASE' LIMIT 1"
        ).fetchone()
        if existing_init_log is None:
            conn.execute(
                """
                INSERT INTO audit_logs (user_id, action_type, entity_type, entity_id, summary, created_at)
                VALUES (NULL, 'INIT_DATABASE', 'system', 'databridge.db', 'Initialized SQLite schema and default configuration', ?)
                """,
                (now,),
            )

        existing_usernames = {
            row["username"]
            for row in conn.execute("SELECT username FROM users").fetchall()
        }
        accounts_to_create = [acct for acct in INITIAL_ACCOUNTS if acct[0] not in existing_usernames]

        if accounts_to_create:
            missing_vars = [env_var for _, _, _, _, env_var in accounts_to_create if not os.environ.get(env_var)]
            if missing_vars:
                raise ConfigurationError(_missing_env_instructions(missing_vars))

            # Validate all passwords before inserting any account so creation is atomic
            validated_accounts: list[tuple[str, str, str, str, str]] = []
            for username, full_name, role, department, env_var in accounts_to_create:
                raw_pw = os.environ[env_var]
                validate_password_strength(raw_pw, account_label=env_var)
                validated_accounts.append((username, full_name, role, department, hash_password(raw_pw)))

            for username, full_name, role, department, pw_hash in validated_accounts:
                conn.execute(
                    """
                    INSERT INTO users (username, full_name, role, department, password_hash, is_active, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (username, full_name, role, department, pw_hash, now),
                )
            logger.info("Created %d initial RBAC account(s) via environment configuration", len(validated_accounts))

    logger.info("Database schema verified at %s", target_db.name)
    return target_db


if __name__ == "__main__":
    try:
        initialized_path = init_database()
        print(f"Database initialized successfully at: {initialized_path}")
    except (ConfigurationError, ValueError) as exc:
        print(f"Initialization halted: {exc}", file=sys.stderr)
        sys.exit(1)
