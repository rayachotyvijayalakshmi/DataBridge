# DataBridge Security Architecture & Review

## 1. Authentication & Password Handling
- **PBKDF2-HMAC-SHA256 (`core/security.py`):** Passwords are hashed using `hashlib.pbkdf2_hmac("sha256", ..., 120_000)` with a unique `secrets.token_hex(16)` salt per account and constant-time comparison (`hmac.compare_digest`).
- **No Hardcoded Credentials:** `scripts/init_db.py` refuses initial account seeding if setup env variables (`DATABRIDGE_*_PASSWORD`) are absent. Minimum strength requires `>= 12` chars with uppercase, lowercase, and numeric characters.
- **Credential Scrubbing:** `list_users_directory()` and all user context helpers exclude `password_hash`.

---

## 2. Session & Access Control
- **Session Re-Validation & Timeout (`app/main.py`):** Every rerun verifies active status against SQLite `users` (`get_user_context`) and enforces inactivity logout via `DATABRIDGE_SESSION_TIMEOUT_MINUTES`. Sign-out clears user context, selected dataset state, and cached export payloads.
- **Role-Based Access Control (`core/security.py`):**

| Capability | Admin | Data Steward | MDM Analyst | Viewer |
|---|---|---|---|---|
| Upload, Profile, Classify, Run Quality, Edit Metadata | Yes | Yes | Yes | No |
| Review Quality Issues (`review_issues`) | Yes | Yes | No | No |
| Discover/Propose Relationships (`manage_relationships`) | Yes | Yes | Yes | No |
| Final Governance Approvals (`approve_governance`: Classification, Metadata, Relationships, Mapping, Migration Batch) | Yes | Yes | No | No |
| Configure Migration Mappings/Transforms/Simulations (`configure_migration`) | Yes | Yes | Yes | No |
| Review Migration Exceptions (`review_migration_exceptions`) | Yes | Yes | Yes | No |
| Generate Batch Export Packages | Yes | Yes | Yes | No |
| Platform Settings, Backups & Restores (`manage_settings`) | Yes | No | No | No |
| Read-Only Viewing & Standard Reports | Yes | Yes | Yes | Yes |

- Authorization checks execute inside the **service layer** (`_authorize_actor`), not only via disabled UI widgets, preventing programmatic bypass.

---

## 3. Data, File Upload, SQL & Logging Security
- **Parameterized SQL:** All SQL statements in `db/repositories.py`, `scripts/`, and services use bound `?` parameters with `PRAGMA foreign_keys = ON`.
- **Upload Safety:** `sanitize_filename()` strips traversal components (`..`, `/`, `\`), validates `.csv`/`.xlsx`/`.xls`, rejects empty/corrupt/oversized files (`50 MB` default), and stores immutable SHA-256 copies without overwriting raw files.
- **Privacy-Safe Profiling & Exports:** Data Dictionaries omit sensitive PII/row dumps. Stage 9 export packages (`csv` ZIP, `xlsx`, `json`) exclude passwords, hashes, and credentials and isolate rejected rows from valid outputs.
- **Structured Redacting Logs (`core/logging_setup.py`):** `SensitiveDataFilter` redacts password/token/secret/hash patterns before writing rotating logs (`databridge.log`, `databridge_errors.log`). Non-admin users see sanitized operational errors rather than stack traces.
- **Audit Trail:** Login/logout, password rotations, uploads, approvals, quality reviews, exception reviews, backups/restores, and batch exports are persisted in `audit_logs`.
