"""Database-independent 5-dimension Data Quality Engine for DataBridge."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from core.config import DEFAULT_SCORING_THRESHOLDS, DEFAULT_SCORING_WEIGHTS

QUALITY_DIMENSIONS: tuple[str, ...] = (
    "Completeness",
    "Uniqueness",
    "Validity",
    "Consistency",
    "Referential Integrity",
)

SEVERITY_LEVELS: tuple[str, ...] = (
    "Critical",
    "High",
    "Medium",
    "Low",
    "Informational",
)

REVIEW_STATUSES: tuple[str, ...] = (
    "Open",
    "Under Review",
    "Resolved",
    "Accepted Risk",
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLASH_DATE_RE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
STRUCT_ID_RE = re.compile(r"^([A-Za-z]{2,6})([-_])(\d{2,6})$")
DATE_FORMATS: tuple[str, ...] = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d")

COUNTRY_ALIASES: dict[str, str] = {
    "USA": "United States",
    "U.S.A.": "United States",
    "US": "United States",
    "U.S.": "United States",
    "UK": "United Kingdom",
    "U.K.": "United Kingdom",
    "DE": "Germany",
    "CH": "Switzerland",
    "NL": "Netherlands",
    "FR": "France",
    "BE": "Belgium",
    "CA": "Canada",
    "BR": "Brazil",
}

UNIT_ALIASES: dict[str, str] = {
    "KG": "kg",
    "Kilograms": "kg",
    "Kilogram": "kg",
    "kilograms": "kg",
    "G": "g",
    "Grams": "g",
    "Gram": "g",
    "L": "l",
    "Liters": "l",
}

DEFAULT_NUMERIC_DOMAIN_SPECS: dict[str, dict[str, Any]] = {
    "unit_weight_g": {"min": 0.0, "exclusive_min": True, "rationale": "Physical unit weight must be > 0."},
    "unit_price_usd": {"min": 0.0, "exclusive_min": True, "rationale": "Unit price must be > 0."},
    "shelf_life_days": {"min": 0.0, "exclusive_min": True, "rationale": "Shelf life days must be > 0."},
    "capacity_tons_month": {"min": 0.0, "exclusive_min": True, "rationale": "Plant capacity must be > 0."},
    "quantity": {"min": 0.0, "exclusive_min": True, "rationale": "Transaction quantity must be > 0."},
    "batch_qty_kg": {"min": 0.0, "exclusive_min": True, "rationale": "Production batch quantity must be > 0."},
    "credit_limit_usd": {"min": 0.0, "exclusive_min": False, "rationale": "Credit limit cannot be negative (>= 0)."},
    "total_amount_usd": {"min": 0.0, "exclusive_min": False, "rationale": "Total transaction amount cannot be negative (>= 0)."},
    "lead_time_days": {"min": 0.0, "exclusive_min": False, "rationale": "Supplier lead time cannot be negative (>= 0)."},
    "percentage_share": {"min": 0.0, "max": 100.0, "rationale": "Composition share must be within [0, 100]%."},
}

LEGAL_ENTITY_SUFFIXES: set[str] = {
    "ltd", "limited", "co", "corp", "corporation", "inc", "incorporated",
    "llc", "gmbh", "sa", "ag", "plc", "bv", "nv", "partners",
}


@dataclass(frozen=True)
class QualityRuleDefinition:
    """Configurable rule metadata and runtime parameters."""

    rule_id: str
    rule_name: str
    dimension: str
    description: str
    rule_type: str  # default | metadata_driven | custom
    default_severity: str
    is_enabled: bool = True
    config: dict[str, Any] = field(default_factory=dict)


DEFAULT_QUALITY_RULES: tuple[QualityRuleDefinition, ...] = (
    QualityRuleDefinition(
        rule_id="COMP_EMPTY_COL",
        rule_name="Completely Empty Column",
        dimension="Completeness",
        description="Detects columns where 100% of records are NULL, empty, or whitespace-only.",
        rule_type="default",
        default_severity="Medium",
    ),
    QualityRuleDefinition(
        rule_id="COMP_REQ_NULL",
        rule_name="Required Field Completeness",
        dimension="Completeness",
        description="Detects missing, empty, or whitespace-only values in columns marked as required.",
        rule_type="metadata_driven",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="COMP_OPT_NULL",
        rule_name="Optional Field Missing Values",
        dimension="Completeness",
        description="Detects missing values in optional non-empty columns.",
        rule_type="default",
        default_severity="Low",
    ),
    QualityRuleDefinition(
        rule_id="UNIQ_EXACT_ROW",
        rule_name="Exact Duplicate Rows",
        dimension="Uniqueness",
        description="Detects records that are completely identical across all columns.",
        rule_type="default",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="UNIQ_DUP_ID",
        rule_name="Business Key Uniqueness",
        dimension="Uniqueness",
        description="Detects duplicate non-null values in single-column business identifiers.",
        rule_type="metadata_driven",
        default_severity="Critical",
    ),
    QualityRuleDefinition(
        rule_id="UNIQ_COMPOSITE_DUP",
        rule_name="Composite Business Key Uniqueness",
        dimension="Uniqueness",
        description="Detects duplicate non-null tuples across multi-column composite business keys.",
        rule_type="metadata_driven",
        default_severity="Critical",
    ),
    QualityRuleDefinition(
        rule_id="UNIQ_FUZZY_ENTITY",
        rule_name="Near-Duplicate Entity Names",
        dimension="Uniqueness",
        description="Detects potential duplicate entity names using TF-IDF and character similarity.",
        rule_type="default",
        default_severity="Medium",
    ),
    QualityRuleDefinition(
        rule_id="VAL_EMAIL_FMT",
        rule_name="Email Format Validation",
        dimension="Validity",
        description="Checks non-null email values against standard email syntax.",
        rule_type="default",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="VAL_DATE_PARSE",
        rule_name="Calendar Date Validity",
        dimension="Validity",
        description="Checks non-null date strings parse as valid calendar dates.",
        rule_type="default",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="VAL_DATE_ORDER",
        rule_name="Chronological Date Order",
        dimension="Validity",
        description="Validates logical date pairs such as expiry_date >= production_date.",
        rule_type="default",
        default_severity="Critical",
    ),
    QualityRuleDefinition(
        rule_id="VAL_NUM_RANGE",
        rule_name="Numeric Range & Bounds",
        dimension="Validity",
        description="Validates non-null numeric metrics against configured min/max limits or inspectable domain defaults.",
        rule_type="default",
        default_severity="High",
        config={"use_default_domain_ranges": True, "numeric_ranges": {}},
    ),
    QualityRuleDefinition(
        rule_id="VAL_ID_PATTERN",
        rule_name="Identifier Format Pattern",
        dimension="Validity",
        description="Validates identifier columns against configured or dominant structural ID patterns.",
        rule_type="default",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="VAL_ALLOWED_VALUES",
        rule_name="Allowed Categorical Values",
        dimension="Validity",
        description="Checks non-null categorical values against explicitly configured allowed sets.",
        rule_type="custom",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="CONS_COUNTRY_VARIANT",
        rule_name="Canonical Country Naming",
        dimension="Consistency",
        description="Identifies non-canonical country codes or abbreviations mixed with full country names.",
        rule_type="default",
        default_severity="Medium",
    ),
    QualityRuleDefinition(
        rule_id="CONS_UNIT_VARIANT",
        rule_name="Canonical Unit of Measure",
        dimension="Consistency",
        description="Identifies inconsistent unit-of-measure representations within a column.",
        rule_type="default",
        default_severity="Medium",
    ),
    QualityRuleDefinition(
        rule_id="CONS_DATE_FORMAT",
        rule_name="Consistent Date Formatting",
        dimension="Consistency",
        description="Detects mixed date formatting styles (e.g. DD/MM/YYYY vs YYYY-MM-DD).",
        rule_type="default",
        default_severity="Low",
    ),
    QualityRuleDefinition(
        rule_id="CONS_CASE_WHITESPACE",
        rule_name="Capitalization & Whitespace Consistency",
        dimension="Consistency",
        description="Detects values differing only by capitalization or extra spacing.",
        rule_type="default",
        default_severity="Medium",
    ),
    QualityRuleDefinition(
        rule_id="CONS_CROSS_COLUMN",
        rule_name="Cross-Column Consistency",
        dimension="Consistency",
        description="Evaluates configured multi-column logical consistency rules.",
        rule_type="custom",
        default_severity="High",
    ),
    QualityRuleDefinition(
        rule_id="REF_ORPHAN_FK",
        rule_name="Confirmed Foreign-Key Integrity",
        dimension="Referential Integrity",
        description="Verifies non-null foreign keys in confirmed relationships exist in parent datasets.",
        rule_type="metadata_driven",
        default_severity="Critical",
    ),
)


@dataclass(frozen=True)
class ConfirmedRelationshipCheck:
    """Confirmed parent-child relationship input for Referential Integrity evaluation."""

    relationship_id: int
    parent_dataset_id: int
    parent_dataset_name: str
    parent_column: str
    child_column: str
    parent_valid_keys: set[str]
    parent_valid_composite_keys: set[tuple[str, ...]] = field(default_factory=set)


@dataclass(frozen=True)
class QualityEvaluationInput:
    """Pure domain input for evaluating a dataset version."""

    dataset_id: int
    dataset_name: str
    df: pd.DataFrame
    columns_meta: list[dict[str, Any]]
    business_key_columns: list[str]
    confirmed_relationships: list[ConfirmedRelationshipCheck] = field(default_factory=list)
    rules: list[QualityRuleDefinition] | None = None
    weights: dict[str, float] | None = None
    thresholds: dict[str, Any] | None = None
    rule_overrides: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DetectedIssue:
    """Structured data quality finding ready for persistence and Issue Explorer."""

    rule_id: str
    rule_name: str
    dimension: str
    column_name: str | None
    severity: str
    affected_count: int
    explanation: str
    suggested_correction: str
    evidence: dict[str, Any]
    affected_row_indices: list[int]
    affected_record_keys: list[str]


@dataclass(frozen=True)
class RuleEvaluationResult:
    """Outcome of a single rule execution (Passed, Failed, Skipped, or Not Assessed)."""

    rule_id: str
    rule_name: str
    dimension: str
    target_columns: list[str]
    rule_type: str
    severity: str
    is_enabled: bool
    evaluation_status: str  # Passed | Failed | Skipped | Not Assessed
    affected_rows: int
    evidence: dict[str, Any]


@dataclass(frozen=True)
class DimensionEvaluationResult:
    """Per-dimension scoring and evidence without double-counting."""

    dimension: str
    score: float | None
    assessment_status: str  # Assessed | Not Assessed | Cannot Assess - No Records
    total_evaluated: int
    passing_count: int
    failing_count: int
    issue_count: int
    configured_weight: float
    effective_weight: float | None
    evidence: dict[str, Any]


@dataclass(frozen=True)
class QualityAssessmentResult:
    """Complete quality evaluation output for a dataset version."""

    dataset_id: int
    total_rows: int
    completeness_score: float | None
    uniqueness_score: float | None
    validity_score: float | None
    consistency_score: float | None
    referential_score: float | None
    overall_quality_score: float | None
    readiness_tier: str
    total_issues_count: int
    critical_issues_count: int
    weights_snapshot: dict[str, float]
    dimensions: dict[str, DimensionEvaluationResult]
    rule_results: list[RuleEvaluationResult]
    issues: list[DetectedIssue]
    evidence: dict[str, Any]


def _missing_mask(series: pd.Series) -> pd.Series:
    """Return True for NULL, NaN, empty strings, and whitespace-only values."""
    is_na = series.isna()
    if pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series):
        return is_na
    as_str = series.astype("string").str.strip()
    return is_na | (as_str == "")


def _parse_date(val: str) -> datetime | None:
    s = val.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _extract_record_keys(df: pd.DataFrame, row_indices: list[int], bkeys: list[str], limit: int = 100) -> list[str]:
    """Return non-PII record identifiers or 1-based row labels for affected rows."""
    keys: list[str] = []
    valid_bkeys = [k for k in bkeys if k in df.columns]
    for idx in row_indices[:limit]:
        if valid_bkeys:
            parts = []
            for k in valid_bkeys:
                val = df.at[idx, k]
                parts.append(f"Row {idx + 1}:NULL" if pd.isna(val) or str(val).strip() == "" else str(val).strip())
            keys.append(" | ".join(parts))
        else:
            keys.append(f"Row {idx + 1}")
    return keys


def _numeric_tokens(text: str) -> list[str]:
    return re.findall(r"\d+", text)


def _core_entity_tokens(text: str) -> list[str]:
    """Normalize punctuation and strip trailing legal suffixes for entity comparison."""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    tokens = [t for t in cleaned.split() if t]
    while len(tokens) > 1 and tokens[-1] in LEGAL_ENTITY_SUFFIXES:
        tokens.pop()
    return tokens


def _is_plausible_entity_duplicate(
    norm_a: str,
    norm_b: str,
    tfidf_sim: float,
    cutoff: float,
) -> tuple[bool, float, str]:
    """Compare two normalized entity names while rejecting genuinely distinct core words."""
    seq_ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    core_a_toks = _core_entity_tokens(norm_a)
    core_b_toks = _core_entity_tokens(norm_b)
    core_a = " ".join(core_a_toks)
    core_b = " ".join(core_b_toks)

    if core_a == core_b and core_a:
        score = max(tfidf_sim, seq_ratio, 0.92)
        return score >= cutoff, round(score, 3), "identical core entity name with legal-suffix variant"

    # Reject short single-token substitutions between unrelated words (e.g., Oats vs Nuts, East vs West)
    if len(core_a_toks) == len(core_b_toks) and len(core_a_toks) >= 2:
        diffs = [(ta, tb) for ta, tb in zip(core_a_toks, core_b_toks) if ta != tb]
        if len(diffs) == 1:
            ta, tb = diffs[0]
            tok_sim = difflib.SequenceMatcher(None, ta, tb).ratio()
            is_abbrev = (min(len(ta), len(tb)) >= 3) and (ta.startswith(tb) or tb.startswith(ta))
            if not is_abbrev:
                if max(len(ta), len(tb)) <= 5 and (ta[0] != tb[0] or tok_sim < 0.80):
                    return False, round(max(tfidf_sim, seq_ratio), 3), "distinct short core token"
                if tok_sim < 0.75:
                    return False, round(max(tfidf_sim, seq_ratio), 3), "distinct core token"

    core_seq = difflib.SequenceMatcher(None, core_a, core_b).ratio() if (core_a and core_b) else seq_ratio
    score = max(tfidf_sim, seq_ratio, core_seq if tfidf_sim >= 0.55 else 0.0)
    return score >= cutoff, round(score, 3), "high character & token similarity"


def _norm_weight_key(dim: str) -> str:
    return "referential_integrity" if dim == "Referential Integrity" else dim.lower()


def _resolve_rules(custom_rules: list[QualityRuleDefinition] | None) -> dict[str, QualityRuleDefinition]:
    base = {r.rule_id: r for r in DEFAULT_QUALITY_RULES}
    if custom_rules:
        for r in custom_rules:
            base[r.rule_id] = r
    return base


def _eval_cross_column_rule(df: pd.DataFrame, rule_cfg: dict[str, Any]) -> tuple[list[int], str]:
    """Evaluate a configured cross-column consistency rule on non-null rows."""
    rtype = rule_cfg.get("type")
    if rtype == "lt_or_eq":
        left, right = rule_cfg["left"], rule_cfg["right"]
        if left not in df.columns or right not in df.columns:
            return [], ""
        l_num = pd.to_numeric(df[left], errors="coerce")
        r_num = pd.to_numeric(df[right], errors="coerce")
        both = l_num.notna() & r_num.notna()
        bad = both & (l_num > r_num)
        return [int(i) for i in df.index[bad].tolist()], f"'{left}' must be <= '{right}'."
    if rtype == "if_then_required":
        if_col, if_val, then_col = rule_cfg["if_col"], str(rule_cfg["if_val"]), rule_cfg["then_col"]
        if if_col not in df.columns or then_col not in df.columns:
            return [], ""
        cond = ~_missing_mask(df[if_col]) & (df[if_col].astype("string").str.strip() == if_val)
        bad = cond & _missing_mask(df[then_col])
        return [int(i) for i in df.index[bad].tolist()], f"When '{if_col}' == '{if_val}', '{then_col}' must be populated."
    return [], ""


def evaluate_dataset_quality(inp: QualityEvaluationInput) -> QualityAssessmentResult:
    """Evaluate a dataset across all 5 dimensions without side effects or double-counting."""
    df = inp.df.reset_index(drop=True)
    n_rows = int(len(df))
    rules_map = _resolve_rules(inp.rules)

    weights_cfg = dict(DEFAULT_SCORING_WEIGHTS)
    if inp.weights:
        weights_cfg.update(inp.weights)
    thresholds = dict(DEFAULT_SCORING_THRESHOLDS)
    if inp.thresholds:
        thresholds.update(inp.thresholds)

    # Empty dataset guard (0 records)
    if n_rows == 0:
        empty_dims: dict[str, DimensionEvaluationResult] = {}
        empty_rule_results: list[RuleEvaluationResult] = []
        for dim in QUALITY_DIMENSIONS:
            w = float(weights_cfg.get(_norm_weight_key(dim), 0.0))
            empty_dims[dim] = DimensionEvaluationResult(
                dimension=dim,
                score=None,
                assessment_status="Cannot Assess - No Records",
                total_evaluated=0,
                passing_count=0,
                failing_count=0,
                issue_count=0,
                configured_weight=w,
                effective_weight=None,
                evidence={"reason": "Dataset contains zero records."},
            )
        for r in rules_map.values():
            empty_rule_results.append(
                RuleEvaluationResult(
                    rule_id=r.rule_id,
                    rule_name=r.rule_name,
                    dimension=r.dimension,
                    target_columns=[],
                    rule_type=r.rule_type,
                    severity=r.default_severity,
                    is_enabled=r.is_enabled,
                    evaluation_status="Not Assessed" if r.is_enabled else "Skipped",
                    affected_rows=0,
                    evidence={"reason": "Dataset has 0 records."},
                )
            )
        return QualityAssessmentResult(
            dataset_id=inp.dataset_id,
            total_rows=0,
            completeness_score=None,
            uniqueness_score=None,
            validity_score=None,
            consistency_score=None,
            referential_score=None,
            overall_quality_score=None,
            readiness_tier="Cannot Assess - No Records",
            total_issues_count=0,
            critical_issues_count=0,
            weights_snapshot=weights_cfg,
            dimensions=empty_dims,
            rule_results=empty_rule_results,
            issues=[],
            evidence={
                "reason": "Cannot Assess - No Records",
                "tier_rationale": "Dataset contains 0 records; quality dimensions cannot be assessed.",
                "gate_reasons": ["Dataset contains 0 records."],
            },
        )

    col_meta_map = {str(c["column_name"]): c for c in inp.columns_meta}
    bkeys = [k for k in inp.business_key_columns if k in df.columns]
    overrides = inp.rule_overrides or {}

    issues: list[DetectedIssue] = []
    rule_results: list[RuleEvaluationResult] = []

    def add_rule_result(
        rule_def: QualityRuleDefinition,
        target_cols: list[str],
        status: str,
        affected: int,
        evidence: dict[str, Any],
    ) -> None:
        rule_results.append(
            RuleEvaluationResult(
                rule_id=rule_def.rule_id,
                rule_name=rule_def.rule_name,
                dimension=rule_def.dimension,
                target_columns=target_cols,
                rule_type=rule_def.rule_type,
                severity=rule_def.default_severity,
                is_enabled=rule_def.is_enabled,
                evaluation_status=status,
                affected_rows=affected,
                evidence=evidence,
            )
        )

    def add_issue(
        rule_def: QualityRuleDefinition,
        col_name: str | None,
        severity: str,
        indices: list[int],
        explanation: str,
        correction: str,
        evidence: dict[str, Any],
    ) -> None:
        clean_idx = sorted(set(int(i) for i in indices))
        issues.append(
            DetectedIssue(
                rule_id=rule_def.rule_id,
                rule_name=rule_def.rule_name,
                dimension=rule_def.dimension,
                column_name=col_name,
                severity=severity,
                affected_count=len(clean_idx),
                explanation=explanation,
                suggested_correction=correction,
                evidence=evidence,
                affected_row_indices=clean_idx,
                affected_record_keys=_extract_record_keys(df, clean_idx, bkeys),
            )
        )

    # Precompute missing masks once (missing values penalized ONLY in Completeness)
    miss_masks: dict[str, pd.Series] = {str(c): _missing_mask(df[c]) for c in df.columns}

    # =========================================================================
    # A. COMPLETENESS
    # =========================================================================
    empty_cols_hit: list[str] = []
    req_null_cols_hit: list[str] = []
    opt_null_cols_hit: list[str] = []
    empty_rule = rules_map["COMP_EMPTY_COL"]
    req_rule = rules_map["COMP_REQ_NULL"]
    opt_rule = rules_map["COMP_OPT_NULL"]

    required_cols = [
        str(c) for c in df.columns
        if bool(col_meta_map.get(str(c), {}).get("is_required", False)) or str(c) in bkeys
    ]
    if not required_cols:
        required_cols = [str(c) for c in df.columns]

    for col in [str(c) for c in df.columns]:
        miss_idx = [int(i) for i in df.index[miss_masks[col]].tolist()]
        if not miss_idx:
            continue
        if len(miss_idx) == n_rows:
            if empty_rule.is_enabled:
                empty_cols_hit.append(col)
                add_issue(
                    empty_rule,
                    col,
                    empty_rule.default_severity,
                    miss_idx,
                    f"Column '{col}' is completely unpopulated (100% missing across {n_rows} rows).",
                    f"Verify whether '{col}' is obsolete or backfill required source data.",
                    {"missing_count": len(miss_idx), "missing_pct": 100.0},
                )
        elif col in required_cols:
            if req_rule.is_enabled:
                req_null_cols_hit.append(col)
                sev = "Critical" if col in bkeys else req_rule.default_severity
                pct = round((len(miss_idx) / n_rows) * 100.0, 2)
                add_issue(
                    req_rule,
                    col,
                    sev,
                    miss_idx,
                    f"Required column '{col}' has {len(miss_idx)} missing/whitespace value(s) ({pct}%).",
                    f"Populate missing values in '{col}' before ERP migration.",
                    {"missing_count": len(miss_idx), "missing_pct": pct, "is_business_key": col in bkeys},
                )
        else:
            if opt_rule.is_enabled:
                opt_null_cols_hit.append(col)
                pct = round((len(miss_idx) / n_rows) * 100.0, 2)
                sev = "Medium" if pct >= float(thresholds["high_missing_pct_threshold"]) else opt_rule.default_severity
                add_issue(
                    opt_rule,
                    col,
                    sev,
                    miss_idx,
                    f"Optional column '{col}' has {len(miss_idx)} missing value(s) ({pct}%).",
                    f"Review whether missing values in '{col}' are expected or require enrichment.",
                    {"missing_count": len(miss_idx), "missing_pct": pct},
                )

    add_rule_result(
        empty_rule,
        empty_cols_hit,
        "Skipped" if not empty_rule.is_enabled else ("Failed" if empty_cols_hit else "Passed"),
        n_rows if empty_cols_hit else 0,
        {"empty_columns": empty_cols_hit},
    )
    req_missing_cells = sum(int(miss_masks[c].sum()) for c in required_cols)
    req_total_cells = len(required_cols) * n_rows
    add_rule_result(
        req_rule,
        required_cols,
        "Skipped" if not req_rule.is_enabled else ("Failed" if req_null_cols_hit else "Passed"),
        req_missing_cells,
        {"required_columns": required_cols, "missing_cells": req_missing_cells, "total_cells": req_total_cells},
    )
    opt_cols = [str(c) for c in df.columns if str(c) not in required_cols and str(c) not in empty_cols_hit]
    opt_missing_cells = sum(int(miss_masks[c].sum()) for c in opt_cols)
    add_rule_result(
        opt_rule,
        opt_cols,
        "Skipped" if not opt_rule.is_enabled else ("Failed" if opt_null_cols_hit else "Passed"),
        opt_missing_cells,
        {"optional_columns_with_nulls": opt_null_cols_hit, "missing_cells": opt_missing_cells},
    )

    comp_passing = req_total_cells - req_missing_cells
    comp_score = round((comp_passing / req_total_cells) * 100.0, 2) if req_total_cells > 0 else 100.0
    comp_issue_cnt = sum(1 for i in issues if i.dimension == "Completeness")

    # =========================================================================
    # B. UNIQUENESS
    # =========================================================================
    uniq_failing_rows: set[int] = set()
    exact_row_rule = rules_map["UNIQ_EXACT_ROW"]
    dup_id_rule = rules_map["UNIQ_DUP_ID"]
    comp_dup_rule = rules_map["UNIQ_COMPOSITE_DUP"]
    fuzzy_rule = rules_map["UNIQ_FUZZY_ENTITY"]

    if exact_row_rule.is_enabled:
        exact_mask = df.duplicated(keep=False)
        exact_idx = [int(i) for i in df.index[exact_mask].tolist()]
        if exact_idx:
            uniq_failing_rows.update(exact_idx)
            add_issue(
                exact_row_rule,
                None,
                exact_row_rule.default_severity,
                exact_idx,
                f"Detected {len(exact_idx)} row(s) participating in exact full-row duplicates.",
                "Deduplicate identical records and confirm source extraction filters.",
                {"duplicate_row_count": len(exact_idx)},
            )
        add_rule_result(exact_row_rule, list(map(str, df.columns)), "Failed" if exact_idx else "Passed", len(exact_idx), {"affected_rows": len(exact_idx)})
    else:
        add_rule_result(exact_row_rule, [], "Skipped", 0, {})

    # Determine denominator for Uniqueness (non-null business-key rows, or total rows if no key)
    if bkeys:
        non_null_key_mask = pd.Series(True, index=df.index)
        for kc in bkeys:
            non_null_key_mask &= ~miss_masks[kc]
        uniq_total_evaluated = int(non_null_key_mask.sum())
    else:
        non_null_key_mask = pd.Series(True, index=df.index)
        uniq_total_evaluated = n_rows

    if len(bkeys) == 1 and dup_id_rule.is_enabled:
        kc = bkeys[0]
        key_series = df.loc[non_null_key_mask, kc].astype("string").str.strip()
        dup_sub = key_series.duplicated(keep=False)
        dup_idx = [int(i) for i in key_series.index[dup_sub].tolist()]
        if dup_idx:
            uniq_failing_rows.update(dup_idx)
            dup_vals = sorted(set(key_series[dup_sub].tolist()))[:10]
            add_issue(
                dup_id_rule,
                kc,
                dup_id_rule.default_severity,
                dup_idx,
                f"Business key '{kc}' has {len(dup_idx)} rows sharing duplicate identifier(s).",
                f"Resolve duplicate keys in '{kc}' before loading master/transactional targets.",
                {"duplicate_keys_sample_count": len(dup_vals), "affected_rows": len(dup_idx)},
            )
        add_rule_result(dup_id_rule, [kc], "Failed" if dup_idx else "Passed", len(dup_idx), {"business_key": kc})
    else:
        add_rule_result(dup_id_rule, bkeys if len(bkeys) == 1 else [], "Skipped" if len(bkeys) != 1 or not dup_id_rule.is_enabled else "Passed", 0, {"reason": "Single business key not applicable."})

    if len(bkeys) >= 2 and comp_dup_rule.is_enabled:
        sub_df = df.loc[non_null_key_mask, bkeys].copy()
        for kc in bkeys:
            sub_df[kc] = sub_df[kc].astype("string").str.strip()
        dup_sub = sub_df.duplicated(subset=bkeys, keep=False)
        dup_idx = [int(i) for i in sub_df.index[dup_sub].tolist()]
        if dup_idx:
            uniq_failing_rows.update(dup_idx)
            add_issue(
                comp_dup_rule,
                ",".join(bkeys),
                comp_dup_rule.default_severity,
                dup_idx,
                f"Composite business key ({', '.join(bkeys)}) has {len(dup_idx)} conflicting duplicate rows.",
                f"Consolidate or remove duplicate ({', '.join(bkeys)}) combinations.",
                {"composite_key": bkeys, "affected_rows": len(dup_idx)},
            )
        add_rule_result(comp_dup_rule, bkeys, "Failed" if dup_idx else "Passed", len(dup_idx), {"composite_key": bkeys})
    else:
        add_rule_result(comp_dup_rule, bkeys if len(bkeys) >= 2 else [], "Skipped", 0, {"reason": "No composite business key configured."})

    # Fuzzy entity duplicate check on Entity Name columns (ignoring distinct numbered & distinct core-word entities)
    fuzzy_cutoff = float(fuzzy_rule.config.get("similarity_cutoff", thresholds.get("fuzzy_similarity_cutoff", 0.85)))
    fuzzy_cols_checked: list[str] = []
    fuzzy_hit_rows: set[int] = set()
    if fuzzy_rule.is_enabled:
        entity_name_cols = [
            str(c) for c in df.columns
            if col_meta_map.get(str(c), {}).get("semantic_type") == "Entity Name"
            or str(c).lower() in ("supplier_name", "account_name", "plant_name", "ingredient_name")
        ]
        for col in entity_name_cols:
            non_null_idx = [int(i) for i in df.index[~miss_masks[col]].tolist()]
            if len(non_null_idx) < 2 or len(non_null_idx) > 1500:
                continue
            fuzzy_cols_checked.append(col)
            raw_vals = [str(df.at[i, col]).strip() for i in non_null_idx]
            lower_vals = [re.sub(r"\s+", " ", v.lower()) for v in raw_vals]
            vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4))
            try:
                mat = vec.fit_transform(lower_vals)
            except ValueError:
                continue
            sim = cosine_similarity(mat)
            num_toks = [_numeric_tokens(v) for v in lower_vals]
            col_fuzzy_idx: set[int] = set()
            matched_pairs: list[dict[str, Any]] = []
            for a in range(len(lower_vals)):
                for b in range(a + 1, len(lower_vals)):
                    if lower_vals[a] == lower_vals[b]:
                        continue  # Casing/whitespace collisions handled in Consistency
                    if (num_toks[a] or num_toks[b]) and num_toks[a] != num_toks[b]:
                        continue  # Distinct numbered entities (e.g. Partner 01 vs Partner 02)
                    is_match, score, reason = _is_plausible_entity_duplicate(
                        lower_vals[a], lower_vals[b], float(sim[a, b]), fuzzy_cutoff
                    )
                    if is_match:
                        col_fuzzy_idx.add(non_null_idx[a])
                        col_fuzzy_idx.add(non_null_idx[b])
                        matched_pairs.append(
                            {
                                "row_a": non_null_idx[a] + 1,
                                "row_b": non_null_idx[b] + 1,
                                "similarity": score,
                                "reason": reason,
                            }
                        )
            if col_fuzzy_idx:
                fuzzy_hit_rows.update(col_fuzzy_idx)
                uniq_failing_rows.update(col_fuzzy_idx)
                add_issue(
                    fuzzy_rule,
                    col,
                    fuzzy_rule.default_severity,
                    sorted(col_fuzzy_idx),
                    f"Detected {len(col_fuzzy_idx)} potential near-duplicate entity records in '{col}' across {len(matched_pairs)} pair(s) (cutoff >= {fuzzy_cutoff:.2f}).",
                    f"Review candidate entity pairs in '{col}' and merge or standardize master records (no records modified automatically).",
                    {
                        "pair_count": len(matched_pairs),
                        "similarity_cutoff": fuzzy_cutoff,
                        "candidate_pairs": matched_pairs[:25],
                    },
                )
        add_rule_result(
            fuzzy_rule,
            fuzzy_cols_checked,
            "Failed" if fuzzy_hit_rows else ("Passed" if fuzzy_cols_checked else "Skipped"),
            len(fuzzy_hit_rows),
            {"checked_columns": fuzzy_cols_checked, "cutoff": fuzzy_cutoff},
        )
    else:
        add_rule_result(fuzzy_rule, [], "Skipped", 0, {})

    if uniq_total_evaluated == 0:
        uniq_score: float | None = None
        uniq_status = "Not Assessed"
        uniq_passing = 0
        uniq_failing = 0
    else:
        evaluated_failures = {i for i in uniq_failing_rows if bool(non_null_key_mask.iloc[i])} if bkeys else uniq_failing_rows
        uniq_failing = len(evaluated_failures)
        uniq_passing = max(0, uniq_total_evaluated - uniq_failing)
        uniq_score = round((uniq_passing / uniq_total_evaluated) * 100.0, 2)
        uniq_status = "Assessed"

    # =========================================================================
    # C. VALIDITY (non-null cells only -> never double-counts Completeness)
    # =========================================================================
    val_failing_rows: set[int] = set()
    email_rule = rules_map["VAL_EMAIL_FMT"]
    date_parse_rule = rules_map["VAL_DATE_PARSE"]
    date_order_rule = rules_map["VAL_DATE_ORDER"]
    num_range_rule = rules_map["VAL_NUM_RANGE"]
    id_pat_rule = rules_map["VAL_ID_PATTERN"]
    allowed_rule = rules_map["VAL_ALLOWED_VALUES"]

    # 1. Email validation
    if email_rule.is_enabled:
        email_cols = [
            str(c) for c in df.columns
            if col_meta_map.get(str(c), {}).get("detected_dtype") == "Email" or "email" in str(c).lower()
        ]
        bad_email_total = 0
        for col in email_cols:
            non_null = ~miss_masks[col]
            bad_mask = non_null & ~df[col].astype("string").str.strip().str.match(EMAIL_RE).fillna(False)
            bad_idx = [int(i) for i in df.index[bad_mask].tolist()]
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_email_total += len(bad_idx)
                add_issue(
                    email_rule,
                    col,
                    email_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' contains {len(bad_idx)} malformed email address(es).",
                    f"Correct or verify invalid email syntax in '{col}'.",
                    {"invalid_count": len(bad_idx)},
                )
        add_rule_result(email_rule, email_cols, "Failed" if bad_email_total else ("Passed" if email_cols else "Skipped"), bad_email_total, {"checked_columns": email_cols})
    else:
        add_rule_result(email_rule, [], "Skipped", 0, {})

    # 2. Date parsing
    date_cols = [
        str(c) for c in df.columns
        if col_meta_map.get(str(c), {}).get("detected_dtype") == "Date" or "date" in str(c).lower()
    ]
    parsed_dates_cache: dict[str, dict[int, datetime]] = {}
    if date_parse_rule.is_enabled:
        bad_date_total = 0
        for col in date_cols:
            parsed_map: dict[int, datetime] = {}
            bad_idx: list[int] = []
            for idx in df.index[~miss_masks[col]].tolist():
                raw = str(df.at[idx, col]).strip()
                dt = _parse_date(raw)
                if dt is None:
                    bad_idx.append(int(idx))
                else:
                    parsed_map[int(idx)] = dt
            parsed_dates_cache[col] = parsed_map
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_date_total += len(bad_idx)
                add_issue(
                    date_parse_rule,
                    col,
                    date_parse_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' has {len(bad_idx)} unparseable or impossible calendar date(s).",
                    f"Standardize '{col}' values to ISO YYYY-MM-DD dates.",
                    {"invalid_count": len(bad_idx)},
                )
        add_rule_result(date_parse_rule, date_cols, "Failed" if bad_date_total else ("Passed" if date_cols else "Skipped"), bad_date_total, {"checked_columns": date_cols})
    else:
        for col in date_cols:
            parsed_dates_cache[col] = {
                int(idx): dt
                for idx in df.index[~miss_masks[col]].tolist()
                for dt in [_parse_date(str(df.at[idx, col]).strip())]
                if dt is not None
            }
        add_rule_result(date_parse_rule, [], "Skipped", 0, {})

    # 3. Date order (production_date <= expiry_date, start_date <= end_date, or configured pairs)
    date_pairs = list(overrides.get("date_order_pairs", []))
    if not date_pairs and {"production_date", "expiry_date"}.issubset(df.columns):
        date_pairs.append(("production_date", "expiry_date"))
    if not date_pairs and {"start_date", "end_date"}.issubset(df.columns):
        date_pairs.append(("start_date", "end_date"))
    if date_order_rule.is_enabled and date_pairs:
        bad_order_total = 0
        checked_pair_cols: list[str] = []
        for start_col, end_col in date_pairs:
            if start_col not in df.columns or end_col not in df.columns:
                continue
            checked_pair_cols.extend([start_col, end_col])
            s_map = parsed_dates_cache.get(start_col, {})
            e_map = parsed_dates_cache.get(end_col, {})
            bad_idx = [idx for idx in s_map if idx in e_map and e_map[idx] < s_map[idx]]
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_order_total += len(bad_idx)
                add_issue(
                    date_order_rule,
                    end_col,
                    date_order_rule.default_severity,
                    bad_idx,
                    f"{len(bad_idx)} record(s) have '{end_col}' earlier than '{start_col}'.",
                    f"Verify and correct production/expiry dates so '{end_col}' >= '{start_col}'.",
                    {"start_col": start_col, "end_col": end_col, "invalid_count": len(bad_idx)},
                )
        add_rule_result(date_order_rule, checked_pair_cols, "Failed" if bad_order_total else ("Passed" if checked_pair_cols else "Skipped"), bad_order_total, {"pairs": date_pairs})
    else:
        add_rule_result(date_order_rule, [], "Skipped", 0, {})

    # 4. Numeric range & type checks
    configured_ranges: dict[str, dict[str, Any]] = dict(num_range_rule.config.get("numeric_ranges", {}))
    configured_ranges.update(overrides.get("numeric_ranges", {}))
    use_default_domain_ranges = bool(
        overrides.get(
            "use_default_domain_ranges",
            num_range_rule.config.get("use_default_domain_ranges", True),
        )
    )
    if num_range_rule.is_enabled:
        checked_num_cols: list[str] = []
        bad_num_total = 0
        for col in [str(c) for c in df.columns]:
            dtype_hint = col_meta_map.get(col, {}).get("detected_dtype")
            spec = configured_ranges.get(col)
            rule_source = "configured_column_rule"
            if spec is None:
                if use_default_domain_ranges and col.lower() in DEFAULT_NUMERIC_DOMAIN_SPECS:
                    spec = dict(DEFAULT_NUMERIC_DOMAIN_SPECS[col.lower()])
                    rule_source = "default_domain_rule"
                elif dtype_hint == "Numeric":
                    # Type-only check on unconfigured numeric columns (no invented business bounds)
                    spec = {"type_only": True, "rationale": "Numeric column values must parse as numbers."}
                    rule_source = "numeric_type_check"
                else:
                    continue

            checked_num_cols.append(col)
            non_null = ~miss_masks[col]
            coerced = pd.to_numeric(df[col], errors="coerce")
            unparseable_num = non_null & coerced.isna()
            out_of_bounds = pd.Series(False, index=df.index)
            if not spec.get("type_only"):
                if "min" in spec:
                    out_of_bounds |= coerced.notna() & (
                        (coerced <= float(spec["min"])) if spec.get("exclusive_min") else (coerced < float(spec["min"]))
                    )
                if "max" in spec:
                    out_of_bounds |= coerced.notna() & (coerced > float(spec["max"]))

            bad_idx = [int(i) for i in df.index[unparseable_num | out_of_bounds].tolist()]
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_num_total += len(bad_idx)
                rationale = spec.get("rationale", "Configured numeric constraint.")
                add_issue(
                    num_range_rule,
                    col,
                    num_range_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' has {len(bad_idx)} numeric value(s) failing validation ({rationale})",
                    f"Validate and correct out-of-range values in '{col}' or adjust '{col}' bounds in VAL_NUM_RANGE config.",
                    {"spec": spec, "rule_source": rule_source, "invalid_count": len(bad_idx)},
                )
        add_rule_result(num_range_rule, checked_num_cols, "Failed" if bad_num_total else ("Passed" if checked_num_cols else "Skipped"), bad_num_total, {"checked_columns": checked_num_cols, "use_default_domain_ranges": use_default_domain_ranges})
    else:
        add_rule_result(num_range_rule, [], "Skipped", 0, {})

    # 5. Identifier format pattern (configured or inferred dominant prefix-digits pattern >= 80%)
    configured_id_patterns: dict[str, str] = dict(overrides.get("id_patterns", {}))
    if id_pat_rule.is_enabled:
        id_cols_checked: list[str] = []
        bad_id_total = 0
        for col in [str(c) for c in df.columns]:
            is_id = col_meta_map.get(col, {}).get("detected_dtype") == "ID" or col in configured_id_patterns
            if not is_id:
                continue
            non_null_vals = [str(df.at[i, col]).strip() for i in df.index[~miss_masks[col]].tolist()]
            if not non_null_vals:
                continue

            pattern_re: re.Pattern[str] | None = None
            pattern_desc = ""
            if col in configured_id_patterns:
                pattern_re = re.compile(configured_id_patterns[col])
                pattern_desc = configured_id_patterns[col]
            else:
                # Infer structural pattern only when >= 80% share an exact prefix-separator-digit length shape
                shapes: list[tuple[str, str, int]] = []
                for v in non_null_vals:
                    m = STRUCT_ID_RE.match(v)
                    if m:
                        shapes.append((m.group(1), m.group(2), len(m.group(3))))
                if len(shapes) / len(non_null_vals) >= 0.80 and shapes:
                    mode_shape = pd.Series(shapes).mode().iloc[0]
                    prefix, sep, dlen = mode_shape
                    if sum(1 for s in shapes if s == mode_shape) / len(non_null_vals) >= 0.80:
                        pattern_desc = f"^{re.escape(prefix)}{re.escape(sep)}\\d{{{dlen}}}$"
                        pattern_re = re.compile(pattern_desc)

            if pattern_re is None:
                continue
            id_cols_checked.append(col)
            bad_idx = [
                int(i) for i in df.index[~miss_masks[col]].tolist()
                if not pattern_re.match(str(df.at[i, col]).strip())
            ]
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_id_total += len(bad_idx)
                add_issue(
                    id_pat_rule,
                    col,
                    id_pat_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' contains {len(bad_idx)} identifier(s) breaking pattern '{pattern_desc}'.",
                    f"Remap non-standard IDs in '{col}' to conform to '{pattern_desc}'.",
                    {"pattern": pattern_desc, "invalid_count": len(bad_idx)},
                )
        add_rule_result(id_pat_rule, id_cols_checked, "Failed" if bad_id_total else ("Passed" if id_cols_checked else "Skipped"), bad_id_total, {"checked_columns": id_cols_checked})
    else:
        add_rule_result(id_pat_rule, [], "Skipped", 0, {})

    # 6. Configured Allowed Categorical Values (never invented without configuration)
    allowed_map: dict[str, list[str]] = dict(overrides.get("allowed_values", {}))
    if allowed_rule.is_enabled and allowed_map:
        checked_cat_cols: list[str] = []
        bad_cat_total = 0
        for col, allowed_vals in allowed_map.items():
            if col not in df.columns:
                continue
            checked_cat_cols.append(col)
            allowed_set = {str(v).strip() for v in allowed_vals}
            non_null = ~miss_masks[col]
            bad_mask = non_null & ~df[col].astype("string").str.strip().isin(allowed_set)
            bad_idx = [int(i) for i in df.index[bad_mask].tolist()]
            if bad_idx:
                val_failing_rows.update(bad_idx)
                bad_cat_total += len(bad_idx)
                add_issue(
                    allowed_rule,
                    col,
                    allowed_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' has {len(bad_idx)} value(s) outside configured allowed set {sorted(allowed_set)}.",
                    f"Map unexpected values in '{col}' to approved reference values.",
                    {"allowed_values": sorted(allowed_set), "invalid_count": len(bad_idx)},
                )
        add_rule_result(allowed_rule, checked_cat_cols, "Failed" if bad_cat_total else ("Passed" if checked_cat_cols else "Skipped"), bad_cat_total, {"configured_columns": checked_cat_cols})
    else:
        add_rule_result(allowed_rule, [], "Skipped", 0, {"reason": "No allowed-value rules configured."})

    val_failing = len(val_failing_rows)
    val_passing = n_rows - val_failing
    val_score = round((val_passing / n_rows) * 100.0, 2)

    # =========================================================================
    # D. CONSISTENCY (non-null cells only -> never double-counts Completeness)
    # =========================================================================
    cons_failing_rows: set[int] = set()
    country_rule = rules_map["CONS_COUNTRY_VARIANT"]
    unit_rule = rules_map["CONS_UNIT_VARIANT"]
    date_fmt_rule = rules_map["CONS_DATE_FORMAT"]
    case_ws_rule = rules_map["CONS_CASE_WHITESPACE"]
    cross_col_rule = rules_map["CONS_CROSS_COLUMN"]

    # 1. Country variants
    if country_rule.is_enabled:
        country_cols = [
            str(c) for c in df.columns
            if col_meta_map.get(str(c), {}).get("semantic_type") == "Geographic Country" or "country" in str(c).lower()
        ]
        bad_country_total = 0
        for col in country_cols:
            non_null = ~miss_masks[col]
            bad_mask = non_null & df[col].astype("string").str.strip().isin(COUNTRY_ALIASES.keys())
            bad_idx = [int(i) for i in df.index[bad_mask].tolist()]
            if bad_idx:
                cons_failing_rows.update(bad_idx)
                bad_country_total += len(bad_idx)
                add_issue(
                    country_rule,
                    col,
                    country_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' uses {len(bad_idx)} non-canonical country abbreviation(s)/variant(s).",
                    f"Standardize '{col}' abbreviations (e.g., USA/U.S.A. -> United States, UK -> United Kingdom, DE -> Germany).",
                    {"variant_count": len(bad_idx)},
                )
        add_rule_result(country_rule, country_cols, "Failed" if bad_country_total else ("Passed" if country_cols else "Skipped"), bad_country_total, {"checked_columns": country_cols})
    else:
        add_rule_result(country_rule, [], "Skipped", 0, {})

    # 2. Unit of measure variants
    if unit_rule.is_enabled:
        unit_cols = [
            str(c) for c in df.columns
            if col_meta_map.get(str(c), {}).get("semantic_type") == "Unit of Measure"
            or any(tok in str(c).lower() for tok in ("unit_of_measure", "uom"))
        ]
        bad_unit_total = 0
        for col in unit_cols:
            non_null = ~miss_masks[col]
            vals = df.loc[non_null, col].astype("string").str.strip()
            canonical_set = {UNIT_ALIASES.get(v, v) for v in vals.tolist()}
            # Flag variants when canonical form exists or mixed representation occurs
            bad_mask = non_null & df[col].astype("string").str.strip().isin(UNIT_ALIASES.keys())
            bad_idx = [int(i) for i in df.index[bad_mask].tolist()]
            if bad_idx and len(canonical_set) < vals.nunique():
                cons_failing_rows.update(bad_idx)
                bad_unit_total += len(bad_idx)
                add_issue(
                    unit_rule,
                    col,
                    unit_rule.default_severity,
                    bad_idx,
                    f"Column '{col}' contains {len(bad_idx)} inconsistent unit representation(s).",
                    f"Normalize '{col}' to canonical unit labels ({sorted(canonical_set)}).",
                    {"canonical_units": sorted(canonical_set), "variant_count": len(bad_idx)},
                )
        add_rule_result(unit_rule, unit_cols, "Failed" if bad_unit_total else ("Passed" if unit_cols else "Skipped"), bad_unit_total, {"checked_columns": unit_cols})
    else:
        add_rule_result(unit_rule, [], "Skipped", 0, {})

    # 3. Date format consistency (valid dates differing from dominant format)
    if date_fmt_rule.is_enabled and date_cols:
        bad_dfmt_total = 0
        for col in date_cols:
            valid_idx = sorted(parsed_dates_cache.get(col, {}).keys())
            if not valid_idx:
                continue
            formats: dict[int, str] = {}
            for idx in valid_idx:
                raw = str(df.at[idx, col]).strip()
                if ISO_DATE_RE.match(raw):
                    formats[idx] = "YYYY-MM-DD"
                elif SLASH_DATE_RE.match(raw):
                    formats[idx] = "DD/MM/YYYY"
                else:
                    formats[idx] = "OTHER"
            fmt_counts = pd.Series(list(formats.values())).value_counts()
            if len(fmt_counts) > 1:
                dominant_fmt = str(fmt_counts.index[0])
                bad_idx = [idx for idx, fmt in formats.items() if fmt != dominant_fmt]
                if bad_idx:
                    cons_failing_rows.update(bad_idx)
                    bad_dfmt_total += len(bad_idx)
                    add_issue(
                        date_fmt_rule,
                        col,
                        date_fmt_rule.default_severity,
                        bad_idx,
                        f"Column '{col}' mixes date formats ({len(bad_idx)} rows differ from dominant '{dominant_fmt}').",
                        f"Format all dates in '{col}' consistently as '{dominant_fmt}'.",
                        {"dominant_format": dominant_fmt, "variant_count": len(bad_idx)},
                    )
        add_rule_result(date_fmt_rule, date_cols, "Failed" if bad_dfmt_total else "Passed", bad_dfmt_total, {"checked_columns": date_cols})
    else:
        add_rule_result(date_fmt_rule, [], "Skipped", 0, {})

    # 4. Capitalization & extra-whitespace collisions on text/categorical columns
    if case_ws_rule.is_enabled:
        text_cols = [
            str(c) for c in df.columns
            if col_meta_map.get(str(c), {}).get("detected_dtype") == "Text"
            and str(c) not in (country_cols if country_rule.is_enabled else [])
            and str(c) not in (unit_cols if unit_rule.is_enabled else [])
        ]
        bad_case_total = 0
        for col in text_cols:
            clusters: dict[str, dict[str, list[int]]] = {}
            for idx in df.index[~miss_masks[col]].tolist():
                raw = str(df.at[idx, col])
                norm = re.sub(r"\s+", " ", raw.strip().lower())
                clusters.setdefault(norm, {}).setdefault(raw, []).append(int(idx))
            col_bad_idx: list[int] = []
            for raw_map in clusters.values():
                if len(raw_map) > 1:
                    counts = sorted(((len(idxs), raw) for raw, idxs in raw_map.items()), reverse=True)
                    if counts[0][0] > counts[1][0]:
                        maj = counts[0][1]
                        for raw, idxs in raw_map.items():
                            if raw != maj:
                                col_bad_idx.extend(idxs)
                    else:
                        for idxs in raw_map.values():
                            col_bad_idx.extend(idxs)
            if col_bad_idx:
                cons_failing_rows.update(col_bad_idx)
                bad_case_total += len(col_bad_idx)
                add_issue(
                    case_ws_rule,
                    col,
                    case_ws_rule.default_severity,
                    col_bad_idx,
                    f"Column '{col}' has {len(col_bad_idx)} value(s) with inconsistent capitalization or extra whitespace.",
                    f"Trim/collapse spaces and standardize casing in '{col}'.",
                    {"variant_count": len(col_bad_idx)},
                )
        add_rule_result(case_ws_rule, text_cols, "Failed" if bad_case_total else ("Passed" if text_cols else "Skipped"), bad_case_total, {"checked_columns": text_cols})
    else:
        add_rule_result(case_ws_rule, [], "Skipped", 0, {})

    # 5. Configured cross-column rules
    cross_rules_cfg: list[dict[str, Any]] = list(overrides.get("cross_column_rules", []))
    if cross_col_rule.is_enabled and cross_rules_cfg:
        bad_cross_total = 0
        cross_cols: list[str] = []
        for idx_r, rcfg in enumerate(cross_rules_cfg):
            bad_idx, msg = _eval_cross_column_rule(df, rcfg)
            target_col = rcfg.get("left") or rcfg.get("then_col")
            if target_col:
                cross_cols.append(str(target_col))
            if bad_idx:
                cons_failing_rows.update(bad_idx)
                bad_cross_total += len(bad_idx)
                add_issue(
                    cross_col_rule,
                    str(target_col) if target_col else None,
                    cross_col_rule.default_severity,
                    bad_idx,
                    f"Cross-column rule #{idx_r + 1} failed on {len(bad_idx)} row(s): {msg}",
                    f"Align related column values so rule holds: {msg}",
                    {"rule": rcfg, "affected_rows": len(bad_idx)},
                )
        add_rule_result(cross_col_rule, cross_cols, "Failed" if bad_cross_total else "Passed", bad_cross_total, {"rules_evaluated": len(cross_rules_cfg)})
    else:
        add_rule_result(cross_col_rule, [], "Skipped", 0, {"reason": "No cross-column rules configured."})

    cons_failing = len(cons_failing_rows)
    cons_passing = n_rows - cons_failing
    cons_score = round((cons_passing / n_rows) * 100.0, 2)

    # =========================================================================
    # E. REFERENTIAL INTEGRITY (confirmed active relationships ONLY)
    # =========================================================================
    ri_rule = rules_map["REF_ORPHAN_FK"]
    confirmed_rels = [
        r for r in inp.confirmed_relationships
        if (child_cols := [c.strip() for c in str(r.child_column).split(",") if c.strip()])
        and all(c in df.columns for c in child_cols)
    ]

    def _fmt_fk_cell(v: Any) -> str:
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return str(v).strip()

    ri_total_non_null = 0
    ri_orphan_rows_union: set[int] = set()
    ri_checked_cols: list[str] = []
    ri_total_refs_evaluated = 0
    ri_total_orphan_refs = 0

    if ri_rule.is_enabled and confirmed_rels:
        for rel in confirmed_rels:
            rel_child_cols = [c.strip() for c in str(rel.child_column).split(",") if c.strip()]
            col_label = rel.child_column
            ri_checked_cols.append(col_label)
            if len(rel_child_cols) == 1:
                col = rel_child_cols[0]
                non_null_idx = [int(i) for i in df.index[~miss_masks[col]].tolist()]
                ri_total_non_null += len(non_null_idx)
                if not non_null_idx:
                    continue
                ri_total_refs_evaluated += len(non_null_idx)
                orphan_idx = [
                    i for i in non_null_idx
                    if _fmt_fk_cell(df.at[i, col]) not in rel.parent_valid_keys
                ]
            else:
                comp_non_null_mask = ~miss_masks[rel_child_cols[0]]
                for c in rel_child_cols[1:]:
                    comp_non_null_mask = comp_non_null_mask & (~miss_masks[c])
                non_null_idx = [int(i) for i in df.index[comp_non_null_mask].tolist()]
                ri_total_non_null += len(non_null_idx)
                if not non_null_idx:
                    continue
                ri_total_refs_evaluated += len(non_null_idx)
                valid_comp_keys = rel.parent_valid_composite_keys
                orphan_idx = [
                    i for i in non_null_idx
                    if tuple(_fmt_fk_cell(df.at[i, c]) for c in rel_child_cols) not in valid_comp_keys
                ]
            if orphan_idx:
                ri_orphan_rows_union.update(orphan_idx)
                ri_total_orphan_refs += len(orphan_idx)
                add_issue(
                    ri_rule,
                    col_label,
                    ri_rule.default_severity,
                    orphan_idx,
                    (
                        f"Column(s) '{col_label}' contain {len(orphan_idx)} orphan foreign-key reference(s) "
                        f"not found in '{rel.parent_dataset_name}.{rel.parent_column}'."
                    ),
                    f"Load missing parent records in '{rel.parent_dataset_name}' or remediate orphan keys in '{col_label}'.",
                    {
                        "relationship_id": rel.relationship_id,
                        "parent_dataset": rel.parent_dataset_name,
                        "parent_column": rel.parent_column,
                        "orphan_count": len(orphan_idx),
                        "is_composite_key": len(rel_child_cols) > 1,
                    },
                )

    if not ri_rule.is_enabled:
        ri_score: float | None = None
        ri_status = "Not Assessed"
        ri_passing = 0
        ri_failing = 0
        add_rule_result(ri_rule, [], "Skipped", 0, {"reason": "Rule disabled."})
    elif not confirmed_rels:
        ri_score = None
        ri_status = "Not Assessed"
        ri_passing = 0
        ri_failing = 0
        add_rule_result(ri_rule, [], "Not Assessed", 0, {"reason": "No active confirmed relationships for this dataset."})
    elif ri_total_non_null == 0:
        ri_score = None
        ri_status = "Not Assessed"
        ri_passing = 0
        ri_failing = 0
        add_rule_result(ri_rule, ri_checked_cols, "Not Assessed", 0, {"reason": "Confirmed relationships exist, but all foreign-key cells are NULL."})
    else:
        ri_passing = ri_total_refs_evaluated - ri_total_orphan_refs
        ri_failing = ri_total_orphan_refs
        ri_score = round((ri_passing / ri_total_refs_evaluated) * 100.0, 2)
        ri_status = "Assessed"
        add_rule_result(
            ri_rule,
            ri_checked_cols,
            "Failed" if ri_total_orphan_refs > 0 else "Passed",
            len(ri_orphan_rows_union),
            {"relationships_checked": len(confirmed_rels), "non_null_references": ri_total_refs_evaluated, "orphan_references": ri_total_orphan_refs},
        )

    # =========================================================================
    # OVERALL SCORE & DYNAMIC WEIGHT RENORMALIZATION
    # =========================================================================
    raw_dim_scores: dict[str, tuple[float | None, str, int, int, int, dict[str, Any]]] = {
        "Completeness": (comp_score, "Assessed", req_total_cells, comp_passing, req_missing_cells, {"required_columns": required_cols}),
        "Uniqueness": (uniq_score, uniq_status, uniq_total_evaluated, uniq_passing, uniq_failing, {"business_keys": bkeys}),
        "Validity": (val_score, "Assessed", n_rows, val_passing, val_failing, {"distinct_failing_rows": val_failing}),
        "Consistency": (cons_score, "Assessed", n_rows, cons_passing, cons_failing, {"distinct_failing_rows": cons_failing}),
        "Referential Integrity": (ri_score, ri_status, ri_total_refs_evaluated, ri_passing, ri_failing, {"confirmed_relationships": len(confirmed_rels)}),
    }

    active_weight_sum = sum(
        float(weights_cfg.get(_norm_weight_key(dim), 0.0))
        for dim, (sc, *_rest) in raw_dim_scores.items()
        if sc is not None
    )

    dim_results: dict[str, DimensionEvaluationResult] = {}
    overall_score = 0.0
    for dim in QUALITY_DIMENSIONS:
        sc, status, tot_ev, pass_c, fail_c, ev = raw_dim_scores[dim]
        conf_w = float(weights_cfg.get(_norm_weight_key(dim), 0.0))
        eff_w = round(conf_w / active_weight_sum, 4) if (sc is not None and active_weight_sum > 0) else None
        if sc is not None and eff_w is not None:
            overall_score += (conf_w / active_weight_sum) * sc
        dim_issue_cnt = sum(1 for i in issues if i.dimension == dim)
        dim_results[dim] = DimensionEvaluationResult(
            dimension=dim,
            score=sc,
            assessment_status=status,
            total_evaluated=tot_ev,
            passing_count=pass_c,
            failing_count=fail_c,
            issue_count=dim_issue_cnt,
            configured_weight=conf_w,
            effective_weight=eff_w,
            evidence=ev,
        )

    overall_rounded = round(overall_score, 2) if active_weight_sum > 0 else None
    critical_cnt = sum(1 for i in issues if i.severity == "Critical")
    high_cnt = sum(1 for i in issues if i.severity == "High")
    medium_cnt = sum(1 for i in issues if i.severity == "Medium")
    low_cnt = sum(1 for i in issues if i.severity == "Low")
    info_cnt = sum(1 for i in issues if i.severity == "Informational")

    ready_min = float(thresholds.get("ready_min_score", 85.0))
    remed_min = float(thresholds.get("remediation_min_score", 60.0))
    critical_not_ready = int(thresholds.get("critical_not_ready_count", 3))
    gate_reasons: list[str] = []

    if overall_rounded is None:
        tier = "Cannot Assess - No Records"
        gate_reasons.append("Dataset contains 0 records.")
    elif overall_rounded < remed_min or critical_cnt >= critical_not_ready:
        tier = "Not Ready"
        if overall_rounded >= remed_min and critical_cnt >= critical_not_ready:
            gate_reasons.append(
                f"Overall score {overall_rounded:.2f}% meets >= {remed_min:.1f}%, but escalated to 'Not Ready' "
                f"due to {critical_cnt} Critical blocker(s) (>= {critical_not_ready} blocker threshold)."
            )
        else:
            gate_reasons.append(
                f"Overall score {overall_rounded:.2f}% is below remediation threshold ({remed_min:.1f}%)."
            )
    elif overall_rounded < ready_min or critical_cnt > 0 or high_cnt > 0:
        tier = "Needs Remediation"
        if overall_rounded >= ready_min:
            gate_reasons.append(
                f"Overall score {overall_rounded:.2f}% meets >= {ready_min:.1f}%, but gated to 'Needs Remediation' "
                f"due to {critical_cnt} Critical and {high_cnt} High severity issue(s)."
            )
        else:
            gate_reasons.append(
                f"Overall score {overall_rounded:.2f}% is below 'Ready' threshold ({ready_min:.1f}%) "
                f"(Critical={critical_cnt}, High={high_cnt})."
            )
    else:
        tier = "Ready"
        gate_reasons.append(
            f"Overall score {overall_rounded:.2f}% >= {ready_min:.1f}% with 0 Critical and 0 High severity issues."
        )

    return QualityAssessmentResult(
        dataset_id=inp.dataset_id,
        total_rows=n_rows,
        completeness_score=comp_score,
        uniqueness_score=uniq_score,
        validity_score=val_score,
        consistency_score=cons_score,
        referential_score=ri_score,
        overall_quality_score=overall_rounded,
        readiness_tier=tier,
        total_issues_count=len(issues),
        critical_issues_count=critical_cnt,
        weights_snapshot=weights_cfg,
        dimensions=dim_results,
        rule_results=rule_results,
        issues=issues,
        evidence={
            "active_dimensions": [d for d, dr in dim_results.items() if dr.score is not None],
            "excluded_dimensions": [d for d, dr in dim_results.items() if dr.score is None],
            "active_weight_sum_before_normalization": round(active_weight_sum, 4),
            "high_issues_count": high_cnt,
            "medium_issues_count": medium_cnt,
            "low_issues_count": low_cnt,
            "info_issues_count": info_cnt,
            "critical_gate_applied": bool(overall_rounded is not None and overall_rounded >= ready_min and critical_cnt > 0),
            "high_gate_applied": bool(overall_rounded is not None and overall_rounded >= ready_min and critical_cnt == 0 and high_cnt > 0),
            "gate_reasons": gate_reasons,
            "tier_rationale": gate_reasons[0],
        },
    )
