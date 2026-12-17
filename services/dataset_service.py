"""Dataset discovery, version-safe ingestion, profiling, and Data Dictionary service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import get_db_path, get_uploads_dir
from core.exceptions import DuplicateDatasetError, FileValidationError
from core.logging_setup import get_logger
from db import repositories as repo
from db.connection import get_connection, transaction
from engines.ingestion import (
    FilePreview,
    load_dataframe,
    preview_file,
    save_immutable_upload,
    save_uploaded_bytes,
)
from engines.profiler import DatasetProfile, profile_dataframe

logger = get_logger(__name__)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class IngestionResult:
    """Result returned after safely storing and profiling a dataset version."""

    dataset_id: int
    logical_dataset_id: int
    dataset_code: str
    logical_name: str
    version_number: int
    stored_filepath: Path
    profile: DatasetProfile
    inherited_from_version_id: int | None


def inspect_upload(
    file_path: Path,
    sheet_name: str | None = None,
    sample_rows: int = 10,
) -> FilePreview:
    """Validate and preview an uploaded file before ingestion."""
    return preview_file(file_path, sheet_name=sheet_name, sample_rows=sample_rows)


def derive_logical_name(filename: str) -> str:
    """Derive a clean human-readable logical dataset name from a filename."""
    stem = Path(filename).stem
    for suffix in ("_v1", "_v2", "_v3", "-v1", "-v2", "-v3"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    cleaned = stem.replace("_", " ").replace("-", " ").strip()
    return " ".join(word.capitalize() for word in cleaned.split()) or "Unnamed Dataset"


def check_existing_logical_dataset(
    logical_name: str,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Check if a logical dataset with the given name already exists."""
    conn = get_connection(db_path or get_db_path())
    try:
        existing = repo.get_logical_dataset_by_name(conn, logical_name)
        if existing is None:
            return None
        versions = repo.list_versions_for_logical_dataset(conn, existing["logical_dataset_id"])
        existing["versions"] = versions
        return existing
    finally:
        conn.close()


def ingest_and_profile_file(
    source_path: Path,
    *,
    logical_name: str | None = None,
    sheet_name: str | None = None,
    confirm_new_version: bool = False,
    is_demo_data: bool = False,
    uploaded_by: int | None = None,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    original_filename: str | None = None,
) -> IngestionResult:
    """Ingest a CSV/XLSX/XLS file immutably, profile columns, and persist v1 or v+1."""
    target_db = db_path or get_db_path()
    target_uploads = uploads_dir or get_uploads_dir()
    display_name = original_filename or source_path.name
    resolved_logical_name = (logical_name or derive_logical_name(display_name)).strip()

    preview = preview_file(source_path, sheet_name=sheet_name)
    df, selected_sheet = load_dataframe(source_path, sheet_name=sheet_name)

    stored_copy = save_immutable_upload(
        source_path,
        uploads_dir=target_uploads,
        original_filename=display_name,
    )
    now = _utc_now_iso()

    try:
        with transaction(target_db) as conn:
            existing_logical = repo.get_logical_dataset_by_name(conn, resolved_logical_name)
            if existing_logical is not None and not confirm_new_version:
                raise DuplicateDatasetError(
                    f"Dataset '{resolved_logical_name}' already exists. Confirm creating a new version to avoid overwriting."
                )

            inherited_col_prefs: dict[str, dict[str, Any]] = {}
            parent_version_id: int | None = None

            if existing_logical is None:
                logical_rec = repo.create_logical_dataset(conn, resolved_logical_name, now)
                logical_id = logical_rec["logical_dataset_id"]
                dataset_code = logical_rec["dataset_code"]
                version_number = 1
            else:
                logical_id = existing_logical["logical_dataset_id"]
                dataset_code = existing_logical["dataset_code"]
                prior_versions = repo.list_versions_for_logical_dataset(conn, logical_id)
                latest = prior_versions[0] if prior_versions else None
                parent_version_id = int(latest["dataset_id"]) if latest else None
                version_number = (int(latest["version_number"]) + 1) if latest else 1

                if parent_version_id is not None:
                    prior_cols = repo.get_dataset_columns(conn, parent_version_id)
                    inherited_col_prefs = {
                        c["column_name"]: {
                            "business_description": c["business_description"],
                            "is_required": bool(c["is_required"]),
                            "is_business_key": bool(c["is_business_key"]),
                            "key_order": c["key_order"],
                        }
                        for c in prior_cols
                    }
                repo.mark_prior_versions_non_current(conn, logical_id)

            profile = profile_dataframe(
                df,
                dataset_name=resolved_logical_name,
                inherited_column_prefs=inherited_col_prefs,
            )

            dataset_id = repo.insert_dataset_version(
                conn,
                logical_dataset_id=logical_id,
                version_number=version_number,
                parent_version_id=parent_version_id,
                original_filename=display_name,
                stored_filepath=str(stored_copy),
                file_extension=preview.file_extension,
                sheet_name=selected_sheet,
                file_size_bytes=preview.file_size_bytes,
                file_hash_sha256=preview.file_hash_sha256,
                row_count=profile.row_count,
                column_count=profile.column_count,
                business_key_columns=profile.business_key_columns,
                is_demo_data=is_demo_data,
                uploaded_by=uploaded_by,
                uploaded_at=now,
                last_profiled_at=now,
            )
            repo.update_current_version_pointer(conn, logical_id, dataset_id)
            repo.insert_dataset_columns(conn, dataset_id, profile.columns)
            if parent_version_id is not None:
                repo.inherit_column_catalogue_attributes(
                    conn,
                    new_dataset_id=dataset_id,
                    parent_version_id=parent_version_id,
                )
            repo.insert_or_inherit_metadata(
                conn,
                dataset_id=dataset_id,
                parent_version_id=parent_version_id,
                is_demo_data=is_demo_data,
                updated_by=uploaded_by,
                updated_at=now,
            )
            repo.insert_audit_log(
                conn,
                user_id=uploaded_by,
                action_type="UPLOAD_DATASET_VERSION" if version_number > 1 else "UPLOAD_DATASET",
                entity_type="dataset",
                entity_id=str(dataset_id),
                summary=(
                    f"Ingested '{resolved_logical_name}' ({dataset_code}) v{version_number}: "
                    f"{profile.row_count} rows, {profile.column_count} columns"
                ),
                created_at=now,
            )
    except Exception:
        # Remove orphaned copy if DB transaction aborted (e.g., DuplicateDatasetError)
        stored_copy.unlink(missing_ok=True)
        raise

    logger.info(
        "Ingested dataset_id=%d logical='%s' v%d (%d rows, %d cols)",
        dataset_id,
        resolved_logical_name,
        version_number,
        profile.row_count,
        profile.column_count,
    )
    return IngestionResult(
        dataset_id=dataset_id,
        logical_dataset_id=logical_id,
        dataset_code=dataset_code,
        logical_name=resolved_logical_name,
        version_number=version_number,
        stored_filepath=stored_copy,
        profile=profile,
        inherited_from_version_id=parent_version_id,
    )


def ingest_uploaded_bytes(
    filename: str,
    raw_bytes: bytes,
    *,
    logical_name: str | None = None,
    sheet_name: str | None = None,
    confirm_new_version: bool = False,
    is_demo_data: bool = False,
    uploaded_by: int | None = None,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
) -> IngestionResult:
    """Save uploaded bytes to a temporary validated copy and ingest into DataBridge."""
    target_uploads = uploads_dir or get_uploads_dir()
    staged_path = save_uploaded_bytes(filename, raw_bytes, uploads_dir=target_uploads)
    try:
        return ingest_and_profile_file(
            staged_path,
            logical_name=logical_name,
            sheet_name=sheet_name,
            confirm_new_version=confirm_new_version,
            is_demo_data=is_demo_data,
            uploaded_by=uploaded_by,
            db_path=db_path,
            uploads_dir=target_uploads,
            original_filename=filename,
        )
    finally:
        # ingest_and_profile_file creates the final immutable stored_copy; remove staging file
        staged_path.unlink(missing_ok=True)


def list_active_datasets(db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or get_db_path())
    try:
        return repo.list_current_datasets(conn)
    finally:
        conn.close()


def get_dataset_details(dataset_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = get_connection(db_path or get_db_path())
    try:
        ds = repo.get_dataset_by_id(conn, dataset_id)
        if ds is None:
            return None
        ds["columns"] = repo.get_dataset_columns(conn, dataset_id)
        ds["metadata"] = repo.get_metadata(conn, dataset_id)
        ds["versions"] = repo.list_versions_for_logical_dataset(conn, ds["logical_dataset_id"])
        return ds
    finally:
        conn.close()


def get_version_history(logical_dataset_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or get_db_path())
    try:
        return repo.list_versions_for_logical_dataset(conn, logical_dataset_id)
    finally:
        conn.close()


def get_data_dictionary(dataset_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    conn = get_connection(db_path or get_db_path())
    try:
        return repo.get_dataset_columns(conn, dataset_id)
    finally:
        conn.close()


def update_data_dictionary_column(
    *,
    dataset_id: int,
    column_id: int,
    business_description: str,
    is_required: bool,
    updated_by: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Persist edits to a column's Data Dictionary business description and required flag."""
    now = _utc_now_iso()
    with transaction(db_path or get_db_path()) as conn:
        updated = repo.update_column_dictionary_entry(
            conn,
            column_id=column_id,
            business_description=business_description,
            is_required=is_required,
            updated_by=updated_by,
            updated_at=now,
        )
        if updated is None:
            raise FileValidationError(f"Column ID {column_id} not found.")
        repo.insert_audit_log(
            conn,
            user_id=updated_by,
            action_type="UPDATE_DATA_DICTIONARY",
            entity_type="dataset_column",
            entity_id=str(column_id),
            summary=f"Updated Data Dictionary entry for column '{updated['column_name']}' on dataset_id={dataset_id}",
            created_at=now,
        )
        return updated


def update_business_keys(
    *,
    dataset_id: int,
    key_columns: list[str],
    updated_by: int | None = None,
    db_path: Path | None = None,
) -> None:
    """Configure single or composite business key columns for a dataset version."""
    now = _utc_now_iso()
    with transaction(db_path or get_db_path()) as conn:
        cols = repo.get_dataset_columns(conn, dataset_id)
        valid_names = {c["column_name"] for c in cols}
        for kc in key_columns:
            if kc not in valid_names:
                raise FileValidationError(f"Column '{kc}' does not exist in dataset_id={dataset_id}.")
        repo.update_dataset_business_keys(conn, dataset_id, key_columns)
        repo.insert_audit_log(
            conn,
            user_id=updated_by,
            action_type="UPDATE_BUSINESS_KEYS",
            entity_type="dataset",
            entity_id=str(dataset_id),
            summary=f"Set business key columns to {key_columns} on dataset_id={dataset_id}",
            created_at=now,
        )
