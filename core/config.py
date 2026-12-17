"""Central configuration constants and defaults for DataBridge."""

from __future__ import annotations

from pathlib import Path

# Base paths
BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"
RAW_UPLOADS_DIR: Path = DATA_DIR / "raw_uploads"
SAMPLE_DATASETS_DIR: Path = DATA_DIR / "sample_datasets"
LOGS_DIR: Path = BASE_DIR / "logs"
DB_PATH: Path = DATA_DIR / "databridge.db"
SCHEMA_PATH: Path = BASE_DIR / "db" / "schema.sql"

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
