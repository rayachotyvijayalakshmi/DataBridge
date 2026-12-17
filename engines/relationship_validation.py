"""Database-independent Relationship Discovery and Validation Engine."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

RELATIONSHIP_TYPES: tuple[str, ...] = (
    "One-to-One",
    "One-to-Many",
    "Many-to-One",
    "Many-to-Many",
)

RELATIONSHIP_STATUSES: tuple[str, ...] = (
    "Pending Confirmation",
    "Confirmed Valid",
    "Broken / Orphans Found",
    "Not Assessed - No Non-Null Keys",
    "Rejected",
    "Inactive",
)


@dataclass(frozen=True)
class DatasetRelationCandidateInput:
    """Dataset payload passed to pure relationship discovery."""

    dataset_id: int
    logical_dataset_id: int
    dataset_name: str
    version_number: int
    df: pd.DataFrame
    columns_meta: list[dict[str, Any]]
    business_key_columns: list[str]
    classification_category: str | None = None


@dataclass(frozen=True)
class RelationshipValidationResult:
    """Detailed validation outcome calculated from actual parent and child values."""

    relationship_type: str
    suggested_cardinality: str
    recommended_status: str
    parent_total: int
    parent_non_null: int
    parent_unique_count: int
    duplicate_parent_keys: int
    parent_uniqueness_pct: float | None
    child_total: int
    child_non_null: int
    null_fk_count: int
    child_fk_completeness_pct: float | None
    matched_count: int
    orphan_count: int
    missing_parent_keys: int
    referential_integrity_pct: float | None
    type_compatible: bool
    sample_orphan_keys: list[str]
    evidence: dict[str, Any]


@dataclass(frozen=True)
class DiscoveredRelationship:
    """Candidate relationship discovered across datasets (always starts Pending Confirmation)."""

    parent_dataset_id: int
    parent_dataset_name: str
    parent_version: int
    parent_column: str
    child_dataset_id: int
    child_dataset_name: str
    child_version: int
    child_column: str
    relationship_type: str
    suggested_cardinality: str
    confidence_score: float
    validation: RelationshipValidationResult
    evidence: dict[str, Any]
    recommendation_status: str = "Pending Confirmation"


def _missing_mask(series: pd.Series) -> pd.Series:
    is_na = series.isna()
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return is_na
    return is_na | (series.astype("string").str.strip() == "")


def _is_key_like(col_name: str, col_meta: dict[str, Any]) -> bool:
    low = col_name.lower()
    dtype = str(col_meta.get("detected_dtype", ""))
    sem = str(col_meta.get("semantic_type", ""))
    if dtype == "ID" or sem == "Business Identifier":
        return True
    if bool(col_meta.get("is_business_key")) or bool(col_meta.get("is_potential_id")):
        return True
    return low == "id" or low.endswith("_id") or low.endswith("_code") or low.endswith("_key")


def _types_compatible(parent_dtype: str | None, child_dtype: str | None) -> bool:
    """Check whether parent and child logical data types are join-compatible."""
    p = (parent_dtype or "Text").strip()
    c = (child_dtype or "Text").strip()
    if p == "Empty" or c == "Empty":
        return False
    if p == c:
        return True
    string_compat = {"ID", "Text"}
    if p in string_compat and c in string_compat:
        return True
    return False


def _col_name_similarity_score(p_col: str, c_col: str) -> tuple[float, str]:
    pl = p_col.strip().lower()
    cl = c_col.strip().lower()
    if pl == cl:
        return 20.0, "exact_name_match"
    p_toks = {t for t in re.split(r"[^a-z0-9]+", pl) if t and t not in ("id", "code", "key", "fk", "pk")}
    c_toks = {t for t in re.split(r"[^a-z0-9]+", cl) if t and t not in ("id", "code", "key", "fk", "pk")}
    if p_toks and c_toks and (p_toks & c_toks):
        return 12.0, "shared_root_token"
    return 0.0, "different_column_names"


def _parse_column_list(columns: str | list[str] | tuple[str, ...]) -> list[str]:
    if isinstance(columns, str):
        return [c.strip() for c in columns.split(",") if c.strip()]
    return [str(c).strip() for c in columns if str(c).strip()]


def _canonical_key_series(series: pd.Series) -> pd.Series:
    """Convert non-null series values to normalized key strings (handling int-like floats cleanly)."""
    if pd.api.types.is_float_dtype(series):
        def _fmt(v: Any) -> str:
            if pd.isna(v):
                return ""
            fv = float(v)
            return str(int(fv)) if fv.is_integer() else str(fv)
        return series.map(_fmt)
    return series.astype("string").str.strip().fillna("")


def compute_relationship_confidence(
    *,
    overlap_ratio: float,
    parent_uniqueness_ratio: float,
    name_pts: float,
    name_reason: str,
    type_compatible: bool,
    parent_is_business_key: bool,
    parent_is_potential_id: bool,
    duplicate_parent_keys: int,
    child_fk_completeness_pct: float | None,
    matched_count: int,
    orphan_count: int,
    null_fk_count: int,
    parent_uniqueness_pct: float | None,
    referential_integrity_pct: float | None,
    is_composite_key: bool = False,
) -> tuple[float, dict[str, Any]]:
    """Compute evidence-strength confidence (0-100) separately from Referential Integrity (%)."""
    overlap_pts = overlap_ratio * 35.0
    uniq_pts = parent_uniqueness_ratio * 25.0
    type_pts = 10.0 if type_compatible else 0.0
    bkey_pts = 10.0 if parent_is_business_key else (5.0 if parent_is_potential_id else 0.0)
    penalty = 0.0
    if duplicate_parent_keys > 0:
        penalty += 15.0
    if child_fk_completeness_pct is not None and child_fk_completeness_pct < 75.0:
        penalty += 10.0

    confidence = round(
        max(5.0, min(98.0, overlap_pts + uniq_pts + name_pts + type_pts + bkey_pts - penalty)),
        2,
    )
    evidence = {
        "confidence_note": "Evidence-strength score (0-100), not a statistical probability or RI guarantee.",
        "confidence_vs_ri_explanation": (
            "Discovery/proposal confidence measures structural and match-evidence strength "
            "(column names, parent key uniqueness, data types, and sample overlap). "
            "Referential Integrity (%) measures exact non-null child key validity against parent records "
            "and may be below 100% when orphan records exist."
        ),
        "name_match": name_reason,
        "is_composite_key": is_composite_key,
        "value_overlap_pct": referential_integrity_pct,
        "parent_uniqueness_pct": parent_uniqueness_pct,
        "parent_is_business_key": parent_is_business_key,
        "type_compatible": type_compatible,
        "matched_count": matched_count,
        "orphan_count": orphan_count,
        "null_fk_count": null_fk_count,
        "score_components": {
            "value_overlap_pts": round(overlap_pts, 2),
            "parent_uniqueness_pts": round(uniq_pts, 2),
            "column_name_pts": round(name_pts, 2),
            "type_compatibility_pts": round(type_pts, 2),
            "business_key_pts": round(bkey_pts, 2),
            "penalty_pts": round(penalty, 2),
        },
    }
    return confidence, evidence


def score_relationship_proposal(
    *,
    validation: RelationshipValidationResult,
    parent_columns: list[str],
    child_columns: list[str],
    parent_columns_meta: list[dict[str, Any]],
    parent_business_keys: list[str],
) -> tuple[float, dict[str, Any]]:
    """Score evidence strength for a manual single-column or composite-key proposal."""
    if len(parent_columns) == 1:
        name_pts, name_reason = _col_name_similarity_score(parent_columns[0], child_columns[0])
    else:
        pair_scores = [_col_name_similarity_score(p, c)[0] for p, c in zip(parent_columns, child_columns)]
        name_pts = round(sum(pair_scores) / len(pair_scores), 2) if pair_scores else 0.0
        name_reason = "composite_exact_names" if name_pts == 20.0 else (
            "composite_partial_names" if name_pts > 0 else "composite_different_names"
        )

    p_meta_map = {str(c["column_name"]): c for c in parent_columns_meta}
    p_is_bkey = bool(parent_business_keys) and set(parent_columns).issubset(set(parent_business_keys))
    p_is_pot_id = all(_is_key_like(c, p_meta_map.get(c, {})) for c in parent_columns)
    overlap_ratio = (validation.matched_count / validation.child_non_null) if validation.child_non_null > 0 else 0.0
    p_uniq_ratio = (
        (validation.parent_unique_count / validation.parent_non_null)
        if validation.parent_non_null > 0
        else 0.0
    )
    return compute_relationship_confidence(
        overlap_ratio=overlap_ratio,
        parent_uniqueness_ratio=p_uniq_ratio,
        name_pts=name_pts,
        name_reason=name_reason,
        type_compatible=validation.type_compatible,
        parent_is_business_key=p_is_bkey,
        parent_is_potential_id=p_is_pot_id,
        duplicate_parent_keys=validation.duplicate_parent_keys,
        child_fk_completeness_pct=validation.child_fk_completeness_pct,
        matched_count=validation.matched_count,
        orphan_count=validation.orphan_count,
        null_fk_count=validation.null_fk_count,
        parent_uniqueness_pct=validation.parent_uniqueness_pct,
        referential_integrity_pct=validation.referential_integrity_pct,
        is_composite_key=len(parent_columns) > 1,
    )


def validate_relationship(
    *,
    parent_df: pd.DataFrame,
    parent_column: str | list[str],
    child_df: pd.DataFrame,
    child_column: str | list[str],
    relationship_type: str = "One-to-Many",
    parent_dtype: str | None = None,
    child_dtype: str | None = None,
    parent_dtypes: list[str | None] | None = None,
    child_dtypes: list[str | None] | None = None,
) -> RelationshipValidationResult:
    """Validate a single-column or composite-key parent-child relationship against actual DataFrame values."""
    p_cols = _parse_column_list(parent_column)
    c_cols = _parse_column_list(child_column)
    if not p_cols or not c_cols or len(p_cols) != len(c_cols):
        raise ValueError("Parent and child key column lists must be non-empty and of equal arity.")
    for col in p_cols:
        if col not in parent_df.columns:
            raise ValueError(f"Parent column '{col}' not found.")
    for col in c_cols:
        if col not in child_df.columns:
            raise ValueError(f"Child column '{col}' not found.")

    is_composite = len(p_cols) > 1
    p_col_label = ",".join(p_cols)

    p_miss_list = [_missing_mask(parent_df[c]) for c in p_cols]
    c_miss_list = [_missing_mask(child_df[c]) for c in c_cols]

    p_miss_any = p_miss_list[0].copy()
    for m in p_miss_list[1:]:
        p_miss_any = p_miss_any | m

    c_miss_any = c_miss_list[0].copy()
    c_miss_all = c_miss_list[0].copy()
    for m in c_miss_list[1:]:
        c_miss_any = c_miss_any | m
        c_miss_all = c_miss_all & m

    p_total = int(len(parent_df))
    c_total = int(len(child_df))
    p_non_null_mask = ~p_miss_any
    c_non_null_mask = ~c_miss_any

    p_non_null_cnt = int(p_non_null_mask.sum())
    c_non_null_cnt = int(c_non_null_mask.sum())
    null_fk_count = int(c_total - c_non_null_cnt)
    all_null_fk_count = int(c_miss_all.sum())
    partial_null_fk_count = int((c_miss_any & ~c_miss_all).sum()) if is_composite else 0
    child_fk_comp_pct = round((c_non_null_cnt / c_total) * 100.0, 2) if c_total > 0 else None

    if not is_composite:
        p_keys_list = _canonical_key_series(parent_df.loc[p_non_null_mask, p_cols[0]]).tolist()
        c_keys_list = _canonical_key_series(child_df.loc[c_non_null_mask, c_cols[0]]).tolist()
        p_key_display = [str(k) for k in p_keys_list]
        c_key_display = [str(k) for k in c_keys_list]
    else:
        p_comp_cols = [_canonical_key_series(parent_df.loc[p_non_null_mask, c]).tolist() for c in p_cols]
        c_comp_cols = [_canonical_key_series(child_df.loc[c_non_null_mask, c]).tolist() for c in c_cols]
        p_keys_list = list(zip(*p_comp_cols)) if p_non_null_cnt > 0 else []
        c_keys_list = list(zip(*c_comp_cols)) if c_non_null_cnt > 0 else []
        p_key_display = [" | ".join(k) for k in p_keys_list]
        c_key_display = [" | ".join(k) for k in c_keys_list]

    p_unique_cnt = int(len(set(p_keys_list))) if p_non_null_cnt > 0 else 0
    p_counts: dict[Any, int] = {}
    for k in p_keys_list:
        p_counts[k] = p_counts.get(k, 0) + 1
    dup_parent_keys = int(sum(cnt for cnt in p_counts.values() if cnt > 1)) if p_non_null_cnt > 0 else 0
    parent_uniq_pct = round((p_unique_cnt / p_non_null_cnt) * 100.0, 2) if p_non_null_cnt > 0 else None

    c_unique_cnt = int(len(set(c_keys_list))) if c_non_null_cnt > 0 else 0
    c_uniq_ratio = (c_unique_cnt / c_non_null_cnt) if c_non_null_cnt > 0 else 0.0
    p_uniq_ratio = (p_unique_cnt / p_non_null_cnt) if p_non_null_cnt > 0 else 0.0

    if p_uniq_ratio >= 0.95 and c_uniq_ratio >= 0.95 and p_non_null_cnt > 0 and c_non_null_cnt > 0:
        suggested_card = "One-to-One"
    elif p_uniq_ratio >= 0.90:
        suggested_card = "One-to-Many"
    elif c_uniq_ratio >= 0.90:
        suggested_card = "Many-to-One"
    else:
        suggested_card = "Many-to-Many"

    p_dt_list = parent_dtypes if parent_dtypes is not None else [parent_dtype] * len(p_cols)
    c_dt_list = child_dtypes if child_dtypes is not None else [child_dtype] * len(c_cols)
    type_ok = all(_types_compatible(pd_t, cd_t) for pd_t, cd_t in zip(p_dt_list, c_dt_list))
    if any(t is None for t in p_dt_list) or any(t is None for t in c_dt_list):
        for p_col_i, c_col_i, pd_t, cd_t in zip(p_cols, c_cols, p_dt_list, c_dt_list):
            if pd_t is None or cd_t is None:
                p_num = pd.api.types.is_numeric_dtype(parent_df[p_col_i])
                c_num = pd.api.types.is_numeric_dtype(child_df[c_col_i])
                if p_num != c_num and p_non_null_cnt > 0 and c_non_null_cnt > 0:
                    p_set_i = set(_canonical_key_series(parent_df.loc[p_non_null_mask, p_col_i]).tolist())
                    c_set_i = set(_canonical_key_series(child_df.loc[c_non_null_mask, c_col_i]).tolist())
                    if not (p_set_i & c_set_i):
                        type_ok = False

    if c_non_null_cnt == 0:
        return RelationshipValidationResult(
            relationship_type=relationship_type,
            suggested_cardinality=suggested_card,
            recommended_status="Not Assessed - No Non-Null Keys",
            parent_total=p_total,
            parent_non_null=p_non_null_cnt,
            parent_unique_count=p_unique_cnt,
            duplicate_parent_keys=dup_parent_keys,
            parent_uniqueness_pct=parent_uniq_pct,
            child_total=c_total,
            child_non_null=0,
            null_fk_count=null_fk_count,
            child_fk_completeness_pct=child_fk_comp_pct,
            matched_count=0,
            orphan_count=0,
            missing_parent_keys=0,
            referential_integrity_pct=None,
            type_compatible=type_ok,
            sample_orphan_keys=[],
            evidence={
                "reason": "Zero non-null child foreign-key values available to evaluate.",
                "is_composite_key": is_composite,
                "parent_columns": p_cols,
                "child_columns": c_cols,
                "all_null_fk_count": all_null_fk_count,
                "partial_null_fk_count": partial_null_fk_count,
            },
        )

    parent_key_set = set(p_keys_list)
    matched_flags = [k in parent_key_set for k in c_keys_list]
    matched_count = int(sum(1 for m in matched_flags if m))
    orphan_count = int(c_non_null_cnt - matched_count)
    orphan_vals = [disp for disp, m in zip(c_key_display, matched_flags) if not m]
    distinct_orphans = sorted(set(orphan_vals))
    ri_pct = round((matched_count / c_non_null_cnt) * 100.0, 2)

    has_one_to_many_dup_parent = relationship_type in ("One-to-One", "One-to-Many") and dup_parent_keys > 0
    if orphan_count == 0 and type_ok and not has_one_to_many_dup_parent:
        rec_status = "Confirmed Valid"
    else:
        rec_status = "Broken / Orphans Found"

    issues_noted: list[str] = []
    if not type_ok:
        issues_noted.append(f"Incompatible column types ({p_dt_list} vs {c_dt_list}).")
    if has_one_to_many_dup_parent:
        issues_noted.append(f"Parent key '{p_col_label}' has {dup_parent_keys} duplicate key row(s) for '{relationship_type}'.")
    if orphan_count > 0:
        issues_noted.append(f"{orphan_count} child record(s) reference {len(distinct_orphans)} missing parent key(s).")
    if null_fk_count > 0:
        issues_noted.append(f"{null_fk_count} child record(s) have NULL/incomplete foreign key(s) (reported separately from orphans).")

    return RelationshipValidationResult(
        relationship_type=relationship_type,
        suggested_cardinality=suggested_card,
        recommended_status=rec_status,
        parent_total=p_total,
        parent_non_null=p_non_null_cnt,
        parent_unique_count=p_unique_cnt,
        duplicate_parent_keys=dup_parent_keys,
        parent_uniqueness_pct=parent_uniq_pct,
        child_total=c_total,
        child_non_null=c_non_null_cnt,
        null_fk_count=null_fk_count,
        child_fk_completeness_pct=child_fk_comp_pct,
        matched_count=matched_count,
        orphan_count=orphan_count,
        missing_parent_keys=len(distinct_orphans),
        referential_integrity_pct=ri_pct,
        type_compatible=type_ok,
        sample_orphan_keys=distinct_orphans[:20],
        evidence={
            "issues_noted": issues_noted,
            "is_composite_key": is_composite,
            "parent_columns": p_cols,
            "child_columns": c_cols,
            "all_null_fk_count": all_null_fk_count,
            "partial_null_fk_count": partial_null_fk_count,
            "parent_uniqueness_pct": parent_uniq_pct,
            "child_fk_completeness_pct": child_fk_comp_pct,
            "sample_orphan_keys": distinct_orphans[:20],
        },
    )


def discover_candidate_relationships(
    datasets: list[DatasetRelationCandidateInput],
    *,
    min_confidence: float = 50.0,
) -> list[DiscoveredRelationship]:
    """Discover potential parent->child relationships using value overlap, uniqueness, types, and metadata.

    Never auto-confirms relationships: every candidate starts as 'Pending Confirmation'.
    """
    candidates: list[DiscoveredRelationship] = []

    for parent in datasets:
        p_meta_map = {str(c["column_name"]): c for c in parent.columns_meta}
        for child in datasets:
            if parent.dataset_id == child.dataset_id or parent.logical_dataset_id == child.logical_dataset_id:
                continue
            c_meta_map = {str(c["column_name"]): c for c in child.columns_meta}

            for p_col in [str(c) for c in parent.df.columns]:
                pm = p_meta_map.get(p_col, {})
                if not _is_key_like(p_col, pm):
                    continue
                p_dtype = str(pm.get("detected_dtype", "Text"))
                if p_dtype in ("Empty", "Boolean", "Date", "Email"):
                    continue

                for c_col in [str(c) for c in child.df.columns]:
                    cm = c_meta_map.get(c_col, {})
                    if not _is_key_like(c_col, cm):
                        continue
                    c_dtype = str(cm.get("detected_dtype", "Text"))
                    if not _types_compatible(p_dtype, c_dtype):
                        continue

                    val = validate_relationship(
                        parent_df=parent.df,
                        parent_column=p_col,
                        child_df=child.df,
                        child_column=c_col,
                        relationship_type="One-to-Many",
                        parent_dtype=p_dtype,
                        child_dtype=c_dtype,
                    )
                    if val.child_non_null == 0 or val.matched_count == 0 or val.referential_integrity_pct is None:
                        continue

                    overlap_ratio = val.matched_count / val.child_non_null
                    p_uniq_ratio = (val.parent_unique_count / val.parent_non_null) if val.parent_non_null > 0 else 0.0
                    c_uniq_ratio = (
                        len(set(_canonical_key_series(child.df.loc[~_missing_mask(child.df[c_col]), c_col]).tolist()))
                        / val.child_non_null
                    )
                    name_pts, name_reason = _col_name_similarity_score(p_col, c_col)

                    # False-positive prevention: require strong actual value overlap
                    if name_pts == 0.0 and overlap_ratio < 0.50:
                        continue
                    if overlap_ratio < 0.25:
                        continue

                    # Direction check: parent must be standalone key-holder (not half of a composite junction key)
                    p_is_bkey = p_col in (parent.business_key_columns or [])
                    p_is_standalone_pk = (
                        len(parent.business_key_columns or []) == 1
                        and p_col == parent.business_key_columns[0]
                    )
                    c_is_standalone_pk = (
                        len(child.business_key_columns or []) == 1
                        and c_col == child.business_key_columns[0]
                    )
                    if parent.classification_category == "Relational / Mapping Data" and not p_is_standalone_pk:
                        continue
                    # Avoid suggesting child-to-parent reverse direction when child repeats FKs and parent is unique
                    if p_uniq_ratio < 0.80 and not p_is_standalone_pk:
                        continue
                    if p_uniq_ratio < c_uniq_ratio and not p_is_standalone_pk:
                        continue
                    # For 1:1 ties (both unique), prefer Master/Reference standalone PK as parent
                    if abs(p_uniq_ratio - c_uniq_ratio) < 0.05 and p_uniq_ratio >= 0.95:
                        if c_is_standalone_pk and not p_is_standalone_pk:
                            continue
                        if not p_is_standalone_pk and child.classification_category in ("Master Data", "Reference Data"):
                            continue
                        if parent.classification_category in ("Relational / Mapping Data", "Transactional Data") and child.classification_category in ("Master Data", "Reference Data"):
                            continue

                    # Evidence-strength confidence score (0-100; explicitly NOT statistical probability)
                    confidence, evidence_base = compute_relationship_confidence(
                        overlap_ratio=overlap_ratio,
                        parent_uniqueness_ratio=p_uniq_ratio,
                        name_pts=name_pts,
                        name_reason=name_reason,
                        type_compatible=val.type_compatible,
                        parent_is_business_key=p_is_bkey,
                        parent_is_potential_id=bool(pm.get("is_potential_id")),
                        duplicate_parent_keys=val.duplicate_parent_keys,
                        child_fk_completeness_pct=val.child_fk_completeness_pct,
                        matched_count=val.matched_count,
                        orphan_count=val.orphan_count,
                        null_fk_count=val.null_fk_count,
                        parent_uniqueness_pct=val.parent_uniqueness_pct,
                        referential_integrity_pct=val.referential_integrity_pct,
                        is_composite_key=False,
                    )
                    if confidence < min_confidence:
                        continue

                    rel_type = val.suggested_cardinality
                    # Re-validate using suggested cardinality so duplicate parent checks reflect cardinality
                    final_val = (
                        val
                        if rel_type == "One-to-Many"
                        else validate_relationship(
                            parent_df=parent.df,
                            parent_column=p_col,
                            child_df=child.df,
                            child_column=c_col,
                            relationship_type=rel_type,
                            parent_dtype=p_dtype,
                            child_dtype=c_dtype,
                        )
                    )

                    evidence = {
                        **evidence_base,
                        "value_overlap_pct": final_val.referential_integrity_pct,
                        "parent_uniqueness_pct": final_val.parent_uniqueness_pct,
                        "matched_count": final_val.matched_count,
                        "orphan_count": final_val.orphan_count,
                        "null_fk_count": final_val.null_fk_count,
                    }
                    candidates.append(
                        DiscoveredRelationship(
                            parent_dataset_id=parent.dataset_id,
                            parent_dataset_name=parent.dataset_name,
                            parent_version=parent.version_number,
                            parent_column=p_col,
                            child_dataset_id=child.dataset_id,
                            child_dataset_name=child.dataset_name,
                            child_version=child.version_number,
                            child_column=c_col,
                            relationship_type=rel_type,
                            suggested_cardinality=rel_type,
                            confidence_score=confidence,
                            validation=final_val,
                            evidence=evidence,
                            recommendation_status="Pending Confirmation",
                        )
                    )

    candidates.sort(key=lambda r: (-r.confidence_score, r.parent_dataset_name, r.child_dataset_name))
    return candidates
