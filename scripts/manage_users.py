"""Safe credential rotation utility for existing DataBridge RBAC accounts."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from core.config import get_db_path
from core.exceptions import ConfigurationError
from core.logging_setup import get_logger
from core.security import hash_password, validate_password_strength
from db.connection import transaction
from scripts.init_db import INITIAL_ACCOUNTS, utc_now_iso

logger = get_logger(__name__)

ACCOUNT_ENV_MAP: dict[str, str] = {
    username: env_var for username, _, _, _, env_var in INITIAL_ACCOUNTS
}


def rotate_user_password(username: str, new_password: str, db_path: Path | None = None) -> None:
    """Replace an existing user's password hash in place without deleting records.

    Preserves user_id, role, created_at, and all foreign-key references.
    Never logs or returns plaintext passwords or hashes.
    """
    validate_password_strength(new_password, account_label=f"user '{username}'")
    target_db = db_path or get_db_path()
    now = utc_now_iso()

    with transaction(target_db) as conn:
        user_row = conn.execute(
            "SELECT user_id, username FROM users WHERE username = ?",
            (username,),
        ).fetchone()
        if user_row is None:
            raise ValueError(f"Account '{username}' does not exist in database.")

        conn.execute(
            "UPDATE users SET password_hash = ? WHERE user_id = ?",
            (hash_password(new_password), user_row["user_id"]),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (user_id, action_type, entity_type, entity_id, summary, created_at)
            VALUES (?, 'ROTATE_PASSWORD', 'user', ?, ?, ?)
            """,
            (
                user_row["user_id"],
                str(user_row["user_id"]),
                f"Rotated password hash for account '{username}'",
                now,
            ),
        )
    logger.info("Password rotated for account '%s'", username)


def rotate_from_env(db_path: Path | None = None, require_all: bool = False) -> list[str]:
    """Rotate passwords for existing seeded accounts using configured environment variables."""
    target_db = db_path or get_db_path()
    missing = [env_var for env_var in ACCOUNT_ENV_MAP.values() if not os.environ.get(env_var)]
    if require_all and missing:
        raise ConfigurationError(
            "Missing required environment variable(s) for full rotation: " + ", ".join(missing)
        )

    rotated: list[str] = []
    for username, env_var in ACCOUNT_ENV_MAP.items():
        new_pw = os.environ.get(env_var)
        if new_pw:
            rotate_user_password(username, new_pw, db_path=target_db)
            rotated.append(username)
    if not rotated:
        raise ConfigurationError(
            "No rotation environment variables were set. Set one or more of: "
            + ", ".join(ACCOUNT_ENV_MAP.values())
        )
    return rotated


def _rotate_interactive(usernames: list[str], db_path: Path | None = None) -> list[str]:
    """Prompt interactively via getpass (masked input) to rotate passwords safely."""
    rotated: list[str] = []
    for username in usernames:
        pw1 = getpass.getpass(f"Enter new strong password for '{username}': ")
        pw2 = getpass.getpass(f"Confirm new password for '{username}': ")
        if pw1 != pw2:
            raise ValueError(f"Passwords did not match for '{username}'.")
        rotate_user_password(username, pw1, db_path=db_path)
        rotated.append(username)
    return rotated


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely rotate DataBridge account passwords.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--rotate-interactive",
        action="store_true",
        help="Prompt securely (masked) for new passwords.",
    )
    mode.add_argument(
        "--rotate-from-env",
        action="store_true",
        help="Rotate passwords using DATABRIDGE_*_PASSWORD environment variables.",
    )
    parser.add_argument(
        "--user",
        choices=sorted(ACCOUNT_ENV_MAP.keys()),
        help="Single username to rotate (default: all four RBAC accounts in interactive mode).",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="With --rotate-from-env, require all four DATABRIDGE_*_PASSWORD variables to be set.",
    )
    args = parser.parse_args()

    try:
        if args.rotate_from_env:
            rotated = rotate_from_env(require_all=args.require_all)
        else:
            targets = [args.user] if args.user else list(ACCOUNT_ENV_MAP.keys())
            rotated = _rotate_interactive(targets)
        print(f"Successfully rotated password hash(es) for: {', '.join(rotated)}")
        return 0
    except (ConfigurationError, ValueError) as exc:
        print(f"Password rotation halted: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
