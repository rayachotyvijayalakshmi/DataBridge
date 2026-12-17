"""Database-independent Metadata Catalogue rules, completeness scoring, and version diffing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.config import DEFAULT_MANDATORY_METADATA_FIELDS

METADATA_APPROVAL_STATUSES: tuple[str, ...] = (
    "Draft",
    "Pending Review",
    "Approved",
    "Changes Requested",
    "Rejected",
)

METADATA_LIFECYCLE_STATUSES: tuple[str, ...] = (
    "Active",
    "Under Review",
    "Deprecated",
    "Archived",
)

METADATA_SENSITIVITIES: tuple[str, ...] = (
    "Public",
    "Internal",
    "Confidential",
    "Restricted",
)

OPTIONAL_METADATA_FIELDS: tuple[str, ...] = (
    "technical_description",
    "subdomain",
    "technical_owner",
    "retention_policy",
    "migration_notes",
    "refresh_frequency",
)

TRACKED_DATASET_METADATA_FIELDS: tuple[str, ...] = tuple(
    dict.fromkeys(
        list(DEFAULT_MANDATORY_METADATA_FIELDS)
        + list(OPTIONAL_METADATA_FIELDS)
        + ["department"]
    )
)

UNPOPULATED_SENTINELS: set[str] = {"", "unassigned", "none", "tbd"}


@dataclass(frozen=True)
class MetadataCompletenessReport:
    """Completeness assessment distinguishing mandatory vs optional metadata fields."""

    completeness_score: float
    mandatory_populated: int
    mandatory_total: int
    missing_mandatory_fields: list[str]
    optional_populated: int
    optional_total: int
    missing_optional_fields: list[str]
    is_valid_for_approval: bool


def is_field_populated(value: Any) -> bool:
    """Return True if a metadata value is non-empty and not an unassigned placeholder."""
    if value is None:
        return False
    cleaned = str(value).strip()
    return cleaned.lower() not in UNPOPULATED_SENTINELS


def calculate_metadata_completeness(
    metadata: dict[str, Any],
    mandatory_fields: list[str] | tuple[str, ...] | None = None,
) -> MetadataCompletenessReport:
    """Compute weighted metadata completeness (80% mandatory fields, 20% optional fields)."""
    req_fields = list(mandatory_fields or DEFAULT_MANDATORY_METADATA_FIELDS)
    opt_fields = [f for f in OPTIONAL_METADATA_FIELDS if f not in req_fields]

    missing_req = [f for f in req_fields if not is_field_populated(metadata.get(f))]
    missing_opt = [f for f in opt_fields if not is_field_populated(metadata.get(f))]

    req_pop = len(req_fields) - len(missing_req)
    opt_pop = len(opt_fields) - len(missing_opt)

    req_ratio = (req_pop / len(req_fields)) if req_fields else 1.0
    opt_ratio = (opt_pop / len(opt_fields)) if opt_fields else 1.0

    # 80% weight on mandatory governance fields, 20% on optional enrichment fields
    score = round((0.80 * req_ratio + 0.20 * opt_ratio) * 100.0, 2)

    return MetadataCompletenessReport(
        completeness_score=score,
        mandatory_populated=req_pop,
        mandatory_total=len(req_fields),
        missing_mandatory_fields=missing_req,
        optional_populated=opt_pop,
        optional_total=len(opt_fields),
        missing_optional_fields=missing_opt,
        is_valid_for_approval=(len(missing_req) == 0),
    )


def diff_metadata_versions(
    meta_a: dict[str, Any],
    meta_b: dict[str, Any],
    cols_a: list[dict[str, Any]] | None = None,
    cols_b: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare dataset-level and column-level metadata between two versions."""
    dataset_diffs: list[dict[str, Any]] = []
    for field_name in TRACKED_DATASET_METADATA_FIELDS:
        val_a = meta_a.get(field_name)
        val_b = meta_b.get(field_name)
        if str(val_a or "") != str(val_b or ""):
            dataset_diffs.append(
                {
                    "field": field_name,
                    "version_a_value": val_a,
                    "version_b_value": val_b,
                }
            )

    col_diffs: list[dict[str, Any]] = []
    if cols_a is not None and cols_b is not None:
        map_a = {str(c["column_name"]): c for c in cols_a}
        map_b = {str(c["column_name"]): c for c in cols_b}
        all_cols = sorted(set(map_a.keys()) | set(map_b.keys()))
        compare_col_fields = (
            "business_name",
            "business_description",
            "technical_description",
            "is_required",
            "is_primary_key",
            "is_foreign_key",
            "is_business_key",
            "column_sensitivity",
            "validation_notes",
        )
        for cname in all_cols:
            if cname not in map_a:
                col_diffs.append({"column": cname, "change": "added_in_b"})
            elif cname not in map_b:
                col_diffs.append({"column": cname, "change": "removed_in_b"})
            else:
                changed = {}
                for cf in compare_col_fields:
                    va = map_a[cname].get(cf)
                    vb = map_b[cname].get(cf)
                    if str(va or "") != str(vb or ""):
                        changed[cf] = {"a": va, "b": vb}
                if changed:
                    col_diffs.append({"column": cname, "change": "modified", "fields": changed})

    return {
        "dataset_field_diffs": dataset_diffs,
        "column_metadata_diffs": col_diffs,
        "has_changes": bool(dataset_diffs or col_diffs),
    }
