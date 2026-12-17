"""Stage 2 tests for file ingestion, validation, sheet discovery, and dataset versioning."""

from __future__ import annotations

import secrets
import struct
from pathlib import Path

import pytest

from core.config import SAMPLE_DATASETS_DIR
from core.exceptions import DuplicateDatasetError, FileValidationError
from db.connection import get_connection, transaction
from engines.ingestion import (
    compute_sha256,
    list_excel_sheets,
    load_dataframe,
    preview_file,
    read_rows_by_indices,
)
from scripts.init_db import INITIAL_ACCOUNTS, init_database
from services.dataset_service import (
    check_existing_logical_dataset,
    get_data_dictionary,
    get_dataset_details,
    get_version_history,
    ingest_and_profile_file,
    ingest_uploaded_bytes,
    update_data_dictionary_column,
)


@pytest.fixture
def stage2_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    for _, _, _, _, env_var in INITIAL_ACCOUNTS:
        monkeypatch.setenv(env_var, f"Tmp9!{secrets.token_urlsafe(12)}aB")
    db_file = tmp_path / "stage2.db"
    uploads_dir = tmp_path / "raw_uploads"
    init_database(db_path=db_file)
    return db_file, uploads_dir


def test_preview_csv_and_multisheet_xlsx() -> None:
    sup_preview = preview_file(SAMPLE_DATASETS_DIR / "suppliers.csv", sample_rows=5)
    assert sup_preview.file_extension == ".csv"
    assert sup_preview.sheet_names == []
    assert sup_preview.selected_sheet is None
    assert sup_preview.row_count == 35
    assert sup_preview.column_count == 6
    assert len(sup_preview.sample_records) == 5

    prod_preview = preview_file(SAMPLE_DATASETS_DIR / "products.xlsx", sheet_name="Notes")
    assert prod_preview.file_extension == ".xlsx"
    assert prod_preview.sheet_names == ["Products_Master", "Notes"]
    assert prod_preview.selected_sheet == "Notes"
    assert prod_preview.row_count == 2


def test_file_validation_errors(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.csv"
    empty_file.write_bytes(b"")
    with pytest.raises(FileValidationError, match="empty"):
        preview_file(empty_file)

    bad_ext = tmp_path / "script.exe"
    bad_ext.write_bytes(b"MZ12345")
    with pytest.raises(FileValidationError, match="Unsupported"):
        preview_file(bad_ext)

    corrupt_xlsx = tmp_path / "corrupt.xlsx"
    corrupt_xlsx.write_bytes(b"not-a-valid-zip-excel-file")
    with pytest.raises(FileValidationError, match="corrupted"):
        preview_file(corrupt_xlsx)

    corrupt_xls = tmp_path / "corrupt.xls"
    corrupt_xls.write_bytes(b"not-a-valid-biff-xls")
    with pytest.raises(FileValidationError, match="legacy .xls"):
        preview_file(corrupt_xls)

    big_csv = tmp_path / "oversized.csv"
    big_csv.write_text("col_a\n1\n2\n", encoding="utf-8")
    with pytest.raises(FileValidationError, match="maximum allowed size"):
        preview_file(big_csv, max_size_bytes=5)


def test_header_only_zero_row_csv_loads_safely(tmp_path: Path, stage2_env: tuple[Path, Path]) -> None:
    db_file, uploads_dir = stage2_env
    header_only = tmp_path / "empty_records.csv"
    header_only.write_text("supplier_id,supplier_name,country\n", encoding="utf-8")

    res = ingest_and_profile_file(
        header_only,
        logical_name="Empty Header Dataset",
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    assert res.profile.row_count == 0
    assert res.profile.column_count == 3
    assert all(c.missing_pct == 0.0 for c in res.profile.columns)


def test_version_protection_inheritance_and_immutability(stage2_env: tuple[Path, Path]) -> None:
    db_file, uploads_dir = stage2_env
    src_v1 = SAMPLE_DATASETS_DIR / "suppliers.csv"
    src_v2 = SAMPLE_DATASETS_DIR / "suppliers_v2.csv"
    orig_v1_hash = compute_sha256(src_v1)

    res_v1 = ingest_and_profile_file(
        src_v1,
        logical_name="Suppliers",
        is_demo_data=True,
        uploaded_by=1,
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    assert res_v1.version_number == 1
    assert compute_sha256(res_v1.stored_filepath) == orig_v1_hash

    # Edit metadata and Data Dictionary on v1 to verify inheritance to v2
    with transaction(db_file) as conn:
        conn.execute(
            "UPDATE metadata SET business_owner = 'Procurement Lead', department = 'Global Sourcing' WHERE dataset_id = ?",
            (res_v1.dataset_id,),
        )
    cols_v1 = get_data_dictionary(res_v1.dataset_id, db_path=db_file)
    country_col = next(c for c in cols_v1 if c["column_name"] == "country")
    update_data_dictionary_column(
        dataset_id=res_v1.dataset_id,
        column_id=country_col["column_id"],
        business_description="ISO canonical supplier headquarters country.",
        is_required=True,
        updated_by=1,
        db_path=db_file,
    )

    # Uploading again without confirm_new_version must block overwrite
    with pytest.raises(DuplicateDatasetError):
        ingest_and_profile_file(
            src_v2,
            logical_name="Suppliers",
            confirm_new_version=False,
            db_path=db_file,
            uploads_dir=uploads_dir,
        )

    # Confirming new version creates v2, preserves v1, and inherits metadata + dictionary
    res_v2 = ingest_and_profile_file(
        src_v2,
        logical_name="Suppliers",
        confirm_new_version=True,
        is_demo_data=True,
        uploaded_by=1,
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    assert res_v2.version_number == 2
    assert res_v2.inherited_from_version_id == res_v1.dataset_id

    versions = get_version_history(res_v1.logical_dataset_id, db_path=db_file)
    assert [v["version_number"] for v in versions] == [2, 1]
    assert versions[0]["is_current"] == 1
    assert versions[1]["is_current"] == 0

    v2_details = get_dataset_details(res_v2.dataset_id, db_path=db_file)
    assert v2_details is not None
    assert v2_details["metadata"]["business_owner"] == "Procurement Lead"
    assert v2_details["metadata"]["department"] == "Global Sourcing"
    v2_country = next(c for c in v2_details["columns"] if c["column_name"] == "country")
    assert v2_country["business_description"] == "ISO canonical supplier headquarters country."
    assert v2_country["is_required"] == 1

    # Original sample file untouched and read_rows_by_indices works read-only
    assert compute_sha256(src_v1) == orig_v1_hash
    sampled = read_rows_by_indices(res_v1.stored_filepath, [6, 14])
    assert list(sampled["_row_number"]) == [7, 15]

    existing = check_existing_logical_dataset("Suppliers", db_path=db_file)
    assert existing is not None and len(existing["versions"]) == 2


def test_ingest_uploaded_bytes_for_streamlit_uploads(stage2_env: tuple[Path, Path]) -> None:
    db_file, uploads_dir = stage2_env
    raw = (SAMPLE_DATASETS_DIR / "product_categories.csv").read_bytes()
    res = ingest_uploaded_bytes(
        "product_categories.csv",
        raw,
        logical_name="Product Categories",
        is_demo_data=True,
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    assert res.profile.row_count == 10
    assert "brand_group" in res.profile.constant_columns
    # Verify only the single persisted copy remains in uploads_dir (staging temp deleted)
    assert len(list(uploads_dir.glob("*"))) == 1


def _write_minimal_biff2_xls(target_path: Path) -> None:
    """Create a valid binary BIFF2 .xls fixture in pure Python for test-only xlrd verification."""
    def rec(opcode: int, payload: bytes) -> bytes:
        return struct.pack("<HH", opcode, len(payload)) + payload

    def label_cell(row: int, col: int, text: str) -> bytes:
        encoded = text.encode("cp1252")
        return rec(0x0004, struct.pack("<HH3sB", row, col, b"\x00\x00\x00", len(encoded)) + encoded)

    def number_cell(row: int, col: int, val: float) -> bytes:
        return rec(0x0003, struct.pack("<HH3sd", row, col, b"\x00\x00\x00", val))

    stream = b"".join([
        rec(0x0009, struct.pack("<HH", 0x0002, 0x0010)),  # BOF (BIFF2 worksheet)
        rec(0x0042, struct.pack("<H", 1252)),             # CODEPAGE cp1252
        rec(0x0000, struct.pack("<HHHH", 0, 4, 0, 3)),    # DIMENSIONS
        label_cell(0, 0, "plant_id"),
        label_cell(0, 1, "plant_name"),
        label_cell(0, 2, "capacity_tons"),
        label_cell(1, 0, "PLT-001"),
        label_cell(1, 1, "Zurich Cocoa Refinery"),
        number_cell(1, 2, 1400.0),
        label_cell(2, 0, "PLT-002"),
        label_cell(2, 1, "Munich Bakery Complex"),
        number_cell(2, 2, 2100.0),
        label_cell(3, 0, "PLT-003"),
        label_cell(3, 1, "Rotterdam Biscuit Plant"),
        number_cell(3, 2, 1850.0),
        rec(0x000A, b""),                                 # EOF
    ])
    target_path.write_bytes(stream)


def test_valid_binary_xls_sheet_discovery_preview_and_profiling(
    tmp_path: Path, stage2_env: tuple[Path, Path]
) -> None:
    db_file, uploads_dir = stage2_env
    xls_path = tmp_path / "legacy_plants.xls"
    _write_minimal_biff2_xls(xls_path)

    sheets = list_excel_sheets(xls_path)
    assert sheets == ["Sheet 1"]

    prev = preview_file(xls_path, sheet_name="Sheet 1")
    assert prev.file_extension == ".xls"
    assert prev.row_count == 3
    assert prev.column_count == 3
    assert prev.columns == ["plant_id", "plant_name", "capacity_tons"]

    res = ingest_and_profile_file(
        xls_path,
        logical_name="Legacy Plants XLS",
        sheet_name="Sheet 1",
        db_path=db_file,
        uploads_dir=uploads_dir,
    )
    assert res.profile.row_count == 3
    assert res.profile.business_key_columns == ["plant_id"]
    cols = {c["column_name"]: c for c in get_data_dictionary(res.dataset_id, db_path=db_file)}
    assert cols["plant_id"]["detected_dtype"] == "ID"
    assert cols["capacity_tons"]["detected_dtype"] == "Numeric"
    assert cols["capacity_tons"]["min_value"] == "1400"
    assert cols["capacity_tons"]["max_value"] == "2100"
