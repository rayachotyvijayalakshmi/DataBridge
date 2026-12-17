"""Safe file ingestion, validation, sheet discovery, and preview for CSV, XLSX, and XLS."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import xlrd

from core.config import ALLOWED_EXTENSIONS, MAX_UPLOAD_SIZE_BYTES, get_uploads_dir
from core.exceptions import FileValidationError
from core.logging_setup import get_logger
from core.security import sanitize_filename

logger = get_logger(__name__)


@dataclass(frozen=True)
class FilePreview:
    """Structured preview metadata returned before persisting or analyzing a dataset."""

    original_filename: str
    file_extension: str
    file_size_bytes: int
    file_hash_sha256: str
    sheet_names: list[str]
    selected_sheet: str | None
    row_count: int
    column_count: int
    columns: list[str]
    raw_dtypes: dict[str, str]
    sample_records: list[dict[str, Any]]


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file using buffered reads."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def validate_file_input(
    file_path: Path,
    max_size_bytes: int = MAX_UPLOAD_SIZE_BYTES,
) -> tuple[str, int, str]:
    """Validate existence, extension, non-empty size, and max size limit."""
    if not file_path.exists() or not file_path.is_file():
        raise FileValidationError(f"File not found: {file_path.name}")

    ext = file_path.suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise FileValidationError(
            f"Unsupported file format '{ext or 'none'}'. Allowed formats: {', '.join(ALLOWED_EXTENSIONS)}."
        )

    size_bytes = file_path.stat().st_size
    if size_bytes == 0:
        raise FileValidationError(f"File '{file_path.name}' is empty (0 bytes).")
    if size_bytes > max_size_bytes:
        max_mb = max_size_bytes / (1024 * 1024)
        raise FileValidationError(
            f"File '{file_path.name}' exceeds the maximum allowed size of {max_mb:.1f} MB."
        )

    return ext, size_bytes, compute_sha256(file_path)


def list_excel_sheets(file_path: Path) -> list[str]:
    """Return worksheet names for XLSX/XLS files, or an empty list for CSV."""
    ext = file_path.suffix.lower()
    if ext == ".csv":
        return []
    if ext == ".xlsx":
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        except Exception as exc:
            raise FileValidationError(
                f"Unable to read Excel workbook '{file_path.name}' (corrupted or password-protected)."
            ) from exc
        try:
            sheets = list(wb.sheetnames)
        finally:
            wb.close()
        if not sheets:
            raise FileValidationError(f"Excel workbook '{file_path.name}' contains no worksheets.")
        return sheets
    if ext == ".xls":
        try:
            book = xlrd.open_workbook(str(file_path), on_demand=True)
        except Exception as exc:
            raise FileValidationError(
                f"Unable to read legacy .xls workbook '{file_path.name}' (corrupted or unsupported)."
            ) from exc
        try:
            sheets = list(book.sheet_names())
        finally:
            book.release_resources()
        if not sheets:
            raise FileValidationError(f"Excel workbook '{file_path.name}' contains no worksheets.")
        return sheets
    raise FileValidationError(f"Unsupported extension '{ext}'.")


def _normalize_column_names(raw_cols: list[Any]) -> list[str]:
    """Ensure every column header is a clean unique string."""
    seen: dict[str, int] = {}
    cleaned: list[str] = []
    for idx, col in enumerate(raw_cols):
        name = str(col).strip() if col is not None else ""
        if not name or name.startswith("Unnamed:"):
            name = f"column_{idx + 1}"
        count = seen.get(name, 0)
        seen[name] = count + 1
        cleaned.append(name if count == 0 else f"{name}_{count + 1}")
    return cleaned


def load_dataframe(file_path: Path, sheet_name: str | None = None) -> tuple[pd.DataFrame, str | None]:
    """Load CSV, XLSX, or XLS safely into a pandas DataFrame without mutating the source file."""
    ext, _, _ = validate_file_input(file_path)

    if ext == ".csv":
        last_exc: Exception | None = None
        df: pd.DataFrame | None = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                df = pd.read_csv(
                    file_path,
                    encoding=encoding,
                    keep_default_na=True,
                )
                break
            except UnicodeDecodeError as exc:
                last_exc = exc
            except pd.errors.EmptyDataError as exc:
                raise FileValidationError(f"CSV file '{file_path.name}' has no readable columns or data.") from exc
            except Exception as exc:
                raise FileValidationError(f"Failed to parse CSV '{file_path.name}': {exc}") from exc
        if df is None:
            raise FileValidationError(f"Unable to decode CSV '{file_path.name}': {last_exc}")
        selected_sheet = None
    else:
        sheets = list_excel_sheets(file_path)
        selected_sheet = sheet_name or sheets[0]
        if selected_sheet not in sheets:
            raise FileValidationError(
                f"Worksheet '{selected_sheet}' not found in '{file_path.name}'. Available: {sheets}"
            )
        engine = "openpyxl" if ext == ".xlsx" else "xlrd"
        try:
            df = pd.read_excel(file_path, sheet_name=selected_sheet, engine=engine)
        except Exception as exc:
            raise FileValidationError(
                f"Failed to read worksheet '{selected_sheet}' in '{file_path.name}': {exc}"
            ) from exc

    if len(df.columns) == 0:
        raise FileValidationError(f"Dataset '{file_path.name}' contains zero columns.")

    df = df.copy()
    df.columns = _normalize_column_names(list(df.columns))
    return df, selected_sheet


def preview_file(
    file_path: Path,
    sheet_name: str | None = None,
    sample_rows: int = 10,
    max_size_bytes: int = MAX_UPLOAD_SIZE_BYTES,
) -> FilePreview:
    """Validate and preview a file before persistence or analysis."""
    ext, size_bytes, file_hash = validate_file_input(file_path, max_size_bytes=max_size_bytes)
    sheets = list_excel_sheets(file_path)
    df, selected_sheet = load_dataframe(file_path, sheet_name=sheet_name)

    raw_dtypes = {str(col): str(df[col].dtype) for col in df.columns}
    sample_df = df.head(sample_rows).copy()
    # Convert NaN/NaT to None for JSON/UI-safe preview records
    records = [
        {k: (None if pd.isna(v) else v) for k, v in row.items()}
        for row in sample_df.to_dict(orient="records")
    ]

    return FilePreview(
        original_filename=file_path.name,
        file_extension=ext,
        file_size_bytes=size_bytes,
        file_hash_sha256=file_hash,
        sheet_names=sheets,
        selected_sheet=selected_sheet,
        row_count=int(len(df)),
        column_count=int(len(df.columns)),
        columns=[str(c) for c in df.columns],
        raw_dtypes=raw_dtypes,
        sample_records=records,
    )


def save_immutable_upload(
    source_path: Path,
    uploads_dir: Path | None = None,
    original_filename: str | None = None,
) -> Path:
    """Copy a validated file to immutable raw_uploads storage with a UUID prefix."""
    validate_file_input(source_path)
    target_dir = uploads_dir or get_uploads_dir()
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_filename(original_filename or source_path.name)
    dest_path = target_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}"
    shutil.copy2(source_path, dest_path)
    logger.info("Stored immutable upload copy '%s' (%d bytes)", dest_path.name, dest_path.stat().st_size)
    return dest_path


def save_uploaded_bytes(
    filename: str,
    raw_bytes: bytes,
    uploads_dir: Path | None = None,
    max_size_bytes: int = MAX_UPLOAD_SIZE_BYTES,
) -> Path:
    """Persist uploaded byte buffers safely to immutable storage after validation."""
    if not raw_bytes:
        raise FileValidationError(f"Uploaded file '{filename}' is empty (0 bytes).")
    if len(raw_bytes) > max_size_bytes:
        max_mb = max_size_bytes / (1024 * 1024)
        raise FileValidationError(
            f"Uploaded file '{filename}' exceeds maximum allowed size of {max_mb:.1f} MB."
        )

    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise FileValidationError(
            f"Unsupported file format '{ext or 'none'}'. Allowed formats: {', '.join(ALLOWED_EXTENSIONS)}."
        )

    target_dir = uploads_dir or get_uploads_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    dest_path = target_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}"
    dest_path.write_bytes(raw_bytes)

    try:
        validate_file_input(dest_path, max_size_bytes=max_size_bytes)
        load_dataframe(dest_path)
    except Exception:
        dest_path.unlink(missing_ok=True)
        raise

    logger.info("Saved validated uploaded bytes as '%s' (%d bytes)", dest_path.name, len(raw_bytes))
    return dest_path


def read_rows_by_indices(
    stored_filepath: Path,
    row_indices: list[int],
    sheet_name: str | None = None,
    limit: int = 50,
) -> pd.DataFrame:
    """Read specific row indices read-only from the immutable stored file for Issue Explorer."""
    df, _ = load_dataframe(stored_filepath, sheet_name=sheet_name)
    valid_indices = [idx for idx in row_indices[:limit] if 0 <= idx < len(df)]
    if not valid_indices:
        return df.iloc[0:0].copy()
    subset = df.iloc[valid_indices].copy()
    subset.insert(0, "_row_number", [idx + 1 for idx in valid_indices])
    return subset
