"""Verify all generated SnackSphere Foods datasets against data/expected_issues.json."""

from __future__ import annotations

import difflib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from core.config import DATA_DIR, SAMPLE_DATASETS_DIR

EXPECTED_ISSUES_PATH = DATA_DIR / "expected_issues.json"

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PRODUCT_ID_RE = re.compile(r"^PRD-\d{4}$")

COUNTRY_ALIASES: dict[str, str] = {
    "USA": "United States",
    "U.S.A.": "United States",
    "US": "United States",
    "UK": "United Kingdom",
    "U.K.": "United Kingdom",
    "DE": "Germany",
    "CH": "Switzerland",
    "NL": "Netherlands",
}

UNIT_ALIASES: dict[str, str] = {
    "KG": "kg",
    "Kilograms": "kg",
    "Kilogram": "kg",
}


def _load_dataset(sample_dir: Path, filename: str, sheet_name: str | None = None) -> tuple[pd.DataFrame, list[str]]:
    path = sample_dir / filename
    if not path.exists():
        raise FileNotFoundError(f"Missing sample dataset: {path}")
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, keep_default_na=True), []
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        sheets = list(wb.sheetnames)
    finally:
        wb.close()
    target_sheet = sheet_name or sheets[0]
    df = pd.read_excel(path, sheet_name=target_sheet, engine="openpyxl")
    return df, sheets


def _is_missing_mask(series: pd.Series) -> pd.Series:
    return series.isna() | (series.astype(str).str.strip() == "")


def _parse_date_safe(val: str) -> datetime | None:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(val.strip(), fmt)
        except ValueError:
            continue
    return None


def _detect_issues_for_dataset(
    filename: str,
    df: pd.DataFrame,
    meta: dict[str, Any],
    loaded_frames: dict[str, pd.DataFrame],
    manifest_datasets: dict[str, Any],
) -> list[dict[str, Any]]:
    """Run deterministic Stage 1 inspection rules directly on raw files."""
    detected: list[dict[str, Any]] = []
    n_rows = len(df)
    bkeys: list[str] = meta.get("business_key_columns", [])

    # 1. Completeness
    for col in df.columns:
        miss = _is_missing_mask(df[col])
        miss_indices = [int(i) for i in df.index[miss].tolist()]
        if not miss_indices:
            continue
        if len(miss_indices) == n_rows:
            detected.append(
                {
                    "rule_code": "COMP_EMPTY_COL",
                    "dimension": "Completeness",
                    "column": col,
                    "affected_row_count": len(miss_indices),
                    "row_indices": miss_indices,
                }
            )
        else:
            rule_code = "COMP_REQ_NULL" if filename == "suppliers.csv" and col == "country" else "COMP_NULL"
            detected.append(
                {
                    "rule_code": rule_code,
                    "dimension": "Completeness",
                    "column": col,
                    "affected_row_count": len(miss_indices),
                    "row_indices": miss_indices,
                }
            )

    # 2. Uniqueness: Exact row duplicates
    exact_dup = df.duplicated(keep=False)
    if exact_dup.any():
        idx = [int(i) for i in df.index[exact_dup].tolist()]
        detected.append(
            {
                "rule_code": "UNIQ_EXACT_ROW",
                "dimension": "Uniqueness",
                "column": None,
                "affected_row_count": len(idx),
                "row_indices": idx,
            }
        )

    # 3. Uniqueness: Single or Composite Business Key duplicates
    if len(bkeys) == 1:
        key_col = bkeys[0]
        non_null = ~_is_missing_mask(df[key_col])
        dup_mask = non_null & df[key_col].duplicated(keep=False)
        if dup_mask.any():
            idx = [int(i) for i in df.index[dup_mask].tolist()]
            detected.append(
                {
                    "rule_code": "UNIQ_DUP_ID",
                    "dimension": "Uniqueness",
                    "column": key_col,
                    "affected_row_count": len(idx),
                    "row_indices": idx,
                }
            )
    elif len(bkeys) > 1:
        non_null_all = pd.Series(True, index=df.index)
        for kc in bkeys:
            non_null_all &= ~_is_missing_mask(df[kc])
        dup_mask = non_null_all & df.duplicated(subset=bkeys, keep=False)
        if dup_mask.any():
            idx = [int(i) for i in df.index[dup_mask].tolist()]
            detected.append(
                {
                    "rule_code": "UNIQ_COMPOSITE_DUP",
                    "dimension": "Uniqueness",
                    "column": ",".join(bkeys),
                    "affected_row_count": len(idx),
                    "row_indices": idx,
                }
            )

    # 4. Uniqueness: Fuzzy entity duplicates on entity name columns
    for col in df.columns:
        if col in ("supplier_name",):
            non_null = df[~_is_missing_mask(df[col])]
            names = non_null[col].astype(str).tolist()
            if len(names) >= 2:
                lower_names = [n.strip().lower() for n in names]
                vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4))
                mat = vec.fit_transform(lower_names)
                sim = cosine_similarity(mat)
                fuzzy_indices: set[int] = set()
                orig_idx = non_null.index.tolist()
                for i in range(len(lower_names)):
                    for j in range(i + 1, len(lower_names)):
                        if lower_names[i] != lower_names[j]:
                            seq_ratio = difflib.SequenceMatcher(None, lower_names[i], lower_names[j]).ratio()
                            if max(float(sim[i, j]), seq_ratio) >= 0.85:
                                fuzzy_indices.add(int(orig_idx[i]))
                                fuzzy_indices.add(int(orig_idx[j]))
                if fuzzy_indices:
                    sorted_idx = sorted(fuzzy_indices)
                    detected.append(
                        {
                            "rule_code": "UNIQ_FUZZY_ENTITY",
                            "dimension": "Uniqueness",
                            "column": col,
                            "affected_row_count": len(sorted_idx),
                            "row_indices": sorted_idx,
                        }
                    )

    # 5. Validity: Email format
    for col in df.columns:
        if "email" in col.lower():
            non_null = ~_is_missing_mask(df[col])
            bad = non_null & ~df[col].astype(str).str.strip().str.match(EMAIL_RE)
            if bad.any():
                idx = [int(i) for i in df.index[bad].tolist()]
                detected.append(
                    {
                        "rule_code": "VAL_EMAIL_FMT",
                        "dimension": "Validity",
                        "column": col,
                        "affected_row_count": len(idx),
                        "row_indices": idx,
                    }
                )

    # 6. Validity & Consistency: Date columns
    date_cols = [c for c in df.columns if "date" in c.lower()]
    for col in date_cols:
        non_null_idx = df.index[~_is_missing_mask(df[col])].tolist()
        unparseable: list[int] = []
        non_iso: list[int] = []
        for i in non_null_idx:
            raw = str(df.at[i, col]).strip()
            parsed = _parse_date_safe(raw)
            if parsed is None:
                unparseable.append(int(i))
            elif not ISO_DATE_RE.match(raw):
                non_iso.append(int(i))
        if unparseable:
            detected.append(
                {
                    "rule_code": "VAL_DATE_PARSE",
                    "dimension": "Validity",
                    "column": col,
                    "affected_row_count": len(unparseable),
                    "row_indices": sorted(unparseable),
                }
            )
        if non_iso:
            detected.append(
                {
                    "rule_code": "CONS_DATE_FORMAT",
                    "dimension": "Consistency",
                    "column": col,
                    "affected_row_count": len(non_iso),
                    "row_indices": sorted(non_iso),
                }
            )

    if {"production_date", "expiry_date"}.issubset(df.columns):
        bad_order: list[int] = []
        for i in df.index:
            p = _parse_date_safe(str(df.at[i, "production_date"]))
            e = _parse_date_safe(str(df.at[i, "expiry_date"]))
            if p is not None and e is not None and e < p:
                bad_order.append(int(i))
        if bad_order:
            detected.append(
                {
                    "rule_code": "VAL_DATE_ORDER",
                    "dimension": "Validity",
                    "column": "expiry_date",
                    "affected_row_count": len(bad_order),
                    "row_indices": sorted(bad_order),
                }
            )

    # 7. Validity: Numeric bounds & product_id regex
    positive_only_cols = {"unit_weight_g", "shelf_life_days", "credit_limit_usd", "quantity", "batch_qty_kg"}
    for col in df.columns:
        if col in positive_only_cols:
            vals = pd.to_numeric(df[col], errors="coerce")
            bad = vals.notna() & (vals <= 0)
            if bad.any():
                idx = [int(i) for i in df.index[bad].tolist()]
                detected.append(
                    {
                        "rule_code": "VAL_NUM_RANGE",
                        "dimension": "Validity",
                        "column": col,
                        "affected_row_count": len(idx),
                        "row_indices": idx,
                    }
                )
        elif col == "percentage_share":
            vals = pd.to_numeric(df[col], errors="coerce")
            bad = vals.notna() & ((vals < 0) | (vals > 100))
            if bad.any():
                idx = [int(i) for i in df.index[bad].tolist()]
                detected.append(
                    {
                        "rule_code": "VAL_NUM_RANGE",
                        "dimension": "Validity",
                        "column": col,
                        "affected_row_count": len(idx),
                        "row_indices": idx,
                    }
                )
        elif col == "product_id":
            non_null = ~_is_missing_mask(df[col])
            bad = non_null & ~df[col].astype(str).str.strip().str.match(PRODUCT_ID_RE)
            if bad.any():
                idx = [int(i) for i in df.index[bad].tolist()]
                detected.append(
                    {
                        "rule_code": "VAL_ID_PATTERN",
                        "dimension": "Validity",
                        "column": col,
                        "affected_row_count": len(idx),
                        "row_indices": idx,
                    }
                )

    # 8. Consistency: Country, Unit, and Casing/Whitespace
    if "country" in df.columns:
        non_null = ~_is_missing_mask(df["country"])
        bad = non_null & df["country"].astype(str).str.strip().isin(COUNTRY_ALIASES.keys())
        if bad.any():
            idx = [int(i) for i in df.index[bad].tolist()]
            detected.append(
                {
                    "rule_code": "CONS_COUNTRY_VARIANT",
                    "dimension": "Consistency",
                    "column": "country",
                    "affected_row_count": len(idx),
                    "row_indices": idx,
                }
            )

    if "unit_of_measure" in df.columns:
        non_null = ~_is_missing_mask(df["unit_of_measure"])
        bad = non_null & df["unit_of_measure"].astype(str).str.strip().isin(UNIT_ALIASES.keys())
        if bad.any():
            idx = [int(i) for i in df.index[bad].tolist()]
            detected.append(
                {
                    "rule_code": "CONS_UNIT_VARIANT",
                    "dimension": "Consistency",
                    "column": "unit_of_measure",
                    "affected_row_count": len(idx),
                    "row_indices": idx,
                }
            )

    for col in ("product_name", "parent_segment"):
        if col in df.columns:
            non_null_idx = df.index[~_is_missing_mask(df[col])].tolist()
            clusters: dict[str, dict[str, list[int]]] = {}
            for i in non_null_idx:
                raw = str(df.at[i, col])
                norm = re.sub(r"\s+", " ", raw.strip().lower())
                clusters.setdefault(norm, {}).setdefault(raw, []).append(int(i))
            inconsistent_idx: list[int] = []
            for raw_map in clusters.values():
                if len(raw_map) > 1:
                    counts = sorted(((len(idxs), raw) for raw, idxs in raw_map.items()), reverse=True)
                    if counts[0][0] > counts[1][0]:
                        majority_raw = counts[0][1]
                        for raw, idxs in raw_map.items():
                            if raw != majority_raw:
                                inconsistent_idx.extend(idxs)
                    else:
                        for idxs in raw_map.values():
                            inconsistent_idx.extend(idxs)
            if inconsistent_idx:
                sorted_idx = sorted(inconsistent_idx)
                detected.append(
                    {
                        "rule_code": "CONS_CASE_WHITESPACE",
                        "dimension": "Consistency",
                        "column": col,
                        "affected_row_count": len(sorted_idx),
                        "row_indices": sorted_idx,
                    }
                )

    # 9. Referential Integrity against expected parent datasets
    for exp_issue in meta.get("expected_issues", []):
        if exp_issue["rule_code"] != "REF_ORPHAN_FK":
            continue
        fk_col = exp_issue["column"]
        parent_name = exp_issue["parent_dataset"]
        parent_col = exp_issue["parent_column"]
        parent_df = loaded_frames[parent_name]
        parent_keys = set(parent_df.loc[~_is_missing_mask(parent_df[parent_col]), parent_col].astype(str).str.strip())
        non_null = ~_is_missing_mask(df[fk_col])
        orphan_mask = non_null & ~df[fk_col].astype(str).str.strip().isin(parent_keys)
        idx = [int(i) for i in df.index[orphan_mask].tolist()]
        if idx:
            detected.append(
                {
                    "rule_code": "REF_ORPHAN_FK",
                    "dimension": "Referential Integrity",
                    "column": fk_col,
                    "affected_row_count": len(idx),
                    "row_indices": idx,
                }
            )

    return detected


def verify_sample_suite(
    sample_dir: Path | None = None,
    manifest_path: Path | None = None,
) -> dict[str, Any]:
    """Compare actual detected issues across all sample files against expected_issues.json."""
    target_dir = sample_dir or SAMPLE_DATASETS_DIR
    target_manifest = manifest_path or EXPECTED_ISSUES_PATH
    manifest = json.loads(target_manifest.read_text(encoding="utf-8"))

    loaded_frames: dict[str, pd.DataFrame] = {}
    sheet_lists: dict[str, list[str]] = {}
    for fname, meta in manifest["datasets"].items():
        df, sheets = _load_dataset(target_dir, fname, meta.get("sheet_name"))
        loaded_frames[fname] = df
        sheet_lists[fname] = sheets

    mismatches: list[str] = []
    summary_rows: list[dict[str, Any]] = []

    for fname, meta in manifest["datasets"].items():
        df = loaded_frames[fname]
        if len(df) != meta["row_count"] or len(df.columns) != meta["column_count"]:
            mismatches.append(
                f"{fname}: shape mismatch expected ({meta['row_count']}, {meta['column_count']}) "
                f"got ({len(df)}, {len(df.columns)})"
            )
        if "expected_sheets" in meta and sheet_lists[fname] != meta["expected_sheets"]:
            mismatches.append(
                f"{fname}: sheets mismatch expected {meta['expected_sheets']} got {sheet_lists[fname]}"
            )
        for const_col in meta.get("constant_columns", []):
            if df[const_col].nunique(dropna=True) != 1:
                mismatches.append(f"{fname}: expected constant column '{const_col}'")

        actual_issues = _detect_issues_for_dataset(fname, df, meta, loaded_frames, manifest["datasets"])
        expected_issues = meta["expected_issues"]

        actual_map = {(i["rule_code"], i["column"]): i for i in actual_issues}
        expected_map = {(i["rule_code"], i["column"]): i for i in expected_issues}

        if set(actual_map.keys()) != set(expected_map.keys()):
            mismatches.append(
                f"{fname}: rule set mismatch. Expected={sorted(expected_map.keys())}, Actual={sorted(actual_map.keys())}"
            )
        else:
            for key, exp in expected_map.items():
                act = actual_map[key]
                if act["affected_row_count"] != exp["affected_row_count"] or act["row_indices"] != exp["row_indices"]:
                    mismatches.append(
                        f"{fname} {key}: expected count={exp['affected_row_count']} idx={exp['row_indices']}, "
                        f"got count={act['affected_row_count']} idx={act['row_indices']}"
                    )

        summary_rows.append(
            {
                "dataset": fname,
                "rows": len(df),
                "cols": len(df.columns),
                "expected_issues": len(expected_issues),
                "actual_issues": len(actual_issues),
            }
        )

    return {
        "total_datasets": len(manifest["datasets"]),
        "mismatches": mismatches,
        "summary": summary_rows,
        "passed": len(mismatches) == 0,
    }


if __name__ == "__main__":
    result = verify_sample_suite()
    for row in result["summary"]:
        print(
            f"[OK] {row['dataset']:34s} | rows={row['rows']:3d} | cols={row['cols']:2d} | "
            f"expected={row['expected_issues']} | actual={row['actual_issues']}"
        )
    if not result["passed"]:
        print("MISMATCHES FOUND:")
        for err in result["mismatches"]:
            print(f"  - {err}")
        raise SystemExit(1)
    print(f"All {result['total_datasets']} datasets verified against expected_issues.json with 0 mismatches.")
