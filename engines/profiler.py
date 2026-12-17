"""Automated data profiling, semantic type detection, and privacy-safe Data Dictionary."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ID_VALUE_RE = re.compile(r"^[A-Za-z]{2,8}[-_]\d{2,8}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLASH_DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")

BOOLEAN_VALUE_SETS: tuple[set[str], ...] = (
    {"yes", "no"},
    {"true", "false"},
    {"y", "n"},
    {"1", "0"},
    {"t", "f"},
)

DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d")


@dataclass(frozen=True)
class ColumnProfile:
    """Profiled statistics and Data Dictionary attributes for a single column."""

    column_order: int
    column_name: str
    detected_dtype: str
    semantic_type: str
    total_count: int
    non_null_count: int
    missing_count: int
    missing_pct: float
    unique_count: int
    duplicate_freq: int
    min_value: str | None
    max_value: str | None
    is_empty_column: bool
    is_constant_column: bool
    is_potential_id: bool
    is_business_key: bool
    key_order: int | None
    is_required: bool
    example_format: str
    business_description: str


@dataclass(frozen=True)
class DatasetProfile:
    """Full dataset profiling report and suggested business keys."""

    row_count: int
    column_count: int
    empty_columns: list[str]
    constant_columns: list[str]
    potential_id_columns: list[str]
    date_columns: list[str]
    numeric_columns: list[str]
    text_columns: list[str]
    business_key_columns: list[str]
    columns: list[ColumnProfile]


def _missing_mask(series: pd.Series) -> pd.Series:
    """Identify null or whitespace-only cells safely under pandas 3.x."""
    is_na = series.isna()
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return is_na
    as_str = series.astype("string").str.strip()
    return is_na | (as_str == "")


def _parse_dates(values: list[str]) -> tuple[list[datetime], int]:
    """Attempt parsing string values into datetimes across standard enterprise formats."""
    parsed: list[datetime] = []
    for val in values:
        s = val.strip()
        for fmt in DATE_FORMATS:
            try:
                parsed.append(datetime.strptime(s, fmt))
                break
            except ValueError:
                continue
    return parsed, len(values)


def _detect_column_dtype(col_name: str, series: pd.Series) -> tuple[str, str | None, str | None]:
    """Detect logical data type and applicable min/max bounds."""
    non_null_mask = ~_missing_mask(series)
    non_null = series[non_null_mask]
    if len(non_null) == 0:
        return "Empty", None, None

    lower_name = col_name.lower()

    # Numeric detection (native numeric or numeric-castable non-ID strings)
    if pd.api.types.is_bool_dtype(series):
        return "Boolean", None, None

    if pd.api.types.is_numeric_dtype(series):
        numeric_vals = pd.to_numeric(non_null, errors="coerce").dropna()
        if len(numeric_vals) > 0:
            # Check if 0/1 boolean flag column
            distinct_vals = set(numeric_vals.unique().tolist())
            if distinct_vals.issubset({0, 1}) and ("flag" in lower_name or lower_name.startswith("is_")):
                return "Boolean", None, None
            min_v = _format_number(float(numeric_vals.min()))
            max_v = _format_number(float(numeric_vals.max()))
            return "Numeric", min_v, max_v

    str_vals = [str(v).strip() for v in non_null.tolist()]
    distinct_lower = {v.lower() for v in str_vals}

    # Boolean text values
    if any(distinct_lower.issubset(bset) for bset in BOOLEAN_VALUE_SETS) and (
        len(distinct_lower) <= 2
    ):
        return "Boolean", None, None

    # Email detection
    email_hits = sum(1 for v in str_vals if "@" in v and EMAIL_RE.match(v))
    if "email" in lower_name or (len(str_vals) > 0 and email_hits / len(str_vals) >= 0.5):
        return "Email", None, None

    # Date detection
    if "date" in lower_name or pd.api.types.is_datetime64_any_dtype(series):
        parsed, total = _parse_dates(str_vals)
        if parsed and (len(parsed) / total >= 0.5 or "date" in lower_name):
            return "Date", min(parsed).strftime("%Y-%m-%d"), max(parsed).strftime("%Y-%m-%d")
    else:
        parsed, total = _parse_dates(str_vals[:100])
        if total > 0 and len(parsed) / total >= 0.85:
            all_parsed, _ = _parse_dates(str_vals)
            if all_parsed:
                return "Date", min(all_parsed).strftime("%Y-%m-%d"), max(all_parsed).strftime("%Y-%m-%d")

    # Numeric strings (e.g., mixed text/numbers)
    if "id" not in lower_name and "code" not in lower_name:
        coerced = pd.to_numeric(pd.Series(str_vals), errors="coerce")
        if coerced.notna().mean() >= 0.85:
            valid_nums = coerced.dropna()
            return "Numeric", _format_number(float(valid_nums.min())), _format_number(float(valid_nums.max()))

    # ID detection
    id_name_hint = (
        lower_name == "id"
        or lower_name.endswith("_id")
        or lower_name.endswith("_code")
        or lower_name.endswith("_key")
    )
    id_pattern_hits = sum(1 for v in str_vals if ID_VALUE_RE.match(v))
    if id_name_hint or (len(str_vals) > 0 and id_pattern_hits / len(str_vals) >= 0.7):
        return "ID", None, None

    return "Text", None, None


def _format_number(value: float) -> str:
    """Format numeric bounds cleanly without trailing .0 on exact integers."""
    if np.isfinite(value) and value.is_integer():
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _detect_semantic_type(col_name: str, detected_dtype: str, unique_count: int, non_null_count: int) -> str:
    """Infer business semantic type from column name, data type, and cardinality."""
    lower = col_name.lower()
    if detected_dtype == "Empty":
        return "Empty / Unpopulated"
    if detected_dtype == "ID":
        return "Business Identifier"
    if detected_dtype == "Email":
        return "Email Address"
    if detected_dtype == "Date":
        return "Calendar Date"
    if detected_dtype == "Boolean":
        return "Boolean Flag"
    if detected_dtype == "Numeric":
        if any(tok in lower for tok in ("price", "amount", "cost", "usd", "eur", "credit", "tax")):
            return "Monetary Amount"
        if any(tok in lower for tok in ("qty", "quantity", "weight", "temp", "days", "capacity", "share", "pct", "percent")):
            return "Measure / Quantity"
        return "Numeric Metric"

    # Text semantic classification
    if "country" in lower or "nation" in lower:
        return "Geographic Country"
    if "city" in lower or "region" in lower or "address" in lower:
        return "Geographic Location"
    if any(tok in lower for tok in ("unit", "uom", "measure")):
        return "Unit of Measure"
    if any(tok in lower for tok in ("status", "channel", "segment", "category", "allergen", "cert", "group")):
        return "Category / Attribute"
    if any(tok in lower for tok in ("name", "account", "title")):
        return "Entity Name"
    if non_null_count > 0 and unique_count <= max(12, int(non_null_count * 0.25)):
        return "Category / Attribute"
    return "Free Text"


def _mask_id_pattern(sample_val: str) -> str:
    """Convert a sample ID into a non-identifying structural mask (e.g., SUP-0001 -> AAA-####)."""
    masked_chars: list[str] = []
    for ch in sample_val.strip():
        if ch.isalpha():
            masked_chars.append("A" if ch.isupper() else "a")
        elif ch.isdigit():
            masked_chars.append("#")
        else:
            masked_chars.append(ch)
    return "".join(masked_chars)


def _build_privacy_safe_example_format(
    detected_dtype: str,
    semantic_type: str,
    series: pd.Series,
    min_value: str | None,
    max_value: str | None,
    unique_count: int,
) -> str:
    """Generate a structural format descriptor without exposing raw sensitive cell values."""
    non_null = series[~_missing_mask(series)]
    if detected_dtype == "Empty" or len(non_null) == 0:
        return "Unpopulated (100% null)"

    if detected_dtype == "Email":
        return "***@***.tld (email)"

    str_vals = [str(v).strip() for v in non_null.tolist()]

    if detected_dtype == "ID":
        masks = [_mask_id_pattern(v) for v in str_vals[:200]]
        dominant_mask = pd.Series(masks).mode().iloc[0]
        return f"Pattern: {dominant_mask}"

    if detected_dtype == "Date":
        iso_hits = sum(1 for v in str_vals if ISO_DATE_RE.match(v))
        slash_hits = sum(1 for v in str_vals if SLASH_DATE_RE.match(v))
        if iso_hits == len(str_vals):
            return "YYYY-MM-DD"
        if slash_hits == len(str_vals):
            return "DD/MM/YYYY"
        if iso_hits > 0 and slash_hits > 0:
            return "Mixed (YYYY-MM-DD / DD/MM/YYYY)"
        return "Date string (e.g., YYYY-MM-DD)"

    if detected_dtype == "Boolean":
        distinct_count = len({v.lower() for v in str_vals})
        return f"Boolean indicator ({distinct_count} states)"

    if detected_dtype == "Numeric":
        numeric_vals = pd.to_numeric(non_null, errors="coerce").dropna()
        if len(numeric_vals) > 0:
            is_int = bool((numeric_vals % 1 == 0).all())
            kind = "Integer" if is_int else "Decimal"
            if min_value is not None and max_value is not None:
                return f"{kind} (range: {min_value} .. {max_value})"
            return kind
        return "Numeric"

    if semantic_type == "Geographic Country":
        return f"Country label ({unique_count} distinct)"
    if semantic_type == "Category / Attribute":
        return f"Controlled category ({unique_count} distinct)"
    if semantic_type == "Unit of Measure":
        return f"Unit label ({unique_count} distinct)"

    lengths = [len(v) for v in str_vals[:500]]
    avg_len = int(round(sum(lengths) / len(lengths))) if lengths else 0
    word_counts = [len(v.split()) for v in str_vals[:500]]
    avg_words = max(1, int(round(sum(word_counts) / len(word_counts)))) if word_counts else 1
    return f"Text (avg {avg_len} chars, ~{avg_words} words)"


def _suggest_business_keys(
    dataset_name: str,
    col_names: list[str],
    potential_ids: list[str],
    dtypes_map: dict[str, str],
    uniqueness_ratios: dict[str, float],
) -> list[str]:
    """Suggest single or composite business key columns using structural heuristics."""
    if not potential_ids:
        return []

    lower_ds = dataset_name.lower()
    is_mapping_hint = any(tok in lower_ds for tok in ("mapping", "bom", "xref", "bridge", "link"))
    surrogate_prefix_hints = ("mapping_id", "bom_id", "link_id", "xref_id")

    fk_candidates = [
        c for c in potential_ids
        if c.lower().endswith("_id") and c.lower() not in surrogate_prefix_hints
    ]
    if is_mapping_hint and len(fk_candidates) >= 2:
        return fk_candidates[:2]

    # Prefer ID matching dataset name stem (e.g., suppliers -> supplier_id)
    stem_tokens = [tok.rstrip("s") for tok in re.split(r"[^a-z0-9]+", lower_ds) if len(tok) >= 3]
    for col in potential_ids:
        col_low = col.lower()
        if any(tok in col_low for tok in stem_tokens):
            return [col]

    # Otherwise pick the highest-uniqueness ID column
    ranked = sorted(potential_ids, key=lambda c: uniqueness_ratios.get(c, 0.0), reverse=True)
    return [ranked[0]]


def _suggest_required_flag(
    col_name: str,
    detected_dtype: str,
    is_business_key: bool,
    is_empty: bool,
    missing_pct: float,
) -> bool:
    """Suggest whether a column should be treated as required for Completeness scoring."""
    if is_empty:
        return False
    if is_business_key or detected_dtype == "ID":
        return True
    lower = col_name.lower()
    core_hints = (
        "name",
        "country",
        "date",
        "quantity",
        "qty",
        "status",
        "email",
        "category",
        "allergen",
    )
    if any(tok in lower for tok in core_hints) and missing_pct < 40.0:
        return True
    return missing_pct == 0.0


def profile_dataframe(
    df: pd.DataFrame,
    dataset_name: str = "Dataset",
    inherited_column_prefs: dict[str, dict[str, Any]] | None = None,
) -> DatasetProfile:
    """Profile all columns in a DataFrame and produce a privacy-safe Data Dictionary."""
    row_count = int(len(df))
    col_count = int(len(df.columns))
    prefs = inherited_column_prefs or {}

    preliminary: list[dict[str, Any]] = []
    potential_ids: list[str] = []
    dtypes_map: dict[str, str] = {}
    uniqueness_ratios: dict[str, float] = {}

    for order_idx, col_name in enumerate(df.columns, start=1):
        series = df[col_name]
        col_str = str(col_name)
        miss_mask = _missing_mask(series)
        missing_count = int(miss_mask.sum())
        non_null_count = int(row_count - missing_count)
        missing_pct = round((missing_count / row_count) * 100.0, 2) if row_count > 0 else 0.0

        non_null_series = series[~miss_mask]
        if non_null_count > 0:
            # Normalize strings only for counting exact distinct values cleanly
            if pd.api.types.is_numeric_dtype(non_null_series) or pd.api.types.is_bool_dtype(non_null_series):
                val_counts = non_null_series.value_counts()
            else:
                val_counts = non_null_series.astype("string").str.strip().value_counts()
            unique_count = int(len(val_counts))
            duplicate_freq = int(val_counts[val_counts > 1].sum())
        else:
            unique_count = 0
            duplicate_freq = 0

        detected_dtype, min_val, max_val = _detect_column_dtype(col_str, series)
        semantic_type = _detect_semantic_type(col_str, detected_dtype, unique_count, non_null_count)
        is_empty = row_count > 0 and non_null_count == 0
        is_constant = row_count > 0 and non_null_count > 0 and unique_count == 1
        is_potential_id = detected_dtype == "ID"

        if is_potential_id:
            potential_ids.append(col_str)
        dtypes_map[col_str] = detected_dtype
        uniqueness_ratios[col_str] = (unique_count / non_null_count) if non_null_count > 0 else 0.0

        example_fmt = _build_privacy_safe_example_format(
            detected_dtype=detected_dtype,
            semantic_type=semantic_type,
            series=series,
            min_value=min_val,
            max_value=max_val,
            unique_count=unique_count,
        )

        preliminary.append(
            {
                "column_order": order_idx,
                "column_name": col_str,
                "detected_dtype": detected_dtype,
                "semantic_type": semantic_type,
                "total_count": row_count,
                "non_null_count": non_null_count,
                "missing_count": missing_count,
                "missing_pct": missing_pct,
                "unique_count": unique_count,
                "duplicate_freq": duplicate_freq,
                "min_value": min_val,
                "max_value": max_val,
                "is_empty_column": is_empty,
                "is_constant_column": is_constant,
                "is_potential_id": is_potential_id,
                "example_format": example_fmt,
            }
        )

    # Inherit explicit business key columns if provided and still present in schema
    inherited_keys = [
        c for c, cfg in sorted(
            ((col, p) for col, p in prefs.items() if p.get("is_business_key")),
            key=lambda item: item[1].get("key_order") or 999,
        )
        if c in dtypes_map
    ]
    if inherited_keys:
        business_keys = inherited_keys
    else:
        business_keys = _suggest_business_keys(
            dataset_name=dataset_name,
            col_names=[str(c) for c in df.columns],
            potential_ids=potential_ids,
            dtypes_map=dtypes_map,
            uniqueness_ratios=uniqueness_ratios,
        )

    key_order_map = {col: idx for idx, col in enumerate(business_keys, start=1)}

    columns: list[ColumnProfile] = []
    empty_cols: list[str] = []
    constant_cols: list[str] = []
    date_cols: list[str] = []
    numeric_cols: list[str] = []
    text_cols: list[str] = []

    for item in preliminary:
        cname = item["column_name"]
        is_bkey = cname in key_order_map
        k_order = key_order_map.get(cname)
        col_pref = prefs.get(cname, {})

        is_req = (
            bool(col_pref["is_required"])
            if "is_required" in col_pref
            else _suggest_required_flag(
                cname,
                item["detected_dtype"],
                is_bkey,
                item["is_empty_column"],
                item["missing_pct"],
            )
        )
        desc = str(col_pref.get("business_description") or "")

        cp = ColumnProfile(
            column_order=item["column_order"],
            column_name=cname,
            detected_dtype=item["detected_dtype"],
            semantic_type=item["semantic_type"],
            total_count=item["total_count"],
            non_null_count=item["non_null_count"],
            missing_count=item["missing_count"],
            missing_pct=item["missing_pct"],
            unique_count=item["unique_count"],
            duplicate_freq=item["duplicate_freq"],
            min_value=item["min_value"],
            max_value=item["max_value"],
            is_empty_column=item["is_empty_column"],
            is_constant_column=item["is_constant_column"],
            is_potential_id=item["is_potential_id"],
            is_business_key=is_bkey,
            key_order=k_order,
            is_required=is_req,
            example_format=item["example_format"],
            business_description=desc,
        )
        columns.append(cp)

        if cp.is_empty_column:
            empty_cols.append(cname)
        if cp.is_constant_column:
            constant_cols.append(cname)
        if cp.detected_dtype == "Date":
            date_cols.append(cname)
        elif cp.detected_dtype == "Numeric":
            numeric_cols.append(cname)
        elif cp.detected_dtype == "Text":
            text_cols.append(cname)

    return DatasetProfile(
        row_count=row_count,
        column_count=col_count,
        empty_columns=empty_cols,
        constant_columns=constant_cols,
        potential_id_columns=potential_ids,
        date_columns=date_cols,
        numeric_columns=numeric_cols,
        text_columns=text_cols,
        business_key_columns=business_keys,
        columns=columns,
    )
