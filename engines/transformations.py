"""Configurable data transformation engine for DataBridge Stage 9.

Executes pure, reversible, non-destructive transformations on DataFrame copies,
with strict parameter validation, before/after previews, and explicit error
capture so invalid values are never silently discarded.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

SUPPORTED_TRANSFORMATION_TYPES = {
    "trim",
    "uppercase",
    "lowercase",
    "date_convert",
    "to_numeric",
    "string_to_number",
    "standardize_categorical",
    "lookup_replace",
    "concatenate",
    "split_column",
    "default_value",
    "null_handling",
}


def _is_missing(val: Any) -> bool:
    if val is None:
        return True
    try:
        if pd.isna(val):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(val, str) and val.strip() == ""


def validate_transformation_rules(
    rules: list[dict[str, Any]],
    available_columns: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Validate and normalize a list of transformation rules.

    Raises ``ValueError`` if any rule has invalid type or missing/invalid params.
    """
    if not isinstance(rules, list):
        raise ValueError("Transformation rules must be a list.")

    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(rules):
        if not isinstance(raw, dict):
            raise ValueError(f"Transformation rule at index {idx} must be a dict.")
        if not raw.get("enabled", True):
            continue
        rule_id = str(raw.get("rule_id") or f"TRF_{idx + 1:03d}").strip()
        ttype = str(raw.get("transformation_type", "")).strip().lower()
        if ttype not in SUPPORTED_TRANSFORMATION_TYPES:
            raise ValueError(
                f"Rule '{rule_id}' uses unsupported transformation_type '{ttype}'. "
                f"Supported: {sorted(SUPPORTED_TRANSFORMATION_TYPES)}"
            )

        target_col = str(raw.get("target_column", "")).strip()
        source_col = str(raw.get("source_column", "") or "").strip()
        source_cols = [str(c).strip() for c in (raw.get("source_columns") or []) if str(c).strip()]
        params = dict(raw.get("params") or {})

        if not target_col:
            raise ValueError(f"Rule '{rule_id}' requires 'target_column'.")

        if ttype == "concatenate":
            if len(source_cols) < 2:
                raise ValueError(f"Rule '{rule_id}' (concatenate) requires at least 2 'source_columns'.")
            if available_columns is not None:
                missing_srcs = [c for c in source_cols if c not in available_columns]
                if missing_srcs:
                    raise ValueError(f"Rule '{rule_id}' references unknown columns: {missing_srcs}")
        else:
            if not source_col:
                source_col = target_col
            if available_columns is not None and source_col not in available_columns and target_col not in available_columns:
                raise ValueError(f"Rule '{rule_id}' references unknown column '{source_col}'.")

        if ttype == "date_convert":
            out_fmt = str(params.get("output_format", "%Y-%m-%d")).strip()
            if not out_fmt or "%" not in out_fmt:
                raise ValueError(f"Rule '{rule_id}' (date_convert) requires a valid strftime 'output_format'.")
            params["output_format"] = out_fmt
        elif ttype in {"to_numeric", "string_to_number"}:
            subtype = str(params.get("target_subtype", "float")).strip().lower()
            if subtype not in {"float", "int"}:
                raise ValueError(f"Rule '{rule_id}' ({ttype}) 'target_subtype' must be 'float' or 'int'.")
            params["target_subtype"] = subtype
        elif ttype == "standardize_categorical":
            cmap = params.get("canonical_map")
            if not isinstance(cmap, dict) or not cmap:
                raise ValueError(f"Rule '{rule_id}' (standardize_categorical) requires non-empty 'canonical_map'.")
        elif ttype == "lookup_replace":
            ltable = params.get("lookup_table")
            if not isinstance(ltable, dict) or not ltable:
                raise ValueError(f"Rule '{rule_id}' (lookup_replace) requires non-empty 'lookup_table'.")
            action = str(params.get("unmatched_action", "keep")).strip().lower()
            if action not in {"keep", "warning", "reject"}:
                raise ValueError(f"Rule '{rule_id}' (lookup_replace) unmatched_action must be keep/warning/reject.")
            params["unmatched_action"] = action
        elif ttype == "split_column":
            delim = params.get("delimiter")
            if not isinstance(delim, str) or delim == "":
                raise ValueError(f"Rule '{rule_id}' (split_column) requires non-empty 'delimiter'.")
            try:
                part_idx = int(params.get("part_index", 0))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Rule '{rule_id}' (split_column) 'part_index' must be an integer.") from exc
            if part_idx < 0:
                raise ValueError(f"Rule '{rule_id}' (split_column) 'part_index' must be >= 0.")
            params["part_index"] = part_idx
        elif ttype == "default_value":
            if not bool(params.get("authorized", False)):
                raise ValueError(
                    f"Rule '{rule_id}' (default_value) requires params.authorized=True (explicit authorization)."
                )
            if "default_value" not in params or params["default_value"] is None:
                raise ValueError(f"Rule '{rule_id}' (default_value) requires a non-null 'default_value'.")
        elif ttype == "null_handling":
            strategy = str(params.get("strategy", "empty_to_null")).strip().lower()
            if strategy not in {"preserve_null", "empty_to_null", "reject_if_null", "warn_if_null"}:
                raise ValueError(
                    f"Rule '{rule_id}' (null_handling) invalid strategy '{strategy}'."
                )
            params["strategy"] = strategy

        normalized.append(
            {
                "rule_id": rule_id,
                "transformation_type": ttype,
                "source_column": source_col,
                "source_columns": source_cols,
                "target_column": target_col,
                "params": params,
                "description": str(raw.get("description", "")).strip(),
                "enabled": True,
            }
        )
    return normalized


def _parse_numeric_str(val: Any, *, strip_currency: bool = True) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    text = str(val).strip()
    if strip_currency:
        text = re.sub(r"[$€£,\s]", "", text)
    if text == "":
        raise ValueError("Empty numeric value.")
    return float(text)


def _apply_single_rule(
    df: pd.DataFrame,
    rule: dict[str, Any],
) -> tuple[pd.DataFrame, list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply one validated transformation rule onto a DataFrame copy."""
    ttype = rule["transformation_type"]
    rule_id = rule["rule_id"]
    target_col = rule["target_column"]
    source_col = rule["source_column"]
    params = rule["params"]

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if ttype == "concatenate":
        sep = str(params.get("separator", " "))
        skip_nulls = bool(params.get("skip_nulls", True))
        src_cols = rule["source_columns"]
        out_vals: list[Any] = []
        for row_idx in range(len(df)):
            parts: list[str] = []
            has_missing = False
            for col in src_cols:
                raw_v = df.iloc[row_idx][col] if col in df.columns else None
                if _is_missing(raw_v):
                    has_missing = True
                    if not skip_nulls:
                        parts.append("")
                else:
                    parts.append(str(raw_v).strip())
            if not parts and has_missing:
                out_vals.append(None)
            else:
                out_vals.append(sep.join(parts))
        df[target_col] = pd.Series(out_vals, index=df.index, dtype="object")
        return df, errors, warnings

    input_series = df[target_col] if target_col in df.columns else df[source_col]
    out_vals = []

    if ttype == "trim":
        collapse = bool(params.get("collapse_spaces", False))
        for val in input_series.tolist():
            if _is_missing(val):
                out_vals.append(None if isinstance(val, str) and val.strip() == "" else val)
            else:
                s = str(val).strip()
                if collapse:
                    s = re.sub(r"\s+", " ", s)
                out_vals.append(s)
    elif ttype == "uppercase":
        for val in input_series.tolist():
            out_vals.append(val if _is_missing(val) else str(val).upper())
    elif ttype == "lowercase":
        for val in input_series.tolist():
            out_vals.append(val if _is_missing(val) else str(val).lower())
    elif ttype == "date_convert":
        out_fmt = params["output_format"]
        input_formats = params.get("input_formats") or []
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                out_vals.append(None)
                continue
            parsed_ts = None
            text = str(val).strip()
            for fmt in input_formats:
                try:
                    parsed_ts = pd.to_datetime(text, format=fmt)
                    break
                except (ValueError, TypeError):
                    continue
            if parsed_ts is None:
                try:
                    parsed_ts = pd.to_datetime(text)
                except (ValueError, TypeError):
                    parsed_ts = None
            if parsed_ts is None or pd.isna(parsed_ts):
                out_vals.append(val)
                errors.append(
                    {
                        "row_index": idx,
                        "rule_id": rule_id,
                        "transformation_type": ttype,
                        "target_column": target_col,
                        "raw_value": val,
                        "error_description": f"Could not parse date value '{text}' for column '{target_col}'.",
                    }
                )
            else:
                out_vals.append(parsed_ts.strftime(out_fmt))
    elif ttype in {"to_numeric", "string_to_number"}:
        subtype = params["target_subtype"]
        strip_currency = bool(params.get("strip_currency", ttype == "string_to_number"))
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                out_vals.append(None)
                continue
            try:
                num = _parse_numeric_str(val, strip_currency=strip_currency)
                if subtype == "int":
                    if not float(num).is_integer():
                        raise ValueError(f"Value '{val}' is not an exact integer.")
                    out_vals.append(int(num))
                else:
                    out_vals.append(float(num))
            except (ValueError, TypeError) as exc:
                out_vals.append(val)
                errors.append(
                    {
                        "row_index": idx,
                        "rule_id": rule_id,
                        "transformation_type": ttype,
                        "target_column": target_col,
                        "raw_value": val,
                        "error_description": f"Numeric conversion failed on '{val}' ({exc}).",
                    }
                )
    elif ttype == "standardize_categorical":
        cmap_norm = {str(k).strip().lower(): str(v) for k, v in params["canonical_map"].items()}
        strict = bool(params.get("strict", False))
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                out_vals.append(None)
                continue
            key = str(val).strip().lower()
            if key in cmap_norm:
                out_vals.append(cmap_norm[key])
            else:
                out_vals.append(str(val).strip())
                if strict:
                    warnings.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Unmapped categorical value '{val}' retained without standardization.",
                        }
                    )
    elif ttype == "lookup_replace":
        ltable = params["lookup_table"]
        case_insensitive = bool(params.get("case_insensitive", True))
        lookup_norm = (
            {str(k).strip().lower(): v for k, v in ltable.items()}
            if case_insensitive
            else {str(k): v for k, v in ltable.items()}
        )
        unmatched_action = params["unmatched_action"]
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                out_vals.append(None)
                continue
            key = str(val).strip().lower() if case_insensitive else str(val)
            if key in lookup_norm:
                out_vals.append(lookup_norm[key])
            else:
                out_vals.append(val)
                if unmatched_action == "reject":
                    errors.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Legacy code '{val}' not found in approved lookup table.",
                        }
                    )
                elif unmatched_action == "warning":
                    warnings.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Legacy code '{val}' not found in lookup table; original retained.",
                        }
                    )
    elif ttype == "split_column":
        delim = params["delimiter"]
        part_idx = int(params["part_index"])
        strict = bool(params.get("strict", False))
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                out_vals.append(None)
                continue
            parts = str(val).split(delim)
            if part_idx < len(parts):
                out_vals.append(parts[part_idx].strip())
            else:
                out_vals.append(None if not strict else val)
                if strict:
                    errors.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": (
                                f"Split index {part_idx} out of range for '{val}' with delimiter '{delim}'."
                            ),
                        }
                    )
                else:
                    warnings.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Split index {part_idx} missing in '{val}'; produced null.",
                        }
                    )
    elif ttype == "default_value":
        dval = params["default_value"]
        for val in input_series.tolist():
            out_vals.append(dval if _is_missing(val) else val)
    elif ttype == "null_handling":
        strategy = params["strategy"]
        for idx, val in enumerate(input_series.tolist()):
            if _is_missing(val):
                if strategy == "empty_to_null":
                    out_vals.append(None)
                elif strategy == "preserve_null":
                    out_vals.append(val)
                elif strategy == "reject_if_null":
                    out_vals.append(None)
                    errors.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Null/empty value rejected by null_handling rule on '{target_col}'.",
                        }
                    )
                elif strategy == "warn_if_null":
                    out_vals.append(None)
                    warnings.append(
                        {
                            "row_index": idx,
                            "rule_id": rule_id,
                            "transformation_type": ttype,
                            "target_column": target_col,
                            "raw_value": val,
                            "error_description": f"Null/empty value flagged as warning on '{target_col}'.",
                        }
                    )
            else:
                out_vals.append(val)

    df[target_col] = pd.Series(out_vals, index=df.index, dtype="object")
    return df, errors, warnings


def apply_transformations(
    df: pd.DataFrame,
    rules: list[dict[str, Any]],
    *,
    preview_limit: int = 20,
) -> dict[str, Any]:
    """Validate and apply transformation rules onto a fresh copy of ``df``.

    Never mutates the input DataFrame and never silently drops invalid rows.
    """
    validated_rules = validate_transformation_rules(rules)
    work_df = df.copy(deep=True)
    before_df = df.copy(deep=True)

    all_errors: list[dict[str, Any]] = []
    all_warnings: list[dict[str, Any]] = []

    for rule in validated_rules:
        work_df, rule_errs, rule_warns = _apply_single_rule(work_df, rule)
        all_errors.extend(rule_errs)
        all_warnings.extend(rule_warns)

    preview_rows: list[dict[str, Any]] = []
    limit = min(max(preview_limit, 0), len(work_df))
    touched_cols = sorted({r["target_column"] for r in validated_rules})
    for idx in range(limit):
        row_preview: dict[str, Any] = {"row_index": idx}
        for col in touched_cols:
            before_val = before_df.iloc[idx][col] if col in before_df.columns else None
            after_val = work_df.iloc[idx][col] if col in work_df.columns else None
            row_preview[f"{col} (before)"] = None if _is_missing(before_val) and not isinstance(before_val, str) else before_val
            row_preview[f"{col} (after)"] = None if _is_missing(after_val) and not isinstance(after_val, str) else after_val
        preview_rows.append(row_preview)

    return {
        "transformed_df": work_df,
        "rules_applied": validated_rules,
        "transformation_errors": all_errors,
        "transformation_warnings": all_warnings,
        "preview_rows": preview_rows,
    }
