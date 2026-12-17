"""Migration simulation (dry-run) and reconciliation engine for DataBridge Stage 9.

Executes pure, non-destructive dry runs against DataFrame copies using
configured source-to-target mappings, transformation rules, target schema
constraints, lookup validation, and composite target business-key uniqueness.
Never writes to target systems or modifies source datasets.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from engines.migration_mapping import validate_target_schema_fields
from engines.transformations import apply_transformations

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_BOOL_TRUE = {"true", "1", "yes", "y", "t"}
_BOOL_FALSE = {"false", "0", "no", "n", "f"}


def _is_missing(val: Any) -> bool:
    if val is None:
        return True
    try:
        if pd.isna(val):
            return True
    except (TypeError, ValueError):
        pass
    return isinstance(val, str) and val.strip() == ""


def _coerce_for_json(val: Any) -> Any:
    if _is_missing(val) and not isinstance(val, str):
        return None
    if isinstance(val, str) and val.strip() == "":
        return None
    if hasattr(val, "item"):
        try:
            return val.item()
        except Exception:
            return str(val)
    return val


def _validate_target_value(val: Any, field_meta: dict[str, Any]) -> tuple[bool, Any, str | None]:
    """Validate/coerce a non-missing value against target field data_type & constraints."""
    dtype = field_meta["data_type"]
    max_len = field_meta.get("max_length")
    allowed = field_meta.get("allowed_values") or []

    parsed_val = val
    if dtype == "integer":
        try:
            if isinstance(val, bool):
                return False, val, f"Expected integer, got boolean '{val}'."
            fval = float(val) if isinstance(val, (int, float)) else float(str(val).strip())
            if not fval.is_integer():
                return False, val, f"Value '{val}' is not an integer."
            parsed_val = int(fval)
        except (ValueError, TypeError):
            return False, val, f"Invalid integer value '{val}'."
    elif dtype == "decimal":
        try:
            if isinstance(val, bool):
                return False, val, f"Expected decimal, got boolean '{val}'."
            parsed_val = round(float(val) if isinstance(val, (int, float)) else float(str(val).strip()), 6)
        except (ValueError, TypeError):
            return False, val, f"Invalid decimal value '{val}'."
    elif dtype == "date":
        try:
            ts = pd.to_datetime(str(val).strip())
            if pd.isna(ts):
                return False, val, f"Invalid date value '{val}'."
            parsed_val = ts.strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            return False, val, f"Invalid date value '{val}'."
    elif dtype == "boolean":
        low = str(val).strip().lower()
        if isinstance(val, bool):
            parsed_val = val
        elif low in _BOOL_TRUE:
            parsed_val = True
        elif low in _BOOL_FALSE:
            parsed_val = False
        else:
            return False, val, f"Invalid boolean value '{val}'."
    elif dtype == "email":
        s = str(val).strip()
        if not _EMAIL_RE.match(s):
            return False, val, f"Invalid email format '{s}'."
        parsed_val = s
    else:
        parsed_val = str(val).strip() if isinstance(val, str) else str(val)

    if max_len is not None and len(str(parsed_val)) > max_len:
        return False, val, f"Value length {len(str(parsed_val))} exceeds max_length {max_len}."

    if allowed:
        allowed_set = {str(a) for a in allowed}
        if str(parsed_val) not in allowed_set:
            return False, val, f"Value '{parsed_val}' is not in allowed lookup values {sorted(allowed_set)}."

    return True, parsed_val, None


def _compute_numeric_totals(rows: list[dict[str, Any]], numeric_cols: list[str]) -> dict[str, float]:
    totals: dict[str, float] = {col: 0.0 for col in numeric_cols}
    for row in rows:
        for col in numeric_cols:
            v = row.get(col)
            if _is_missing(v):
                continue
            try:
                totals[col] = round(totals[col] + float(v), 6)
            except (TypeError, ValueError):
                continue
    return totals


def reconcile_simulation(
    *,
    source_df: pd.DataFrame,
    valid_records: list[dict[str, Any]],
    warning_records: list[dict[str, Any]],
    rejected_records: list[dict[str, Any]],
    target_fields: list[dict[str, Any]],
    evaluated_mappings: list[dict[str, Any]],
    composite_key_columns: list[str],
    duplicate_target_key_count: int,
    transformation_error_count: int,
    unmapped_mandatory_targets: list[str],
    numeric_control_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Produce source-to-target simulation reconciliation metrics.

    Always labels results ``simulation_only=True`` when no live target extract exists.
    """
    total_source_rows = int(len(source_df))
    valid_count = len(valid_records)
    warning_count = len(warning_records)
    rejected_count = len(rejected_records)
    output_records = valid_records + warning_records
    output_count = len(output_records)

    if total_source_rows == 0:
        return {
            "status": "Cannot Assess",
            "simulation_only": True,
            "target_extract_available": False,
            "source_record_count": 0,
            "output_record_count": 0,
            "valid_record_count": 0,
            "warning_record_count": 0,
            "rejected_record_count": 0,
            "balance_delta": 0,
            "business_key_unique": None,
            "duplicate_target_key_count": 0,
            "mandatory_field_completeness_pct": None,
            "numeric_control_totals": {},
            "notes": "Source dataset contains zero records; reconciliation cannot be assessed.",
        }

    # Business key uniqueness in output records (Valid + Valid with Warnings)
    if composite_key_columns:
        seen_keys: set[tuple[str, ...]] = set()
        out_dup_count = 0
        for rec in output_records:
            key_tuple = tuple(str(rec.get(k, "")).strip() for k in composite_key_columns)
            if key_tuple in seen_keys:
                out_dup_count += 1
            else:
                seen_keys.add(key_tuple)
        business_key_unique = out_dup_count == 0 and duplicate_target_key_count == 0
    else:
        business_key_unique = duplicate_target_key_count == 0

    # Mandatory field completeness across source output (valid + warning)
    mand_fields = [f["field_name"] for f in target_fields if f["mandatory"]]
    if mand_fields and output_records:
        total_cells = len(mand_fields) * len(output_records)
        present_cells = sum(
            0 if _is_missing(rec.get(col)) else 1
            for rec in output_records
            for col in mand_fields
        )
        mandatory_completeness_pct = round((present_cells / total_cells) * 100.0, 2)
    elif mand_fields:
        mandatory_completeness_pct = 0.0
    else:
        mandatory_completeness_pct = 100.0

    # Numeric control totals comparing mapped source numeric columns vs target output numeric columns
    num_cols = list(numeric_control_columns or [])
    if not num_cols:
        num_cols = [
            f["field_name"]
            for f in target_fields
            if f["data_type"] in {"integer", "decimal"}
        ]
    tgt_to_src = {
        m["target_column"]: m["source_column"]
        for m in evaluated_mappings
        if m.get("source_column")
    }
    numeric_comparison: dict[str, dict[str, Any]] = {}
    output_totals = _compute_numeric_totals(output_records, num_cols)
    for tcol in num_cols:
        scol = tgt_to_src.get(tcol)
        src_sum = 0.0
        if scol and scol in source_df.columns:
            for raw_v in source_df[scol].tolist():
                if _is_missing(raw_v):
                    continue
                try:
                    clean_s = re.sub(r"[$€£,\s]", "", str(raw_v).strip())
                    if clean_s:
                        src_sum = round(src_sum + float(clean_s), 6)
                except (TypeError, ValueError):
                    continue
        out_sum = output_totals.get(tcol, 0.0)
        numeric_comparison[tcol] = {
            "source_column": scol,
            "source_total": src_sum,
            "simulated_output_total": out_sum,
            "rejected_or_delta": round(src_sum - out_sum, 6),
            "matches": abs(src_sum - out_sum) <= 1e-6,
        }

    balance_delta = total_source_rows - (output_count + rejected_count)
    all_num_match = all(item["matches"] for item in numeric_comparison.values()) if numeric_comparison else True

    if unmapped_mandatory_targets or balance_delta != 0 or (total_source_rows > 0 and output_count == 0):
        status = "Mismatch"
        notes = (
            "Zero loadable records produced or unmapped mandatory target fields prevent reconciliation."
            if unmapped_mandatory_targets or output_count == 0
            else "Record count balance check failed."
        )
    elif rejected_count == 0 and warning_count == 0 and transformation_error_count == 0 and duplicate_target_key_count == 0 and all_num_match:
        status = "Matched"
        notes = "Simulation output reconciles 100% with source records and control totals (simulation-only)."
    else:
        status = "Matched with Differences"
        notes = (
            f"Simulated {output_count} loadable record(s) and isolated {rejected_count} rejected record(s); "
            f"{warning_count} warning record(s) noted (simulation-only)."
        )

    return {
        "status": status,
        "simulation_only": True,
        "target_extract_available": False,
        "source_record_count": total_source_rows,
        "output_record_count": output_count,
        "valid_record_count": valid_count,
        "warning_record_count": warning_count,
        "rejected_record_count": rejected_count,
        "balance_delta": balance_delta,
        "business_key_unique": business_key_unique,
        "duplicate_target_key_count": duplicate_target_key_count,
        "mandatory_field_completeness_pct": mandatory_completeness_pct,
        "numeric_control_totals": numeric_comparison,
        "notes": notes,
    }


def run_migration_simulation(
    *,
    source_df: pd.DataFrame,
    dataset_name: str,
    dataset_version: int,
    target_schema: dict[str, Any],
    mapping_eval: dict[str, Any],
    transform_rules: list[dict[str, Any]] | None = None,
    numeric_control_columns: list[str] | None = None,
) -> dict[str, Any]:
    """Run a non-destructive dry-run migration simulation on ``source_df``."""
    target_fields = validate_target_schema_fields(target_schema["fields"])
    target_entity = str(target_schema.get("target_entity") or target_schema.get("schema_name") or "TargetEntity")
    evaluated_mappings = list(mapping_eval.get("evaluated_mappings") or [])
    unmapped_mandatory = list(mapping_eval.get("unmapped_mandatory_targets") or [])
    composite_keys = list(mapping_eval.get("composite_key_columns") or [])
    if not composite_keys:
        composite_keys = [f["field_name"] for f in target_fields if f["is_business_key"]]

    total_rows = int(len(source_df))
    if total_rows == 0:
        recon = reconcile_simulation(
            source_df=source_df,
            valid_records=[],
            warning_records=[],
            rejected_records=[],
            target_fields=target_fields,
            evaluated_mappings=evaluated_mappings,
            composite_key_columns=composite_keys,
            duplicate_target_key_count=0,
            transformation_error_count=0,
            unmapped_mandatory_targets=unmapped_mandatory,
            numeric_control_columns=numeric_control_columns,
        )
        return {
            "total_source_rows": 0,
            "valid_count": 0,
            "warning_count": 0,
            "rejected_count": 0,
            "output_count": 0,
            "transformation_error_count": 0,
            "duplicate_target_key_count": 0,
            "validation_success_pct": None,
            "reconciliation_status": recon["status"],
            "reconciliation": recon,
            "valid_records": [],
            "warning_records": [],
            "rejected_records": [],
            "exceptions": [],
            "summary": {
                "dataset_name": dataset_name,
                "dataset_version": dataset_version,
                "target_entity": target_entity,
                "empty_dataset": True,
                "unmapped_mandatory_targets": unmapped_mandatory,
            },
        }

    # Build working DataFrame copy without mutating source_df.
    work_df = source_df.copy(deep=True)
    for m in evaluated_mappings:
        scol = m.get("source_column")
        tcol = m.get("target_column")
        if scol and tcol and scol in work_df.columns and tcol not in work_df.columns:
            work_df[tcol] = work_df[scol]

    tr_result = apply_transformations(work_df, list(transform_rules or []), preview_limit=20)
    work_df = tr_result["transformed_df"]

    errors_by_row: dict[int, list[dict[str, Any]]] = {}
    warnings_by_row: dict[int, list[dict[str, Any]]] = {}
    for err in tr_result["transformation_errors"]:
        errors_by_row.setdefault(int(err["row_index"]), []).append(err)
    for warn in tr_result["transformation_warnings"]:
        warnings_by_row.setdefault(int(warn["row_index"]), []).append(warn)

    field_names = [f["field_name"] for f in target_fields]
    valid_records: list[dict[str, Any]] = []
    warning_records: list[dict[str, Any]] = []
    rejected_records: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []

    seen_target_keys: dict[tuple[str, ...], str] = {}
    duplicate_target_key_count = 0

    for row_idx in range(total_rows):
        row_ref = f"Row {row_idx + 1}"
        # Prefer human-friendly key identifier if available in source/target
        if composite_keys:
            key_preview_parts = [
                str(work_df.iloc[row_idx][k]).strip()
                for k in composite_keys
                if k in work_df.columns and not _is_missing(work_df.iloc[row_idx][k])
            ]
            if key_preview_parts:
                row_ref = f"Row {row_idx + 1} ({'|'.join(key_preview_parts)})"

        row_rejections: list[dict[str, Any]] = []
        row_warnings: list[dict[str, Any]] = []

        # 1. Structural unmapped mandatory target failure
        for m_col in unmapped_mandatory:
            row_rejections.append(
                {
                    "failed_rule": "UNMAPPED_MANDATORY_TARGET",
                    "error_description": f"Mandatory target column '{m_col}' has no source mapping.",
                    "transformation_involved": None,
                    "severity": "Critical",
                }
            )

        # 2. Transformation errors/warnings captured on this row
        for err in errors_by_row.get(row_idx, []):
            row_rejections.append(
                {
                    "failed_rule": f"TRANSFORMATION_{err['transformation_type'].upper()}",
                    "error_description": err["error_description"],
                    "transformation_involved": err["rule_id"],
                    "severity": "High",
                }
            )
        for warn in warnings_by_row.get(row_idx, []):
            row_warnings.append(
                {
                    "failed_rule": f"TRANSFORMATION_WARN_{warn['transformation_type'].upper()}",
                    "error_description": warn["error_description"],
                    "transformation_involved": warn["rule_id"],
                    "severity": "Medium",
                }
            )

        # 3. Target schema field projection & validation
        target_row: dict[str, Any] = {}
        for fmeta in target_fields:
            fname = fmeta["field_name"]
            raw_val = work_df.iloc[row_idx][fname] if fname in work_df.columns else None
            if _is_missing(raw_val) and fmeta.get("default_authorized") and fmeta.get("default_value") is not None:
                raw_val = fmeta["default_value"]

            if _is_missing(raw_val):
                target_row[fname] = None
                if fmeta["mandatory"] and fname not in unmapped_mandatory:
                    row_rejections.append(
                        {
                            "failed_rule": "MANDATORY_FIELD_MISSING",
                            "error_description": f"Mandatory target field '{fname}' is missing/null.",
                            "transformation_involved": None,
                            "severity": "Critical" if fmeta["is_business_key"] else "High",
                        }
                    )
                continue

            ok, coerced, msg = _validate_target_value(raw_val, fmeta)
            target_row[fname] = _coerce_for_json(coerced)
            if not ok:
                row_rejections.append(
                    {
                        "failed_rule": "TARGET_SCHEMA_VALIDATION",
                        "error_description": f"Field '{fname}': {msg}",
                        "transformation_involved": None,
                        "severity": "High",
                    }
                )

        # 4. Composite / single business-key validation & duplicate target key detection
        if composite_keys:
            missing_keys = [k for k in composite_keys if _is_missing(target_row.get(k))]
            if missing_keys:
                for k in missing_keys:
                    # Only add explicit key error if not already flagged as mandatory missing
                    if not any(
                        r["failed_rule"] == "MANDATORY_FIELD_MISSING" and f"'{k}'" in r["error_description"]
                        for r in row_rejections
                    ):
                        row_rejections.append(
                            {
                                "failed_rule": "BUSINESS_KEY_MISSING",
                                "error_description": f"Business key component '{k}' is missing.",
                                "transformation_involved": None,
                                "severity": "Critical",
                            }
                        )
            else:
                key_tuple = tuple(str(target_row[k]).strip() for k in composite_keys)
                if key_tuple in seen_target_keys:
                    duplicate_target_key_count += 1
                    first_ref = seen_target_keys[key_tuple]
                    row_rejections.append(
                        {
                            "failed_rule": "DUPLICATE_TARGET_KEY",
                            "error_description": (
                                f"Duplicate target key {key_tuple} for columns {composite_keys} "
                                f"(first seen at {first_ref})."
                            ),
                            "transformation_involved": None,
                            "severity": "Critical",
                        }
                    )
                else:
                    seen_target_keys[key_tuple] = row_ref

        # 5. Classify row strictly into Valid / Valid with Warnings / Rejected
        if row_rejections:
            rejected_entry = dict(target_row)
            rejected_entry["_record_reference"] = row_ref
            rejected_entry["_rejection_reasons"] = "; ".join(r["error_description"] for r in row_rejections)
            rejected_records.append(rejected_entry)
            for r in row_rejections:
                exceptions.append(
                    {
                        "record_reference": row_ref,
                        "source_dataset_name": dataset_name,
                        "target_entity": target_entity,
                        "failed_rule": r["failed_rule"],
                        "error_description": r["error_description"],
                        "transformation_involved": r["transformation_involved"],
                        "severity": r["severity"],
                        "record_outcome": "Rejected",
                    }
                )
        elif row_warnings:
            warn_entry = dict(target_row)
            warn_entry["_record_reference"] = row_ref
            warn_entry["_warning_notes"] = "; ".join(w["error_description"] for w in row_warnings)
            warning_records.append(warn_entry)
            for w in row_warnings:
                exceptions.append(
                    {
                        "record_reference": row_ref,
                        "source_dataset_name": dataset_name,
                        "target_entity": target_entity,
                        "failed_rule": w["failed_rule"],
                        "error_description": w["error_description"],
                        "transformation_involved": w["transformation_involved"],
                        "severity": w["severity"],
                        "record_outcome": "Valid with Warnings",
                    }
                )
        else:
            valid_records.append(target_row)

    valid_count = len(valid_records)
    warning_count = len(warning_records)
    rejected_count = len(rejected_records)
    output_count = valid_count + warning_count
    validation_success_pct = round((output_count / total_rows) * 100.0, 2) if total_rows > 0 else None

    recon = reconcile_simulation(
        source_df=source_df,
        valid_records=valid_records,
        warning_records=warning_records,
        rejected_records=rejected_records,
        target_fields=target_fields,
        evaluated_mappings=evaluated_mappings,
        composite_key_columns=composite_keys,
        duplicate_target_key_count=duplicate_target_key_count,
        transformation_error_count=len(tr_result["transformation_errors"]),
        unmapped_mandatory_targets=unmapped_mandatory,
        numeric_control_columns=numeric_control_columns,
    )

    return {
        "total_source_rows": total_rows,
        "valid_count": valid_count,
        "warning_count": warning_count,
        "rejected_count": rejected_count,
        "output_count": output_count,
        "transformation_error_count": len(tr_result["transformation_errors"]),
        "duplicate_target_key_count": duplicate_target_key_count,
        "validation_success_pct": validation_success_pct,
        "reconciliation_status": recon["status"],
        "reconciliation": recon,
        "valid_records": valid_records,
        "warning_records": warning_records,
        "rejected_records": rejected_records,
        "exceptions": exceptions,
        "preview_rows": tr_result["preview_rows"],
        "summary": {
            "dataset_name": dataset_name,
            "dataset_version": dataset_version,
            "target_entity": target_entity,
            "target_fields": field_names,
            "composite_key_columns": composite_keys,
            "unmapped_mandatory_targets": unmapped_mandatory,
            "strict_valid_pct": round((valid_count / total_rows) * 100.0, 2),
        },
    }
