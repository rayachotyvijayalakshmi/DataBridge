"""Source-to-target schema mapping engine for DataBridge Stage 9.

Pure, database-independent logic for target schema normalization, draft
mapping suggestion, data type compatibility checks, composite business-key
verification, and mapping completeness calculation.
"""

from __future__ import annotations

import re
from typing import Any

TARGET_DATA_TYPES = {
    "string",
    "integer",
    "decimal",
    "date",
    "boolean",
    "identifier",
    "email",
}

_SOURCE_TO_TARGET_COMPAT: dict[str, set[str]] = {
    "text": {"string", "identifier", "email"},
    "categorical": {"string", "identifier"},
    "identifier": {"identifier", "string"},
    "business identifier": {"identifier", "string"},
    "email": {"email", "string"},
    "integer": {"integer", "decimal", "string", "identifier"},
    "numeric": {"decimal", "integer", "string"},
    "decimal": {"decimal", "string"},
    "float": {"decimal", "string"},
    "date": {"date", "string"},
    "datetime": {"date", "string"},
    "boolean": {"boolean", "string"},
    "boolean flag": {"boolean", "string"},
    "country": {"string"},
    "phone": {"string"},
    "postal code": {"string", "identifier"},
    "unknown": {"string", "identifier"},
}

# Target conversions typically resolvable via explicit Stage 9 transformation rules.
_TRANSFORMABLE_PAIRS: set[tuple[str, str]] = {
    ("text", "integer"),
    ("text", "decimal"),
    ("text", "date"),
    ("text", "boolean"),
    ("categorical", "boolean"),
    ("categorical", "integer"),
    ("categorical", "decimal"),
    ("identifier", "integer"),
    ("integer", "boolean"),
    ("integer", "date"),
    ("decimal", "integer"),
    ("float", "integer"),
    ("unknown", "integer"),
    ("unknown", "decimal"),
    ("unknown", "date"),
    ("unknown", "boolean"),
    ("unknown", "email"),
}


def normalize_token(name: str) -> str:
    """Normalize a column name for heuristic draft matching."""
    return re.sub(r"[^a-z0-9]", "", str(name or "").strip().lower())


def validate_target_schema_fields(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate and normalize target schema field definitions."""
    if not isinstance(fields, list) or not fields:
        raise ValueError("Target schema must define at least one field.")
    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, raw in enumerate(fields):
        if not isinstance(raw, dict):
            raise ValueError(f"Field definition at index {idx} must be an object.")
        field_name = str(raw.get("field_name", "")).strip()
        if not field_name:
            raise ValueError(f"Field definition at index {idx} is missing 'field_name'.")
        low = field_name.lower()
        if low in seen_names:
            raise ValueError(f"Duplicate target field name '{field_name}'.")
        seen_names.add(low)
        dtype = str(raw.get("data_type", "string")).strip().lower()
        if dtype not in TARGET_DATA_TYPES:
            raise ValueError(
                f"Unsupported target data_type '{dtype}' on field '{field_name}'. "
                f"Allowed: {sorted(TARGET_DATA_TYPES)}"
            )
        max_len_raw = raw.get("max_length")
        max_len: int | None = None
        if max_len_raw is not None and str(max_len_raw).strip() != "":
            max_len = int(max_len_raw)
            if max_len <= 0:
                raise ValueError(f"max_length must be positive on field '{field_name}'.")
        allowed = raw.get("allowed_values") or []
        if isinstance(allowed, str):
            allowed = [v.strip() for v in allowed.split(",") if v.strip()]
        normalized.append(
            {
                "field_name": field_name,
                "data_type": dtype,
                "mandatory": bool(raw.get("mandatory", False)),
                "is_business_key": bool(raw.get("is_business_key", False)),
                "max_length": max_len,
                "allowed_values": [str(v) for v in allowed],
                "description": str(raw.get("description", "")).strip(),
                "default_authorized": bool(raw.get("default_authorized", False)),
                "default_value": raw.get("default_value"),
            }
        )
    return normalized


def _normalize_source_dtype(source_meta: dict[str, Any] | None) -> str:
    if not source_meta:
        return "unknown"
    sem = str(source_meta.get("semantic_type") or "").strip().lower()
    phys = str(source_meta.get("detected_dtype") or "").strip().lower()
    if sem and sem not in {"general text", "unknown", ""}:
        return sem
    if "int" in phys:
        return "integer"
    if "float" in phys or "decimal" in phys:
        return "decimal"
    if "bool" in phys:
        return "boolean"
    if "date" in phys or "time" in phys:
        return "date"
    return "text"


def check_type_compatibility(
    source_dtype: str,
    target_dtype: str,
    has_transformation: bool = False,
) -> tuple[str, str]:
    """Assess type compatibility between a source column and target field.

    Returns ``(status, message)`` where status is one of:
    ``Compatible``, ``Transformation Required``, ``Incompatible``.
    """
    src = str(source_dtype or "unknown").strip().lower()
    tgt = str(target_dtype or "string").strip().lower()
    if tgt not in TARGET_DATA_TYPES:
        return "Incompatible", f"Unknown target data type '{target_dtype}'."
    if tgt in _SOURCE_TO_TARGET_COMPAT.get(src, {"string"}):
        return "Compatible", "Source and target types are directly compatible."
    if (src, tgt) in _TRANSFORMABLE_PAIRS:
        if has_transformation:
            return "Compatible", f"Type conversion from '{src}' to '{tgt}' covered by transformation rule."
        return (
            "Transformation Required",
            f"Converting '{src}' to '{tgt}' requires an explicit transformation rule.",
        )
    if has_transformation:
        return (
            "Transformation Required",
            f"Verify configured transformation safely converts '{src}' to '{tgt}'.",
        )
    return "Incompatible", f"Source type '{src}' is incompatible with target type '{tgt}'."


def suggest_column_mappings(
    source_columns: list[dict[str, Any]],
    target_fields: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Propose unapproved draft 1:1 mappings from source metadata and target fields."""
    norm_targets = {normalize_token(f["field_name"]): f for f in target_fields}
    used_targets: set[str] = set()
    suggestions: list[dict[str, Any]] = []

    for col in source_columns:
        col_name = str(col.get("column_name", "")).strip()
        if not col_name:
            continue
        norm_col = normalize_token(col_name)
        matched_target = norm_targets.get(norm_col)
        if matched_target and matched_target["field_name"] not in used_targets:
            used_targets.add(matched_target["field_name"])
            src_dtype = _normalize_source_dtype(col)
            compat_status, compat_msg = check_type_compatibility(
                src_dtype, matched_target["data_type"], has_transformation=False
            )
            suggestions.append(
                {
                    "source_column": col_name,
                    "target_column": matched_target["field_name"],
                    "source_data_type": src_dtype,
                    "target_data_type": matched_target["data_type"],
                    "mapping_status": "Mapped" if matched_target["mandatory"] else "Optional Mapped",
                    "transformation_requirement": (
                        "Recommended" if compat_status == "Transformation Required" else "None"
                    ),
                    "business_description": matched_target.get("description")
                    or str(col.get("business_description") or ""),
                    "validation_status": compat_status,
                    "validation_message": compat_msg,
                }
            )
    return suggestions


def evaluate_mapping(
    source_columns_meta: list[dict[str, Any]],
    target_fields: list[dict[str, Any]],
    mappings: list[dict[str, Any]],
    composite_key_columns: list[str] | None = None,
    transformation_targets: set[str] | None = None,
) -> dict[str, Any]:
    """Validate mapping definitions, key coverage, type compatibility, and completeness."""
    normalized_targets = validate_target_schema_fields(target_fields)
    target_by_name = {f["field_name"]: f for f in normalized_targets}
    src_by_name = {str(c.get("column_name", "")).strip(): c for c in source_columns_meta if c.get("column_name")}
    transform_set = set(transformation_targets or set())

    evaluated_mappings: list[dict[str, Any]] = []
    mapped_sources: set[str] = set()
    mapped_targets: set[str] = set()
    type_mismatches: list[dict[str, Any]] = []
    invalid_entries: list[str] = []

    for item in mappings:
        src_col = str(item.get("source_column", "") or "").strip()
        tgt_col = str(item.get("target_column", "") or "").strip()
        if not tgt_col:
            continue
        if tgt_col not in target_by_name:
            invalid_entries.append(f"Target column '{tgt_col}' does not exist in target schema.")
            continue
        tgt_meta = target_by_name[tgt_col]
        tgt_dtype = tgt_meta["data_type"]

        # Multi-column concat / authorized default may omit single source_column
        transform_req = str(item.get("transformation_requirement") or "None").strip()
        has_transform = bool(tgt_col in transform_set or (transform_req and transform_req.lower() != "none"))

        if src_col and src_col not in src_by_name and not has_transform:
            invalid_entries.append(f"Source column '{src_col}' not found in selected source dataset.")
            src_dtype = str(item.get("source_data_type") or "unknown").lower()
            val_status = "Missing Source Column"
            val_msg = f"Source column '{src_col}' is missing from source dataset."
        elif not src_col:
            src_dtype = str(item.get("source_data_type") or "derived").lower()
            if has_transform or (tgt_meta.get("default_authorized") and tgt_meta.get("default_value") is not None):
                val_status = "Compatible"
                val_msg = "Target field populated via transformation rule or authorized default."
            else:
                val_status = "Incompatible"
                val_msg = f"Target column '{tgt_col}' has no source column or authorized derivation."
        else:
            mapped_sources.add(src_col)
            src_dtype = _normalize_source_dtype(src_by_name[src_col])
            val_status, val_msg = check_type_compatibility(src_dtype, tgt_dtype, has_transformation=has_transform)

        if tgt_col in mapped_targets:
            invalid_entries.append(f"Target column '{tgt_col}' is mapped multiple times.")
        mapped_targets.add(tgt_col)

        if val_status in {"Incompatible", "Transformation Required", "Missing Source Column"}:
            type_mismatches.append(
                {
                    "source_column": src_col,
                    "target_column": tgt_col,
                    "source_data_type": src_dtype,
                    "target_data_type": tgt_dtype,
                    "validation_status": val_status,
                    "message": val_msg,
                }
            )

        mapping_status = str(item.get("mapping_status") or "").strip()
        if not mapping_status:
            mapping_status = "Mapped" if tgt_meta["mandatory"] else "Optional Mapped"

        evaluated_mappings.append(
            {
                "source_column": src_col,
                "target_column": tgt_col,
                "source_data_type": src_dtype,
                "target_data_type": tgt_dtype,
                "mapping_status": mapping_status,
                "transformation_requirement": transform_req or ("Required" if has_transform else "None"),
                "business_description": str(item.get("business_description") or tgt_meta.get("description") or "").strip(),
                "validation_status": val_status,
                "validation_message": val_msg,
            }
        )

    unmapped_sources = sorted(col for col in src_by_name if col not in mapped_sources)
    mandatory_targets = [f["field_name"] for f in normalized_targets if f["mandatory"]]
    unmapped_mandatory_targets = [f for f in mandatory_targets if f not in mapped_targets]
    unmapped_optional_targets = [
        f["field_name"] for f in normalized_targets if not f["mandatory"] and f["field_name"] not in mapped_targets
    ]

    # Composite key validation
    default_keys = [f["field_name"] for f in normalized_targets if f["is_business_key"]]
    resolved_keys = [str(k).strip() for k in (composite_key_columns or default_keys) if str(k).strip()]
    key_issues: list[str] = []
    for k in resolved_keys:
        if k not in target_by_name:
            key_issues.append(f"Composite business key target field '{k}' is not in target schema.")
        elif k not in mapped_targets:
            key_issues.append(f"Composite business key target field '{k}' is not mapped.")

    if mandatory_targets:
        mapped_mand_count = len(mandatory_targets) - len(unmapped_mandatory_targets)
        completeness_pct = round((mapped_mand_count / len(mandatory_targets)) * 100.0, 2)
    else:
        completeness_pct = round((len(mapped_targets) / max(len(normalized_targets), 1)) * 100.0, 2)

    target_coverage_pct = round((len(mapped_targets) / max(len(normalized_targets), 1)) * 100.0, 2)

    hard_errors = list(invalid_entries) + list(key_issues)
    incompatible_count = sum(1 for m in type_mismatches if m["validation_status"] in {"Incompatible", "Missing Source Column"})

    return {
        "evaluated_mappings": evaluated_mappings,
        "mapped_source_count": len(mapped_sources),
        "mapped_target_count": len(mapped_targets),
        "total_target_count": len(normalized_targets),
        "mandatory_target_count": len(mandatory_targets),
        "unmapped_source_columns": unmapped_sources,
        "unmapped_mandatory_targets": unmapped_mandatory_targets,
        "unmapped_optional_targets": unmapped_optional_targets,
        "type_mismatches": type_mismatches,
        "composite_key_columns": resolved_keys,
        "key_issues": key_issues,
        "mapping_errors": hard_errors,
        "mapping_completeness_pct": completeness_pct,
        "target_coverage_pct": target_coverage_pct,
        "is_ready_for_simulation": bool(
            evaluated_mappings
            and not unmapped_mandatory_targets
            and not hard_errors
            and incompatible_count == 0
        ),
    }


def get_preset_target_schemas() -> list[dict[str, Any]]:
    """Built-in SnackSphere Foods ERP target schema definitions (demo presets)."""
    return [
        {
            "schema_name": "SAP_S4_Supplier_Master_v1",
            "target_system": "SAP S/4HANA",
            "target_entity": "BusinessPartner_Supplier",
            "version_number": 1,
            "description": "Target ERP supplier master entity for SnackSphere Foods vendor onboarding.",
            "fields": [
                {
                    "field_name": "supplier_id",
                    "data_type": "identifier",
                    "mandatory": True,
                    "is_business_key": True,
                    "max_length": 32,
                    "description": "Unique ERP supplier key.",
                },
                {
                    "field_name": "supplier_name",
                    "data_type": "string",
                    "mandatory": True,
                    "is_business_key": False,
                    "max_length": 120,
                    "description": "Legal vendor organization name.",
                },
                {
                    "field_name": "country",
                    "data_type": "string",
                    "mandatory": True,
                    "is_business_key": False,
                    "max_length": 60,
                    "description": "Canonical ISO/approved country name.",
                },
                {
                    "field_name": "contact_email",
                    "data_type": "email",
                    "mandatory": False,
                    "is_business_key": False,
                    "max_length": 150,
                    "description": "Primary supplier contact email address.",
                },
                {
                    "field_name": "payment_terms_days",
                    "data_type": "integer",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Agreed invoice payment terms in days.",
                },
                {
                    "field_name": "status",
                    "data_type": "string",
                    "mandatory": True,
                    "is_business_key": False,
                    "allowed_values": ["Active", "Inactive", "Pending"],
                    "default_authorized": False,
                    "description": "Lifecycle status in ERP.",
                },
            ],
        },
        {
            "schema_name": "SAP_S4_Supplier_Ingredient_Map_v1",
            "target_system": "SAP S/4HANA",
            "target_entity": "PurchasingInfoRecord_Map",
            "version_number": 1,
            "description": "Composite-key supplier-to-ingredient sourcing mapping entity.",
            "fields": [
                {
                    "field_name": "supplier_id",
                    "data_type": "identifier",
                    "mandatory": True,
                    "is_business_key": True,
                    "max_length": 32,
                    "description": "Parent supplier key.",
                },
                {
                    "field_name": "ingredient_id",
                    "data_type": "identifier",
                    "mandatory": True,
                    "is_business_key": True,
                    "max_length": 32,
                    "description": "Parent ingredient key.",
                },
                {
                    "field_name": "lead_time_days",
                    "data_type": "integer",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Contracted replenishment lead time in days.",
                },
                {
                    "field_name": "unit_cost_usd",
                    "data_type": "decimal",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Standard contract cost per unit.",
                },
                {
                    "field_name": "is_preferred",
                    "data_type": "boolean",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Preferred sourcing flag.",
                },
            ],
        },
        {
            "schema_name": "SAP_S4_Product_Master_v1",
            "target_system": "SAP S/4HANA",
            "target_entity": "MaterialMaster_Product",
            "version_number": 1,
            "description": "Target ERP finished-goods product master schema.",
            "fields": [
                {
                    "field_name": "product_id",
                    "data_type": "identifier",
                    "mandatory": True,
                    "is_business_key": True,
                    "max_length": 32,
                    "description": "Finished product identifier.",
                },
                {
                    "field_name": "product_name",
                    "data_type": "string",
                    "mandatory": True,
                    "is_business_key": False,
                    "max_length": 150,
                    "description": "Canonical commercial SKU name.",
                },
                {
                    "field_name": "category_code",
                    "data_type": "identifier",
                    "mandatory": True,
                    "is_business_key": False,
                    "max_length": 32,
                    "description": "Reference category code.",
                },
                {
                    "field_name": "unit_price",
                    "data_type": "decimal",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Standard list unit price.",
                },
                {
                    "field_name": "launch_date",
                    "data_type": "date",
                    "mandatory": False,
                    "is_business_key": False,
                    "description": "Commercial launch date (YYYY-MM-DD).",
                },
            ],
        },
    ]
