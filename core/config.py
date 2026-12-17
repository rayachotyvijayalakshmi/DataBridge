"""Central configuration constants and defaults for DataBridge."""

from __future__ import annotations

import os
from pathlib import Path

# Base repository paths (source files & synthetic sample datasets stay in repo)
BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"
SAMPLE_DATASETS_DIR: Path = DATA_DIR / "sample_datasets"
SCHEMA_PATH: Path = BASE_DIR / "db" / "schema.sql"
RENDER_DATA_DIR: Path = Path("/var/data")


def _is_render_environment() -> bool:
    return (
        os.environ.get("RENDER", "").strip().lower() in ("1", "true", "yes")
        or bool((os.environ.get("RENDER_SERVICE_ID") or "").strip())
    )


def get_storage_root() -> Path | None:
    """Return configured persistent storage root (e.g. /var/data on Render) or None for local defaults."""
    explicit_root = (os.environ.get("DATABRIDGE_STORAGE_ROOT") or "").strip()
    if explicit_root:
        return Path(explicit_root)
    if _is_render_environment():
        return RENDER_DATA_DIR
    return None


def get_db_path() -> Path:
    """Resolve the active SQLite database path from environment or environment-aware defaults."""
    raw = (os.environ.get("DATABRIDGE_DB_PATH") or "").strip()
    if raw:
        return Path(raw)
    root = get_storage_root()
    if root is not None:
        return root / "databridge.db"
    return DATA_DIR / "databridge.db"


def get_uploads_dir() -> Path:
    """Resolve the immutable uploaded files directory."""
    raw = (os.environ.get("DATABRIDGE_UPLOADS_DIR") or "").strip()
    if raw:
        return Path(raw)
    root = get_storage_root()
    if root is not None:
        return root / "raw_uploads"
    return DATA_DIR / "raw_uploads"


def get_logs_dir() -> Path:
    """Resolve the structured application and error log directory."""
    raw = (os.environ.get("DATABRIDGE_LOGS_DIR") or "").strip()
    if raw:
        return Path(raw)
    root = get_storage_root()
    if root is not None:
        return root / "logs"
    return BASE_DIR / "logs"


def get_backups_dir() -> Path:
    """Resolve the SQLite backup directory."""
    raw = (os.environ.get("DATABRIDGE_BACKUPS_DIR") or "").strip()
    if raw:
        return Path(raw)
    root = get_storage_root()
    if root is not None:
        return root / "backups"
    return DATA_DIR / "backups"


# Module-level resolved defaults evaluated from environment variables
RAW_UPLOADS_DIR: Path = get_uploads_dir()
LOGS_DIR: Path = get_logs_dir()
BACKUPS_DIR: Path = get_backups_dir()
DB_PATH: Path = get_db_path()

# Upload validation limits
ALLOWED_EXTENSIONS: tuple[str, ...] = (".csv", ".xlsx", ".xls")
MAX_UPLOAD_SIZE_MB: int = 50
MAX_UPLOAD_SIZE_BYTES: int = MAX_UPLOAD_SIZE_MB * 1024 * 1024

# Default Migration Readiness weights (must sum to 1.0 when all 5 dimensions assessed)
DEFAULT_SCORING_WEIGHTS: dict[str, float] = {
    "completeness": 0.25,
    "uniqueness": 0.20,
    "validity": 0.20,
    "consistency": 0.15,
    "referential_integrity": 0.20,
}

DEFAULT_SCORING_THRESHOLDS: dict[str, float | int] = {
    "ready_min_score": 85.0,
    "remediation_min_score": 60.0,
    "fuzzy_similarity_cutoff": 0.85,
    "high_missing_pct_threshold": 15.0,
    "consolidation_jaccard_threshold": 0.65,
}

DATA_CATEGORIES: tuple[str, ...] = (
    "Master Data",
    "Transactional Data",
    "Reference Data",
    "Relational / Mapping Data",
    "Historical / Archival Data",
    "Configuration / Operational Data",
)

USER_ROLES: tuple[str, ...] = (
    "Admin",
    "Data Steward",
    "MDM Analyst",
    "Viewer",
)

DEFAULT_MANDATORY_METADATA_FIELDS: tuple[str, ...] = (
    "description",
    "business_domain",
    "business_owner",
    "data_steward",
    "source_system",
    "target_system",
    "sensitivity",
    "dataset_status",
)

__all__ = [
    "ALLOWED_EXTENSIONS",
    "BACKUPS_DIR",
    "BASE_DIR",
    "DATA_CATEGORIES",
    "DATA_DIR",
    "DB_PATH",
    "DEFAULT_MANDATORY_METADATA_FIELDS",
    "DEFAULT_SCORING_THRESHOLDS",
    "DEFAULT_SCORING_WEIGHTS",
    "LOGS_DIR",
    "MAX_UPLOAD_SIZE_BYTES",
    "MAX_UPLOAD_SIZE_MB",
    "RAW_UPLOADS_DIR",
    "RENDER_DATA_DIR",
    "SAMPLE_DATASETS_DIR",
    "SCHEMA_PATH",
    "USER_ROLES",
    "get_backups_dir",
    "get_db_path",
    "get_logs_dir",
    "get_storage_root",
    "get_uploads_dir",
]
