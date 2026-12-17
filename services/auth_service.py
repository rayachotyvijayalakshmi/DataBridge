"""Authentication and user context service for the DataBridge UI."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import get_db_path
from core.exceptions import AuthorizationError, ConfigurationError
from core.logging_setup import get_logger
from core.security import has_permission, verify_password
from db import repositories as repo
from db.connection import get_connection, transaction

logger = get_logger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_user_payload(user: dict[str, Any]) -> dict[str, Any]:
    """Return user identity metadata with password hash strictly stripped."""
    return {
        "user_id": int(user["user_id"]),
        "username": str(user["username"]),
        "full_name": str(user["full_name"]),
        "role": str(user["role"]),
        "department": str(user.get("department") or ""),
        "is_active": bool(int(user["is_active"])),
    }


def authenticate_user(
    username: str,
    password: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Verify user credentials against salted PBKDF2 hash and record safe audit log."""
    clean_username = (username or "").strip()
    if not clean_username or not password:
        raise AuthorizationError("Username and password are required.")

    target_db = db_path or get_db_path()
    now = _utc_now_iso()

    conn = get_connection(target_db)
    try:
        try:
            user = repo.get_user_by_username(conn, clean_username)
        except sqlite3.OperationalError as exc:
            raise ConfigurationError(
                f"Database at '{target_db.name}' is not initialized (missing schema/users table). "
                "Run `python -m scripts.init_db` before signing in."
            ) from exc
    finally:
        conn.close()

    if user is None or int(user["is_active"]) != 1:
        logger.warning("Failed authentication attempt for inactive or unknown username '%s'", clean_username)
        raise AuthorizationError("Invalid username or password.")

    if not verify_password(password, str(user["password_hash"])):
        with transaction(target_db) as write_conn:
            repo.insert_audit_log(
                write_conn,
                user_id=int(user["user_id"]),
                action_type="LOGIN_FAILED",
                entity_type="user",
                entity_id=str(user["user_id"]),
                summary=f"Failed authentication attempt for '{clean_username}'",
                created_at=now,
            )
        logger.warning("Failed password verification for user_id=%s", user["user_id"])
        raise AuthorizationError("Invalid username or password.")

    with transaction(target_db) as write_conn:
        repo.insert_audit_log(
            write_conn,
            user_id=int(user["user_id"]),
            action_type="LOGIN_SUCCESS",
            entity_type="user",
            entity_id=str(user["user_id"]),
            summary=f"User '{clean_username}' signed in ({user['role']})",
            created_at=now,
        )
    logger.info("Authenticated user_id=%s role='%s'", user["user_id"], user["role"])
    return _safe_user_payload(user)


def get_user_context(user_id: int, *, db_path: Path | None = None) -> dict[str, Any] | None:
    """Fetch active sanitized user context without credentials."""
    conn = get_connection(db_path or get_db_path())
    try:
        try:
            user = repo.get_user_by_id(conn, user_id)
        except sqlite3.OperationalError:
            return None
        if user is None or int(user["is_active"]) != 1:
            return None
        return _safe_user_payload(user)
    finally:
        conn.close()


def list_users_directory(*, actor_user_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    """Return user directory without credentials (requires active user session)."""
    conn = get_connection(db_path or get_db_path())
    try:
        actor = repo.get_user_by_id(conn, actor_user_id)
        if actor is None or int(actor["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        return repo.list_users_public(conn)
    finally:
        conn.close()


def record_logout(*, user_id: int, username: str, db_path: Path | None = None) -> None:
    """Record explicit logout event in audit logs."""
    now = _utc_now_iso()
    try:
        with transaction(db_path or get_db_path()) as conn:
            repo.insert_audit_log(
                conn,
                user_id=user_id,
                action_type="LOGOUT",
                entity_type="user",
                entity_id=str(user_id),
                summary=f"User '{username}' signed out",
                created_at=now,
            )
    except Exception:
        logger.debug("Skipped logout audit write for user_id=%s", user_id)


def check_ui_permission(user_ctx: dict[str, Any] | None, action: str) -> bool:
    """Helper for UI controls to gate action buttons according to Stage 0 RBAC."""
    if not user_ctx:
        return False
    return has_permission(str(user_ctx.get("role", "")), action)
