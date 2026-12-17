"""Database-independent Stage 7 Advanced Analytics & Intelligent Insights Engine.

All analytical computations operate strictly read-only over DataFrames and persisted
Stage 2-5 governance outputs. No source records are modified, merged, or deleted,
and no historical scores are ever fabricated.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from engines.quality import (
    QUALITY_DIMENSIONS,
    _is_plausible_entity_duplicate,
    _missing_mask,
    _numeric_tokens,
)

RISK_FORMULA_DOC = (
    "Risk Score (0-100) = Quality Deficit (0-35) + Critical Issues & Migration Blockers (0-25) "
    "+ Active Broken Confirmed Relationships (0-15) + Metadata & Ownership Gap (0-15) "
    "+ Pending Governance Decisions (0-10). Unassessed quality receives 17.5 pts uncertainty "
    "(never treated as 0% quality or zero risk). Pending/Rejected relationships never add RI risk."
)


def _norm_score_col(dim: str) -> str:
    return "referential_score" if dim == "Referential Integrity" else f"{dim.lower()}_score"


# =============================================================================
# 1. DATA QUALITY TREND ANALYTICS
# =============================================================================


def compute_quality_trends(assessments: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare persisted quality assessments across versions and runs per logical dataset."""
    if not assessments:
        return {
            "has_history": False,
            "datasets_tracked": 0,
            "datasets_with_history": 0,
            "improved_transitions": 0,
            "regressed_transitions": 0,
            "unchanged_transitions": 0,
            "timelines": {},
            "comparisons": [],
        }

    by_logical: dict[int, list[dict[str, Any]]] = {}
    for row in assessments:
        lid = int(row["logical_dataset_id"])
        by_logical.setdefault(lid, []).append(row)

    timelines: dict[int, dict[str, Any]] = {}
    comparisons: list[dict[str, Any]] = []
    improved = 0
    regressed = 0
    unchanged = 0
    datasets_with_hist = 0

    for lid, items in by_logical.items():
        items_sorted = sorted(items, key=lambda r: (int(r["version_number"]), int(r["assessment_id"])))
        ds_code = str(items_sorted[0]["dataset_code"])
        logical_name = str(items_sorted[0]["logical_name"])
        points: list[dict[str, Any]] = []
        for idx, it in enumerate(items_sorted):
            ver = int(it["version_number"])
            run_label = f"v{ver} (#{it['assessment_id']})"
            if sum(1 for x in items_sorted if int(x["version_number"]) == ver) == 1:
                run_label = f"v{ver}"
            points.append(
                {
                    "assessment_id": int(it["assessment_id"]),
                    "dataset_id": int(it["dataset_id"]),
                    "version_number": ver,
                    "label": run_label,
                    "assessed_at": str(it["assessed_at"]),
                    "row_count": int(it.get("row_count") or 0),
                    "overall_quality_score": it.get("overall_quality_score"),
                    "completeness_score": it.get("completeness_score"),
                    "uniqueness_score": it.get("uniqueness_score"),
                    "validity_score": it.get("validity_score"),
                    "consistency_score": it.get("consistency_score"),
                    "referential_score": it.get("referential_score"),
                    "readiness_tier": str(it["readiness_tier"]),
                    "total_issues_count": int(it.get("total_issues_count") or 0),
                    "critical_issues_count": int(it.get("critical_issues_count") or 0),
                }
            )
        timelines[lid] = {
            "logical_dataset_id": lid,
            "dataset_code": ds_code,
            "logical_name": logical_name,
            "points": points,
        }

        if len(items_sorted) < 2:
            continue
        datasets_with_hist += 1

        for prev, curr in zip(items_sorted[:-1], items_sorted[1:]):
            p_sc = prev.get("overall_quality_score")
            c_sc = curr.get("overall_quality_score")
            overall_delta = (
                round(float(c_sc) - float(p_sc), 2)
                if (p_sc is not None and c_sc is not None)
                else None
            )
            if overall_delta is None:
                direction = "Not Comparable"
            elif overall_delta >= 0.05:
                direction = "Improved"
                improved += 1
            elif overall_delta <= -0.05:
                direction = "Regressed"
                regressed += 1
            else:
                direction = "Unchanged"
                unchanged += 1

            dim_deltas: dict[str, dict[str, Any]] = {}
            for dim in QUALITY_DIMENSIONS:
                col = _norm_score_col(dim)
                dv_p = prev.get(col)
                dv_c = curr.get(col)
                delta = (
                    round(float(dv_c) - float(dv_p), 2)
                    if (dv_p is not None and dv_c is not None)
                    else None
                )
                dim_deltas[dim] = {
                    "previous": float(dv_p) if dv_p is not None else None,
                    "current": float(dv_c) if dv_c is not None else None,
                    "delta": delta,
                }

            # Identify rules whose status or affected row counts shifted between runs
            prev_rules = {r["rule_id"]: r for r in prev.get("rule_results", [])}
            curr_rules = {r["rule_id"]: r for r in curr.get("rule_results", [])}
            contributing: list[dict[str, Any]] = []
            for rule_id in sorted(set(prev_rules) | set(curr_rules)):
                pr = prev_rules.get(rule_id)
                cr = curr_rules.get(rule_id)
                p_st = pr["evaluation_status"] if pr else "Absent"
                c_st = cr["evaluation_status"] if cr else "Absent"
                p_rows = int(pr["affected_rows"]) if pr else 0
                c_rows = int(cr["affected_rows"]) if cr else 0
                rows_delta = c_rows - p_rows
                if p_st != c_st or rows_delta != 0:
                    ev_curr = json.loads(cr.get("evidence_json") or "{}") if cr else {}
                    ev_prev = json.loads(pr.get("evidence_json") or "{}") if pr else {}
                    contributing.append(
                        {
                            "rule_id": rule_id,
                            "rule_name": (cr or pr or {}).get("rule_name", rule_id),
                            "dimension": (cr or pr or {}).get("dimension", ""),
                            "previous_status": p_st,
                            "current_status": c_st,
                            "previous_affected_rows": p_rows,
                            "current_affected_rows": c_rows,
                            "rows_delta": rows_delta,
                            "impact": "Improved" if rows_delta < 0 or (p_st == "Failed" and c_st == "Passed") else (
                                "Regressed" if rows_delta > 0 or (p_st == "Passed" and c_st == "Failed") else "Changed"
                            ),
                            "evidence": {"previous": ev_prev, "current": ev_curr},
                        }
                    )

            comparisons.append(
                {
                    "logical_dataset_id": lid,
                    "dataset_code": ds_code,
                    "logical_name": logical_name,
                    "previous_version": int(prev["version_number"]),
                    "current_version": int(curr["version_number"]),
                    "previous_assessment_id": int(prev["assessment_id"]),
                    "current_assessment_id": int(curr["assessment_id"]),
                    "previous_score": float(p_sc) if p_sc is not None else None,
                    "current_score": float(c_sc) if c_sc is not None else None,
                    "overall_delta": overall_delta,
                    "direction": direction,
                    "issues_delta": int(curr.get("total_issues_count") or 0) - int(prev.get("total_issues_count") or 0),
                    "critical_delta": int(curr.get("critical_issues_count") or 0) - int(prev.get("critical_issues_count") or 0),
                    "dimension_deltas": dim_deltas,
                    "contributing_rules": contributing,
                }
            )

    return {
        "has_history": len(comparisons) > 0,
        "datasets_tracked": len(by_logical),
        "datasets_with_history": datasets_with_hist,
        "improved_transitions": improved,
        "regressed_transitions": regressed,
        "unchanged_transitions": unchanged,
        "timelines": timelines,
        "comparisons": comparisons,
    }


# =============================================================================
# 2. MIGRATION ANALYTICS
# =============================================================================


def compute_migration_analytics(
    *,
    explorer_rows: list[dict[str, Any]],
    latest_readiness_by_ds: dict[int, dict[str, Any]],
    recommendations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate readiness bottlenecks, blockers/warnings, and recommendation backlogs."""
    outcome_counts: dict[str, int] = {
        "Ready for Migration": 0,
        "Ready with Conditions": 0,
        "Needs Remediation": 0,
        "Not Ready": 0,
        "Cannot Assess": 0,
        "Not Assessed": 0,
    }
    blocker_freq: dict[str, int] = {}
    warning_freq: dict[str, int] = {}
    dataset_explanations: list[dict[str, Any]] = []

    def _normalize_bottleneck_label(msg: str) -> str:
        low = msg.lower()
        if "business owner" in low:
            return "Missing Business Owner"
        if "mandatory metadata" in low:
            return "Missing Mandatory Metadata"
        if "metadata governance status" in low:
            return "Metadata Not Approved"
        if "critical data quality" in low:
            return "Critical Data Quality Issues"
        if "high-severity" in low:
            return "High-Severity Quality Issues"
        if "confirmed relationship" in low or "orphan" in low:
            return "Broken Confirmed Relationships"
        if "target migration system" in low or "business key" in low:
            return "Target Compatibility / Missing Business Key"
        if "lifecycle" in low or "deprecated" in low or "archived" in low:
            return "Lifecycle Ineligible (Deprecated/Archived)"
        if "pending confirmation" in low:
            return "Pending Relationship Confirmations"
        if "classification status" in low:
            return "Unconfirmed Dataset Classification"
        if "not assessed" in low and "referential integrity" in low:
            return "Referential Integrity Not Assessed"
        if "medium-severity" in low:
            return "Medium-Severity Quality Advisories"
        if "below 60.0%" in low:
            return "Quality Score Below 60% Threshold"
        if "required-field completeness" in low:
            return "Required Completeness Below 95%"
        if "zero records" in low or "no stage 4 quality assessment" in low:
            return "Missing Quality Assessment / Empty Dataset"
        return msg[:60]

    for ds in explorer_rows:
        did = int(ds["dataset_id"])
        mr = latest_readiness_by_ds.get(did)
        if mr is None:
            outcome_counts["Not Assessed"] += 1
            dataset_explanations.append(
                {
                    "dataset_id": did,
                    "dataset_code": ds["dataset_code"],
                    "logical_name": ds["logical_name"],
                    "version_number": int(ds["version_number"]),
                    "readiness_outcome": "Not Assessed",
                    "readiness_score": None,
                    "blocker_count": 0,
                    "warning_count": 0,
                    "why_not_ready": "No Migration Readiness assessment has been executed for this version.",
                    "evidence": {},
                }
            )
            continue

        outcome = str(mr["readiness_outcome"])
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
        blockers = list(mr.get("blocking_issues") or [])
        warnings = list(mr.get("warnings") or [])
        for b in blockers:
            lbl = _normalize_bottleneck_label(b)
            blocker_freq[lbl] = blocker_freq.get(lbl, 0) + 1
        for w in warnings:
            lbl = _normalize_bottleneck_label(w)
            warning_freq[lbl] = warning_freq.get(lbl, 0) + 1

        if blockers:
            why_text = "; ".join(blockers)
        elif warnings:
            why_text = "Conditional only: " + "; ".join(warnings)
        else:
            why_text = "All readiness, metadata, quality, and relationship gates satisfied."

        dataset_explanations.append(
            {
                "dataset_id": did,
                "dataset_code": ds["dataset_code"],
                "logical_name": ds["logical_name"],
                "version_number": int(ds["version_number"]),
                "readiness_outcome": outcome,
                "readiness_score": mr.get("overall_readiness_score"),
                "blocker_count": len(blockers),
                "warning_count": len(warnings),
                "why_not_ready": why_text,
                "evidence": mr.get("evidence", {}),
            }
        )

    rec_by_status = {"Open": 0, "In Progress": 0, "Completed": 0, "Accepted Risk": 0}
    rec_by_priority = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    rec_by_category: dict[str, int] = {}
    for r in recommendations:
        st_name = str(r.get("status", "Open"))
        pr_name = str(r.get("priority", "Medium"))
        cat_name = str(r.get("category", "General"))
        rec_by_status[st_name] = rec_by_status.get(st_name, 0) + 1
        if st_name in ("Open", "In Progress"):
            rec_by_priority[pr_name] = rec_by_priority.get(pr_name, 0) + 1
            rec_by_category[cat_name] = rec_by_category.get(cat_name, 0) + 1

    bottlenecks = [
        {"bottleneck": k, "dataset_count": v}
        for k, v in sorted(blocker_freq.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    warning_summary = [
        {"warning_theme": k, "dataset_count": v}
        for k, v in sorted(warning_freq.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "total_datasets": len(explorer_rows),
        "outcome_counts": outcome_counts,
        "bottlenecks": bottlenecks,
        "warning_summary": warning_summary,
        "dataset_explanations": dataset_explanations,
        "recommendations_summary": {
            "total": len(recommendations),
            "by_status": rec_by_status,
            "open_by_priority": rec_by_priority,
            "open_by_category": dict(sorted(rec_by_category.items(), key=lambda kv: (-kv[1], kv[0]))),
        },
    }


# =============================================================================
# 3. DATA ANOMALY INSIGHTS
# =============================================================================


def detect_data_anomalies(
    *,
    dataset_id: int,
    dataset_name: str,
    version_number: int,
    df: pd.DataFrame,
    columns_meta: list[dict[str, Any]],
    persisted_issues: list[dict[str, Any]],
    prev_version_number: int | None = None,
    prev_df: pd.DataFrame | None = None,
    prev_columns_meta: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect statistical anomalies, cross-version drift, and separate confirmed rule violations."""
    insights: list[dict[str, Any]] = []
    n_rows = int(len(df))
    col_meta_map = {str(c["column_name"]): c for c in columns_meta}

    # 1. Confirmed Rule Violations (Strictly sourced from Stage 4 engine findings)
    for iss in persisted_issues:
        insights.append(
            {
                "dataset_id": dataset_id,
                "dataset_name": dataset_name,
                "version_number": version_number,
                "column_name": iss.get("column_name") or "Dataset-wide",
                "anomaly_type": f"Rule Violation: {iss.get('rule_code') or iss.get('rule_id') or 'QUALITY_RULE'}",
                "insight_category": "Confirmed Rule Violation",
                "severity": str(iss.get("severity", "Medium")),
                "evidence": {
                    "issue_id": iss["issue_id"],
                    "dimension": iss["dimension"],
                    "affected_count": int(iss.get("affected_count") or 0),
                    "review_status": iss.get("review_status", "Open"),
                },
                "explanation": str(iss.get("explanation", "")),
            }
        )

    if n_rows == 0:
        insights.append(
            {
                "dataset_id": dataset_id,
                "dataset_name": dataset_name,
                "version_number": version_number,
                "column_name": "Dataset-wide",
                "anomaly_type": "Empty Dataset",
                "insight_category": "Informational Observation",
                "severity": "Informational",
                "evidence": {"row_count": 0},
                "explanation": "Dataset contains 0 rows; statistical distribution checks skipped safely.",
            }
        )
        return _summarize_anomaly_insights(dataset_id, dataset_name, version_number, insights)

    current_year = datetime.now(timezone.utc).year

    # 2. Statistical Anomaly Checks (IQR / MAD numeric outliers, rare categories, unusual date spans)
    for col_name in [str(c) for c in df.columns]:
        cm = col_meta_map.get(col_name, {})
        det_dtype = str(cm.get("detected_dtype", "Text"))
        sem_type = str(cm.get("semantic_type", "General Text"))
        miss_mask = _missing_mask(df[col_name])
        non_null_series = df.loc[~miss_mask, col_name]
        nn_count = int(len(non_null_series))
        if nn_count == 0:
            continue

        # A. Numeric distribution outlier check (exclude IDs and keys)
        if det_dtype == "Numeric" and not bool(cm.get("is_potential_id")) and not bool(cm.get("is_business_key")) and nn_count >= 8:
            nums = pd.to_numeric(non_null_series, errors="coerce").dropna()
            if len(nums) >= 8:
                q1 = float(nums.quantile(0.25))
                med = float(nums.median())
                q3 = float(nums.quantile(0.75))
                iqr = q3 - q1
                mad = float(np.median(np.abs(nums.to_numpy(dtype=float) - med)))
                outliers = pd.Series([], dtype=float)
                method = ""
                if mad > 0:
                    robust_z = 0.6745 * np.abs(nums.to_numpy(dtype=float) - med) / mad
                    mask = robust_z > 3.5
                    outliers = nums[mask]
                    method = "Modified Z-Score (|z| > 3.5)"
                elif iqr > 0:
                    low_b = q1 - 3.0 * iqr
                    high_b = q3 + 3.0 * iqr
                    outliers = nums[(nums < low_b) | (nums > high_b)]
                    method = "Extreme IQR (3.0x)"

                if len(outliers) > 0:
                    insights.append(
                        {
                            "dataset_id": dataset_id,
                            "dataset_name": dataset_name,
                            "version_number": version_number,
                            "column_name": col_name,
                            "anomaly_type": "Unusual Numeric Distribution",
                            "insight_category": "Statistical Anomaly",
                            "severity": "Medium",
                            "evidence": {
                                "method": method,
                                "median": round(med, 4),
                                "q1": round(q1, 4),
                                "q3": round(q3, 4),
                                "mad": round(mad, 4),
                                "outlier_count": int(len(outliers)),
                                "sample_outliers": [round(float(v), 4) for v in outliers.head(5).tolist()],
                            },
                            "explanation": (
                                f"Column '{col_name}' has {len(outliers)} statistical outlier(s) via {method} "
                                f"around median {med:.2f} (requires domain review; not automatically flagged as invalid)."
                            ),
                        }
                    )

        # B. Unexpected rare categorical values (strictly heuristic informational/anomaly alert)
        if (
            det_dtype in ("Text", "Categorical")
            and sem_type not in ("Business Identifier", "Entity Name", "Email Address", "Free Text")
            and not bool(cm.get("is_business_key"))
            and nn_count >= 25
        ):
            vals = non_null_series.astype("string").str.strip()
            vc = vals.value_counts()
            n_uniq = int(len(vc))
            if 2 <= n_uniq <= 15:
                top_share = float(vc.head(max(1, n_uniq - 1)).sum() / nn_count)
                rare = vc[(vc / nn_count) < 0.05]
                rare_exact = rare[rare <= 2]
                if not rare_exact.empty and top_share >= 0.85:
                    insights.append(
                        {
                            "dataset_id": dataset_id,
                            "dataset_name": dataset_name,
                            "version_number": version_number,
                            "column_name": col_name,
                            "anomaly_type": "Unexpected Rare Category Value",
                            "insight_category": "Statistical Anomaly",
                            "severity": "Low",
                            "evidence": {
                                "distinct_categories": n_uniq,
                                "rare_values": {str(k): int(v) for k, v in rare_exact.head(5).items()},
                                "dominant_share_pct": round(top_share * 100.0, 2),
                            },
                            "explanation": (
                                f"Column '{col_name}' contains rare category value(s) (<5.0% frequency) "
                                f"while remaining categories cover {top_share * 100:.1f}% of rows."
                            ),
                        }
                    )

        # C. Unusual date spans (e.g., far-future dates or pre-1980 legacy dates)
        if det_dtype == "Date" and nn_count >= 5:
            parsed = pd.to_datetime(non_null_series.astype("string").str.strip(), errors="coerce", format="mixed").dropna()
            if len(parsed) >= 5:
                min_yr = int(parsed.dt.year.min())
                max_yr = int(parsed.dt.year.max())
                far_future = parsed[parsed.dt.year > (current_year + 2)]
                ancient = parsed[parsed.dt.year < 1980]
                if len(far_future) > 0 or len(ancient) > 0:
                    insights.append(
                        {
                            "dataset_id": dataset_id,
                            "dataset_name": dataset_name,
                            "version_number": version_number,
                            "column_name": col_name,
                            "anomaly_type": "Unusual Date Distribution",
                            "insight_category": "Statistical Anomaly",
                            "severity": "Medium",
                            "evidence": {
                                "min_year": min_yr,
                                "max_year": max_yr,
                                "far_future_count": int(len(far_future)),
                                "pre_1980_count": int(len(ancient)),
                            },
                            "explanation": (
                                f"Date column '{col_name}' spans {min_yr}-{max_yr} with "
                                f"{len(far_future)} far-future and {len(ancient)} pre-1980 record(s)."
                            ),
                        }
                    )

    # 3. Cross-Version Drift & Structural Observations (never fabricated when no prior version exists)
    if prev_columns_meta is not None and prev_version_number is not None:
        prev_map = {str(c["column_name"]): c for c in prev_columns_meta}
        for col_name, cm in col_meta_map.items():
            pm = prev_map.get(col_name)
            if pm is None:
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": col_name,
                        "anomaly_type": "Schema Evolution (Added Column)",
                        "insight_category": "Informational Observation",
                        "severity": "Informational",
                        "evidence": {"previous_version": prev_version_number, "current_version": version_number},
                        "explanation": f"Column '{col_name}' was introduced in v{version_number} (absent in v{prev_version_number}).",
                    }
                )
                continue

            if str(pm.get("detected_dtype")) != str(cm.get("detected_dtype")):
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": col_name,
                        "anomaly_type": "Column Data Type Shift Across Versions",
                        "insight_category": "Informational Observation",
                        "severity": "Medium",
                        "evidence": {
                            "previous_dtype": pm.get("detected_dtype"),
                            "current_dtype": cm.get("detected_dtype"),
                            "previous_version": prev_version_number,
                            "current_version": version_number,
                        },
                        "explanation": (
                            f"Column '{col_name}' changed detected type from '{pm.get('detected_dtype')}' in "
                            f"v{prev_version_number} to '{cm.get('detected_dtype')}' in v{version_number}."
                        ),
                    }
                )

            miss_delta = round(float(cm.get("missing_pct") or 0.0) - float(pm.get("missing_pct") or 0.0), 2)
            if miss_delta >= 5.0:
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": col_name,
                        "anomaly_type": "Unexpected Missing-Value Increase",
                        "insight_category": "Statistical Anomaly",
                        "severity": "High" if miss_delta >= 15.0 else "Medium",
                        "evidence": {
                            "previous_missing_pct": float(pm.get("missing_pct") or 0.0),
                            "current_missing_pct": float(cm.get("missing_pct") or 0.0),
                            "delta_pct_points": miss_delta,
                        },
                        "explanation": (
                            f"Missing percentage in '{col_name}' surged by +{miss_delta:.2f} pp "
                            f"(from {pm.get('missing_pct')}% in v{prev_version_number} to {cm.get('missing_pct')}% in v{version_number})."
                        ),
                    }
                )

            p_uniq = int(pm.get("unique_count") or 0)
            c_uniq = int(cm.get("unique_count") or 0)
            if p_uniq >= 5 and abs(c_uniq - p_uniq) / p_uniq >= 0.30:
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": col_name,
                        "anomaly_type": "Sudden Unique-Value Count Shift",
                        "insight_category": "Informational Observation",
                        "severity": "Low",
                        "evidence": {
                            "previous_unique_count": p_uniq,
                            "current_unique_count": c_uniq,
                            "relative_change_pct": round(((c_uniq - p_uniq) / p_uniq) * 100.0, 2),
                        },
                        "explanation": (
                            f"Unique value count in '{col_name}' shifted from {p_uniq} (v{prev_version_number}) "
                            f"to {c_uniq} (v{version_number})."
                        ),
                    }
                )

            p_dup = int(pm.get("duplicate_freq") or 0)
            c_dup = int(cm.get("duplicate_freq") or 0)
            if (c_dup - p_dup) >= 5 and not bool(cm.get("is_business_key")) and str(cm.get("semantic_type")) == "Business Identifier":
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": col_name,
                        "anomaly_type": "Unexpected Duplicate Increase",
                        "insight_category": "Statistical Anomaly",
                        "severity": "Medium",
                        "evidence": {"previous_duplicate_freq": p_dup, "current_duplicate_freq": c_dup, "delta": c_dup - p_dup},
                        "explanation": (
                            f"Duplicate frequency in identifier '{col_name}' increased from {p_dup} to {c_dup}."
                        ),
                    }
                )

        for dropped_col in sorted(set(prev_map) - set(col_meta_map)):
            insights.append(
                {
                    "dataset_id": dataset_id,
                    "dataset_name": dataset_name,
                    "version_number": version_number,
                    "column_name": dropped_col,
                    "anomaly_type": "Schema Evolution (Removed Column)",
                    "insight_category": "Informational Observation",
                    "severity": "Medium",
                    "evidence": {"previous_version": prev_version_number, "current_version": version_number},
                    "explanation": f"Column '{dropped_col}' existed in v{prev_version_number} but is absent in v{version_number}.",
                }
            )

        if prev_df is not None and len(prev_df) > 0 and n_rows > 0:
            p_exact_dups = int(prev_df.duplicated(keep=False).sum())
            c_exact_dups = int(df.duplicated(keep=False).sum())
            p_dup_rate = (p_exact_dups / len(prev_df)) * 100.0
            c_dup_rate = (c_exact_dups / n_rows) * 100.0
            if c_dup_rate - p_dup_rate >= 5.0:
                insights.append(
                    {
                        "dataset_id": dataset_id,
                        "dataset_name": dataset_name,
                        "version_number": version_number,
                        "column_name": "Dataset-wide",
                        "anomaly_type": "Exact Row Duplicate Surge",
                        "insight_category": "Statistical Anomaly",
                        "severity": "High",
                        "evidence": {
                            "previous_duplicate_rate_pct": round(p_dup_rate, 2),
                            "current_duplicate_rate_pct": round(c_dup_rate, 2),
                        },
                        "explanation": (
                            f"Exact duplicate row rate jumped from {p_dup_rate:.1f}% (v{prev_version_number}) "
                            f"to {c_dup_rate:.1f}% (v{version_number})."
                        ),
                    }
                )

    return _summarize_anomaly_insights(dataset_id, dataset_name, version_number, insights)


def _summarize_anomaly_insights(
    dataset_id: int,
    dataset_name: str,
    version_number: int,
    insights: list[dict[str, Any]],
) -> dict[str, Any]:
    counts = {
        "Confirmed Rule Violation": 0,
        "Statistical Anomaly": 0,
        "Informational Observation": 0,
    }
    for ins in insights:
        cat = ins["insight_category"]
        counts[cat] = counts.get(cat, 0) + 1
    return {
        "dataset_id": dataset_id,
        "dataset_name": dataset_name,
        "version_number": version_number,
        "total_insights": len(insights),
        "category_counts": counts,
        "insights": insights,
    }


# =============================================================================
# 4. ADVANCED DUPLICATE ANALYSIS
# =============================================================================


def analyze_duplicates(
    *,
    dataset_id: int,
    dataset_name: str,
    version_number: int,
    df: pd.DataFrame,
    columns_meta: list[dict[str, Any]],
    business_key_columns: list[str],
    similarity_cutoff: float = 0.85,
) -> dict[str, Any]:
    """Perform read-only exact, business/composite-key, and fuzzy candidate group duplicate analysis."""
    df_reset = df.reset_index(drop=True)
    n_rows = int(len(df_reset))
    bkeys = [k for k in business_key_columns if k in df_reset.columns]
    col_meta_map = {str(c["column_name"]): c for c in columns_meta}

    if n_rows == 0:
        return {
            "dataset_id": dataset_id,
            "dataset_name": dataset_name,
            "version_number": version_number,
            "row_count": 0,
            "similarity_cutoff": similarity_cutoff,
            "business_key_columns": bkeys,
            "exact_duplicate_groups": [],
            "key_duplicate_groups": [],
            "fuzzy_candidate_groups": [],
            "summary": {"exact_groups": 0, "key_groups": 0, "fuzzy_groups": 0, "fuzzy_pairs": 0},
        }

    # 1. Exact Full-Row Duplicate Groups
    exact_groups: list[dict[str, Any]] = []
    exact_mask = df_reset.duplicated(keep=False)
    if exact_mask.any():
        dup_sub = df_reset[exact_mask].copy()
        dup_sub["_row_num"] = dup_sub.index + 1
        key_cols = [str(c) for c in df_reset.columns]
        # Serialize values safely for grouping despite NaNs
        sig_series = dup_sub[key_cols].fillna("__NULL__").astype("string").agg(" | ".join, axis=1)
        dup_sub["_sig"] = sig_series
        for idx_g, (_, grp) in enumerate(dup_sub.groupby("_sig", sort=False), start=1):
            row_nums = [int(r) for r in grp["_row_num"].tolist()]
            sample = {k: (None if pd.isna(v) else v) for k, v in grp.iloc[0][key_cols].to_dict().items()}
            exact_groups.append(
                {
                    "group_id": f"EXACT-{idx_g}",
                    "record_count": len(row_nums),
                    "row_numbers": row_nums,
                    "sample_record": sample,
                    "evidence": f"All {len(key_cols)} columns match identically across rows {row_nums}.",
                }
            )

    # 2. Single / Composite Business-Key Duplicate Groups
    key_groups: list[dict[str, Any]] = []
    if bkeys:
        miss_masks = {str(c): _missing_mask(df_reset[c]) for c in bkeys}
        non_null_mask = pd.Series(True, index=df_reset.index)
        for kc in bkeys:
            non_null_mask &= ~miss_masks[kc]
        sub = df_reset.loc[non_null_mask].copy()
        if not sub.empty:
            for kc in bkeys:
                sub[f"__k_{kc}"] = sub[kc].astype("string").str.strip()
            k_cols_norm = [f"__k_{kc}" for kc in bkeys]
            kdup_mask = sub.duplicated(subset=k_cols_norm, keep=False)
            if kdup_mask.any():
                kdup_sub = sub[kdup_mask].copy()
                kdup_sub["_row_num"] = kdup_sub.index + 1
                non_key_cols = [str(c) for c in df_reset.columns if str(c) not in bkeys]
                for idx_g, (kvals, grp) in enumerate(kdup_sub.groupby(k_cols_norm, sort=False), start=1):
                    key_display = str(kvals) if len(bkeys) == 1 else " | ".join(str(x) for x in kvals)
                    row_nums = [int(r) for r in grp["_row_num"].tolist()]
                    conflicts = [
                        c for c in non_key_cols
                        if grp[c].fillna("__NULL__").astype("string").str.strip().nunique() > 1
                    ]
                    key_groups.append(
                        {
                            "group_id": f"KEY-{idx_g}",
                            "key_columns": bkeys,
                            "key_value": key_display,
                            "record_count": len(row_nums),
                            "row_numbers": row_nums,
                            "conflicting_columns": conflicts,
                            "evidence": (
                                f"Duplicate {'composite ' if len(bkeys) > 1 else ''}key '{key_display}' "
                                f"across rows {row_nums}"
                                + (f"; conflicting attributes: {conflicts}" if conflicts else "; identical non-key fields.")
                            ),
                        }
                    )

    # 3. Configurable Fuzzy Similarity Candidate Groups
    entity_cols = [
        str(c) for c in df_reset.columns
        if col_meta_map.get(str(c), {}).get("semantic_type") == "Entity Name"
        or str(c).lower() in ("supplier_name", "account_name", "plant_name", "ingredient_name", "customer_name", "product_name")
    ]
    fuzzy_groups: list[dict[str, Any]] = []
    total_fuzzy_pairs = 0

    for col in entity_cols:
        miss = _missing_mask(df_reset[col])
        non_null_idx = [int(i) for i in df_reset.index[~miss].tolist()]
        if len(non_null_idx) < 2 or len(non_null_idx) > 1500:
            continue
        raw_vals = [str(df_reset.at[i, col]).strip() for i in non_null_idx]
        lower_vals = [re.sub(r"\s+", " ", v.lower()) for v in raw_vals]
        vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 4))
        try:
            mat = vec.fit_transform(lower_vals)
        except ValueError:
            continue
        sim = cosine_similarity(mat)
        num_toks = [_numeric_tokens(v) for v in lower_vals]

        # Union-find clustering over matched pairs
        parent: dict[int, int] = {}

        def find(x: int) -> int:
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def union(x: int, y: int) -> None:
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[ry] = rx

        col_pairs: list[dict[str, Any]] = []
        for a in range(len(lower_vals)):
            for b in range(a + 1, len(lower_vals)):
                if (num_toks[a] or num_toks[b]) and num_toks[a] != num_toks[b]:
                    continue
                is_match, score, reason = _is_plausible_entity_duplicate(
                    lower_vals[a], lower_vals[b], float(sim[a, b]), float(similarity_cutoff)
                )
                if is_match:
                    row_a = non_null_idx[a]
                    row_b = non_null_idx[b]
                    union(row_a, row_b)
                    col_pairs.append(
                        {
                            "row_a": row_a + 1,
                            "row_b": row_b + 1,
                            "value_a": raw_vals[a],
                            "value_b": raw_vals[b],
                            "similarity": score,
                            "reason": reason,
                        }
                    )

        if col_pairs:
            total_fuzzy_pairs += len(col_pairs)
            clusters: dict[int, list[int]] = {}
            participating = {p["row_a"] - 1 for p in col_pairs} | {p["row_b"] - 1 for p in col_pairs}
            for r_idx in sorted(participating):
                root = find(r_idx)
                clusters.setdefault(root, []).append(r_idx)

            context_cols = [c for c in ("country", "city", "category", "category_id") if c in df_reset.columns and c != col]
            for g_idx, members_idx in enumerate(clusters.values(), start=1):
                member_rows_1based = [m + 1 for m in members_idx]
                grp_pairs = [
                    p for p in col_pairs
                    if p["row_a"] in member_rows_1based and p["row_b"] in member_rows_1based
                ]
                shared_ctx = [
                    c for c in context_cols
                    if df_reset.loc[members_idx, c].dropna().astype("string").str.strip().nunique() == 1
                ]
                fuzzy_groups.append(
                    {
                        "group_id": f"FUZZY-{col}-{g_idx}",
                        "column_name": col,
                        "record_count": len(members_idx),
                        "row_numbers": member_rows_1based,
                        "values": [str(df_reset.at[m, col]).strip() for m in members_idx],
                        "max_similarity": max(p["similarity"] for p in grp_pairs),
                        "pairs": grp_pairs,
                        "shared_context_columns": shared_ctx,
                        "evidence": (
                            f"{len(members_idx)} candidate duplicate records in '{col}' (max similarity "
                            f"{max(p['similarity'] for p in grp_pairs):.3f}); matched via {grp_pairs[0]['reason']}"
                            + (f"; matching {shared_ctx}" if shared_ctx else ".")
                        ),
                    }
                )

    return {
        "dataset_id": dataset_id,
        "dataset_name": dataset_name,
        "version_number": version_number,
        "row_count": n_rows,
        "similarity_cutoff": float(similarity_cutoff),
        "business_key_columns": bkeys,
        "exact_duplicate_groups": exact_groups,
        "key_duplicate_groups": key_groups,
        "fuzzy_candidate_groups": fuzzy_groups,
        "summary": {
            "exact_groups": len(exact_groups),
            "key_groups": len(key_groups),
            "fuzzy_groups": len(fuzzy_groups),
            "fuzzy_pairs": total_fuzzy_pairs,
        },
    }


# =============================================================================
# 5. RELATIONSHIP IMPACT ANALYTICS
# =============================================================================


def compute_relationship_impact(
    *,
    relationships: list[dict[str, Any]],
    datasets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Analyze parent/child impact & connected dataset risk strictly from confirmed relationships."""
    active_statuses = {"Confirmed Valid", "Broken / Orphans Found"}
    broken_status = "Broken / Orphans Found"

    ds_lookup = {int(d["dataset_id"]): d for d in datasets}
    status_counts = {
        "Confirmed Valid": 0,
        "Broken / Orphans Found": 0,
        "Pending Confirmation": 0,
        "Not Assessed - No Non-Null Keys": 0,
        "Rejected": 0,
        "Inactive": 0,
    }

    total_active_orphans = 0
    total_active_matched = 0
    orphan_distribution: list[dict[str, Any]] = []
    parent_impact: dict[int, dict[str, Any]] = {}
    child_impact: dict[int, dict[str, Any]] = {}
    adj: dict[int, set[int]] = {}

    for r in relationships:
        st = str(r["validation_status"])
        status_counts[st] = status_counts.get(st, 0) + 1
        pid = int(r["parent_dataset_id"])
        cid = int(r["child_dataset_id"])
        orphans = int(r.get("orphan_count") or 0)
        matched = int(r.get("matched_count") or 0)

        # Only active confirmed links impact actual Referential Integrity metrics
        if st not in active_statuses:
            continue

        total_active_orphans += orphans
        total_active_matched += matched
        adj.setdefault(pid, set()).add(cid)
        adj.setdefault(cid, set()).add(pid)

        p_entry = parent_impact.setdefault(
            pid,
            {
                "dataset_id": pid,
                "dataset_name": str(r["parent_dataset_name"]),
                "active_child_links": 0,
                "broken_child_links": 0,
                "total_orphans_in_children": 0,
                "duplicate_parent_keys": 0,
            },
        )
        p_entry["active_child_links"] += 1
        p_entry["duplicate_parent_keys"] = max(p_entry["duplicate_parent_keys"], int(r.get("duplicate_parent_keys") or 0))

        c_entry = child_impact.setdefault(
            cid,
            {
                "dataset_id": cid,
                "dataset_name": str(r["child_dataset_name"]),
                "active_parent_links": 0,
                "broken_parent_links": 0,
                "total_orphans": 0,
                "total_null_fks": 0,
            },
        )
        c_entry["active_parent_links"] += 1
        c_entry["total_null_fks"] += int(r.get("null_fk_count") or 0)

        if st == broken_status:
            p_entry["broken_child_links"] += 1
            p_entry["total_orphans_in_children"] += orphans
            c_entry["broken_parent_links"] += 1
            c_entry["total_orphans"] += orphans
            orphan_distribution.append(
                {
                    "relationship_id": int(r["relationship_id"]),
                    "link": f"{r['parent_dataset_name']}.{r['parent_column']} -> {r['child_dataset_name']}.{r['child_column']}",
                    "parent_dataset": r["parent_dataset_name"],
                    "child_dataset": r["child_dataset_name"],
                    "discovery_confidence_score": float(r.get("discovery_confidence_score") or r.get("confidence_score") or 0.0),
                    "referential_integrity_pct": r.get("referential_integrity_pct") if "referential_integrity_pct" in r else r.get("match_rate_pct"),
                    "orphan_count": orphans,
                    "missing_parent_keys": int(r.get("missing_parent_keys") or 0),
                    "duplicate_parent_keys": int(r.get("duplicate_parent_keys") or 0),
                    "null_fk_count": int(r.get("null_fk_count") or 0),
                }
            )

    # Connected blast-radius clusters across confirmed relationships
    visited: set[int] = set()
    connected_risk: list[dict[str, Any]] = []
    for node in sorted(adj):
        if node in visited:
            continue
        comp_ids: list[int] = []
        stack = [node]
        visited.add(node)
        while stack:
            cur = stack.pop()
            comp_ids.append(cur)
            for nb in adj.get(cur, set()):
                if nb not in visited:
                    visited.add(nb)
                    stack.append(nb)
        comp_names = sorted(
            str(ds_lookup[did]["logical_name"]) if did in ds_lookup else f"Dataset-{did}"
            for did in comp_ids
        )
        broken_in_comp = sum(parent_impact.get(did, {}).get("broken_child_links", 0) for did in comp_ids)
        orphans_in_comp = sum(parent_impact.get(did, {}).get("total_orphans_in_children", 0) for did in comp_ids)
        connected_risk.append(
            {
                "cluster_datasets": comp_names,
                "dataset_count": len(comp_ids),
                "broken_links_in_cluster": broken_in_comp,
                "total_orphans_in_cluster": orphans_in_comp,
                "cluster_risk_level": "High" if broken_in_comp > 0 else "Low",
            }
        )

    orphan_distribution.sort(key=lambda x: (-x["orphan_count"], x["link"]))
    parent_list = sorted(parent_impact.values(), key=lambda x: (-x["total_orphans_in_children"], -x["broken_child_links"], x["dataset_name"]))
    child_list = sorted(child_impact.values(), key=lambda x: (-x["total_orphans"], -x["broken_parent_links"], x["dataset_name"]))

    return {
        "total_relationships": len(relationships),
        "status_counts": status_counts,
        "active_confirmed_count": status_counts["Confirmed Valid"] + status_counts["Broken / Orphans Found"],
        "broken_confirmed_count": status_counts["Broken / Orphans Found"],
        "pending_excluded_count": status_counts["Pending Confirmation"],
        "rejected_inactive_excluded_count": status_counts["Rejected"] + status_counts["Inactive"],
        "total_active_orphans": total_active_orphans,
        "total_active_matched": total_active_matched,
        "orphan_distribution": orphan_distribution,
        "parent_impact": parent_list,
        "child_impact": child_list,
        "connected_risk_clusters": connected_risk,
    }


# =============================================================================
# 6. DATASET RISK PRIORITIZATION
# =============================================================================


def compute_dataset_risk_prioritization(
    *,
    explorer_rows: list[dict[str, Any]],
    latest_readiness_by_ds: dict[int, dict[str, Any]],
    metadata_by_ds: dict[int, dict[str, Any]],
    relationships: list[dict[str, Any]],
    open_recommendations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute documented 0-100 risk score per active dataset (never treats missing assessment as 0)."""
    ranked: list[dict[str, Any]] = []

    for ds in explorer_rows:
        did = int(ds["dataset_id"])
        qa_sc = ds.get("quality_score")
        crit_cnt = int(ds.get("critical_issues_count") or 0)
        mr = latest_readiness_by_ds.get(did)
        blockers = list(mr.get("blocking_issues") or []) if mr else []

        # Active confirmed broken relationships where dataset is child (and parent duplicate PK exposure)
        child_rels = [r for r in relationships if int(r["child_dataset_id"]) == did]
        broken_confirmed = [r for r in child_rels if r["validation_status"] == "Broken / Orphans Found"]
        pending_rels = [r for r in relationships if (int(r["child_dataset_id"]) == did or int(r["parent_dataset_id"]) == did) and r["validation_status"] == "Pending Confirmation"]
        total_orphans = sum(int(r.get("orphan_count") or 0) for r in broken_confirmed)

        meta = metadata_by_ds.get(did) or {}
        meta_comp_score = float((meta.get("completeness_report") or {}).get("completeness_score") or meta.get("metadata_completeness_score") or 0.0)
        owner = str(meta.get("business_owner") or ds.get("business_owner") or "Unassigned").strip()
        meta_status = str(meta.get("approval_status") or ds.get("approval_status") or "Draft")
        cls_status = str(ds.get("classification_status") or "Not Classified")

        ds_open_recs = [
            rec for rec in open_recommendations
            if int(rec["dataset_id"]) == did and rec.get("status") in ("Open", "In Progress")
        ]

        factors: list[str] = []
        # 1. Quality deficit (0-35 pts; unassessed -> 17.5 uncertainty pts)
        if qa_sc is not None:
            q_pts = round(min(35.0, max(0.0, 0.35 * (100.0 - float(qa_sc)))), 2)
            if float(qa_sc) < 95.0:
                factors.append(f"Quality deficit ({float(qa_sc):.1f}%)")
        else:
            q_pts = 17.5
            factors.append("Quality not assessed (+17.5 uncertainty)")

        # 2. Critical issues & migration blockers (0-25 pts)
        ib_pts = round(min(25.0, min(15.0, crit_cnt * 5.0) + min(10.0, len(blockers) * 2.5)), 2)
        if crit_cnt > 0:
            factors.append(f"{crit_cnt} Critical quality issue(s)")
        if blockers:
            factors.append(f"{len(blockers)} migration blocker(s)")

        # 3. Broken confirmed relationships (0-15 pts)
        ri_pts = round(min(15.0, len(broken_confirmed) * 7.5 + (5.0 if total_orphans > 0 else 0.0)), 2)
        if broken_confirmed:
            factors.append(f"{len(broken_confirmed)} broken confirmed link(s) ({total_orphans} orphans)")

        # 4. Metadata completeness & ownership gap (0-15 pts)
        owner_missing = (not owner or owner.lower() == "unassigned")
        meta_pts = round(min(15.0, 0.10 * max(0.0, 100.0 - meta_comp_score) + (5.0 if owner_missing else 0.0)), 2)
        if owner_missing:
            factors.append("Unassigned Business Owner")
        if meta_comp_score < 100.0:
            factors.append(f"Metadata completeness {meta_comp_score:.0f}%")

        # 5. Pending governance decisions (0-10 pts)
        gov_raw = (
            (3.0 if cls_status not in ("Confirmed", "Overridden") else 0.0)
            + (3.0 if meta_status != "Approved" else 0.0)
            + (2.0 if len(pending_rels) > 0 else 0.0)
            + (min(2.0, len(ds_open_recs) * 0.5))
        )
        gov_pts = round(min(10.0, gov_raw), 2)
        if meta_status != "Approved":
            factors.append(f"Metadata status '{meta_status}'")
        if cls_status not in ("Confirmed", "Overridden"):
            factors.append(f"Classification status '{cls_status}'")
        if pending_rels:
            factors.append(f"{len(pending_rels)} pending relationship(s)")

        risk_score = round(min(100.0, q_pts + ib_pts + ri_pts + meta_pts + gov_pts), 2)

        if risk_score >= 60.0 or crit_cnt >= 3 or len(broken_confirmed) >= 2:
            risk_cat = "Critical"
        elif risk_score >= 35.0 or crit_cnt >= 1 or len(broken_confirmed) >= 1:
            risk_cat = "High"
        elif risk_score >= 15.0:
            risk_cat = "Medium"
        else:
            risk_cat = "Low"

        if qa_sc is None:
            next_action = "Execute Stage 4 Quality Assessment and assign Business Owner."
        elif len(broken_confirmed) > 0:
            next_action = "Reconcile orphan foreign keys in confirmed broken relationship(s)."
        elif crit_cnt > 0:
            next_action = "Inspect Critical quality issues in Issue Explorer and upload remediated version."
        elif owner_missing or meta_status != "Approved":
            next_action = "Complete mandatory metadata, assign Business Owner, and obtain Steward approval."
        elif pending_rels:
            next_action = "Confirm or reject pending candidate relationships."
        else:
            next_action = "Maintain monitoring; ready for controlled migration sign-off."

        ranked.append(
            {
                "dataset_id": did,
                "dataset_code": ds["dataset_code"],
                "logical_name": ds["logical_name"],
                "version_number": int(ds["version_number"]),
                "risk_score": risk_score,
                "risk_category": risk_cat,
                "assessment_coverage": (
                    "Full"
                    if (qa_sc is not None and mr is not None)
                    else ("Partial" if (qa_sc is not None or mr is not None) else "Unassessed")
                ),
                "contributing_factors": factors,
                "component_scores": {
                    "quality_deficit_35": q_pts,
                    "issues_blockers_25": ib_pts,
                    "broken_relationships_15": ri_pts,
                    "metadata_owner_15": meta_pts,
                    "pending_governance_10": gov_pts,
                },
                "evidence": {
                    "quality_score": qa_sc if qa_sc is not None else "Not Assessed",
                    "critical_issues": crit_cnt,
                    "migration_blockers": len(blockers),
                    "broken_confirmed_relationships": len(broken_confirmed),
                    "orphan_rows": total_orphans,
                    "metadata_completeness_pct": meta_comp_score,
                    "business_owner": owner or "Unassigned",
                    "pending_relationships": len(pending_rels),
                    "formula": RISK_FORMULA_DOC,
                },
                "recommended_next_action": next_action,
            }
        )

    ranked.sort(key=lambda r: (-r["risk_score"], r["dataset_code"]))
    return ranked


# =============================================================================
# 7. COMPARATIVE ANALYTICS
# =============================================================================


def compute_comparative_analytics(
    *,
    explorer_rows: list[dict[str, Any]],
    latest_qa_by_ds: dict[int, dict[str, Any]],
    metadata_by_ds: dict[int, dict[str, Any]],
    relationships: list[dict[str, Any]],
    risk_rows: list[dict[str, Any]],
    trends: dict[str, Any],
) -> dict[str, Any]:
    """Build cross-dataset and cross-version comparison matrices."""
    risk_map = {int(r["dataset_id"]): r for r in risk_rows}
    dataset_matrix: list[dict[str, Any]] = []

    for ds in explorer_rows:
        did = int(ds["dataset_id"])
        qa = latest_qa_by_ds.get(did) or {}
        meta = metadata_by_ds.get(did) or {}
        rk = risk_map.get(did) or {}
        child_rels = [r for r in relationships if int(r["child_dataset_id"]) == did]
        conf_valid = sum(1 for r in child_rels if r["validation_status"] == "Confirmed Valid")
        conf_broken = sum(1 for r in child_rels if r["validation_status"] == "Broken / Orphans Found")
        pend = sum(1 for r in child_rels if r["validation_status"] == "Pending Confirmation")

        if conf_broken > 0:
            rel_health = f"Broken ({conf_broken})"
        elif conf_valid > 0:
            rel_health = f"Valid ({conf_valid})"
        elif pend > 0:
            rel_health = f"Pending ({pend})"
        else:
            rel_health = "Unmapped"

        dataset_matrix.append(
            {
                "dataset_id": did,
                "dataset_code": ds["dataset_code"],
                "dataset_name": ds["logical_name"],
                "version": f"v{ds['version_number']}",
                "classification": ds["classification_category"],
                "quality_score": qa.get("overall_quality_score"),
                "completeness_score": qa.get("completeness_score"),
                "uniqueness_score": qa.get("uniqueness_score"),
                "validity_score": qa.get("validity_score"),
                "consistency_score": qa.get("consistency_score"),
                "referential_score": qa.get("referential_score"),
                "readiness_score": ds.get("readiness_score"),
                "readiness_outcome": ds.get("readiness_outcome"),
                "metadata_completeness_pct": float(
                    (meta.get("completeness_report") or {}).get("completeness_score")
                    or meta.get("metadata_completeness_score")
                    or 0.0
                ),
                "relationship_health": rel_health,
                "risk_score": rk.get("risk_score"),
                "risk_category": rk.get("risk_category"),
            }
        )

    return {
        "dataset_comparison": dataset_matrix,
        "version_comparisons": list(trends.get("comparisons") or []),
    }
