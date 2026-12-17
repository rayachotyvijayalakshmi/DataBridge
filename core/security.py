"""Security helpers: salted PBKDF2 password hashing, filename sanitization, and RBAC."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "Admin": {
        "upload",
        "profile",
        "classify",
        "run_quality",
        "edit_metadata",
        "review_issues",
        "manage_relationships",
        "approve_governance",
        "configure_migration",
        "review_migration_exceptions",
        "manage_settings",
        "export",
    },
    "Data Steward": {
        "upload",
        "profile",
        "classify",
        "run_quality",
        "edit_metadata",
        "review_issues",
        "manage_relationships",
        "approve_governance",
        "configure_migration",
        "review_migration_exceptions",
        "export",
    },
    "MDM Analyst": {
        "upload",
        "profile",
        "classify",
        "run_quality",
        "edit_metadata",
        "manage_relationships",
        "configure_migration",
        "review_migration_exceptions",
        "export",
    },
    "Viewer": {
        "export",
    },
}


MIN_PASSWORD_LENGTH = 12


def validate_password_strength(password: str, account_label: str = "account") -> None:
    """Validate minimum password complexity without exposing the secret value."""
    if not password or not password.strip():
        raise ValueError(f"Password for {account_label} must not be empty or whitespace.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"Password for {account_label} must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    has_upper = any(ch.isupper() for ch in password)
    has_lower = any(ch.islower() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    if not (has_upper and has_lower and has_digit):
        raise ValueError(
            f"Password for {account_label} must include uppercase, lowercase, and numeric characters."
        )


def hash_password(password: str) -> str:
    """Hash a plaintext password using salted PBKDF2-HMAC-SHA256."""
    if not password:
        raise ValueError("Cannot hash an empty password.")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored salted PBKDF2 hash."""
    try:
        scheme, salt, expected_hex = stored_hash.split("$", 2)
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return hmac.compare_digest(digest.hex(), expected_hex)


def sanitize_filename(filename: str) -> str:
    """Strip directory traversal and unsafe characters from an uploaded filename."""
    base = filename.replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return cleaned or "dataset_upload"


def has_permission(role: str, action: str) -> bool:
    """Return True if the given role is authorized for the requested action."""
    return action in ROLE_PERMISSIONS.get(role, set())
