"""Module 5 UI: 5-Dimension Data Quality Scorecard & Rule Evidence."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from app.components.charts import build_quality_dimensions_bar_chart, build_severity_bar_chart
from app.components.ui_elements import (
    dataset_selector_bar,
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    show_notification,
)
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.quality_service import get_issues, get_latest_assessment, run_quality_assessment


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Data Quality Assessment",
        "Deterministic 5-dimension evaluation with configurable weights and strict separation from governance review status.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    ds = dataset_selector_bar(datasets, key_prefix="qa")
    if ds is None:
        render_empty_state("No Datasets Available", "Upload a dataset first to execute data quality validation.")
        return

    did = int(ds["dataset_id"])
    can_run = check_ui_permission(user, "run_quality")

    c_info, c_btn = st.columns([3.2, 1.1])
    with c_btn:
        if st.button("Run Quality Assessment", type="primary", disabled=not can_run, width="stretch", key="qa_run_btn"):
            try:
                run_quality_assessment(did, actor_user_id=user["user_id"], db_path=db_path)
                show_notification("success", "Completed fresh 5-dimension quality assessment.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    qa = get_latest_assessment(did, db_path=db_path)
    if qa is None:
        render_empty_state(
            "Dataset Quality Not Yet Assessed",
            "Click 'Run Quality Assessment' to compute Completeness, Uniqueness, Validity, Consistency, and active Referential Integrity.",
        )
        return

    with c_info:
        st.caption(
            f"Assessment ID `{qa['assessment_id']}` | Timestamp: `{qa['assessed_at']}` | "
            f"Note: Quality scores reflect actual source records only and do not change when issues are marked Resolved."
        )

    # Top KPIs
    overall = qa.get("overall_quality_score")
    tier = qa.get("readiness_tier", "Cannot Assess - No Records")
    ev = qa.get("evidence", {})
    crit_cnt = int(qa.get("critical_issues_count") or 0)
    high_cnt = int(ev.get("high_issues_count") or 0)
    total_iss = int(qa.get("total_issues_count") or 0)

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        render_kpi_card(
            "Overall Quality Score",
            f"{overall:.2f}%" if overall is not None else "Cannot Assess",
            tier,
            "muted" if overall is None else ("success" if overall >= 85 and crit_cnt == 0 else ("warning" if overall >= 60 else "danger")),
        )
    with k2:
        ri_val = qa.get("referential_score")
        render_kpi_card(
            "Referential Integrity",
            f"{ri_val:.1f}%" if ri_val is not None else "Not Assessed",
            "Confirmed active links only" if ri_val is not None else "Excluded from weighted avg",
            "muted" if ri_val is None else ("success" if ri_val == 100.0 else "danger"),
        )
    with k3:
        render_kpi_card("Total Issues", str(total_iss), "Across evaluated rules", "warning" if total_iss > 0 else "success")
    with k4:
        render_kpi_card("Critical Issues", str(crit_cnt), "Keys, orphans, inverted dates", "danger" if crit_cnt > 0 else "success")
    with k5:
        render_kpi_card("High Severity", str(high_cnt), "Invalid IDs, dates, ranges", "warning" if high_cnt > 0 else "success")

    if overall is None:
        show_notification("warning", "Dataset contains zero records ('Cannot Assess - No Records'). Empty datasets are never scored as 0%.")

    st.write("")
    dims = qa.get("dimensions", [])
    issues = get_issues(dataset_id=did, db_path=db_path)

    sev_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0, "Informational": 0}
    for iss in issues:
        sev = str(iss.get("severity", "Informational"))
        sev_counts[sev] = sev_counts.get(sev, 0) + 1

    ch1, ch2 = st.columns([1.35, 1.0])
    with ch1:
        st.plotly_chart(build_quality_dimensions_bar_chart(dims), width="stretch", key="qa_dim_chart")
    with ch2:
        st.plotly_chart(build_severity_bar_chart(sev_counts), width="stretch", key="qa_sev_chart")

    st.subheader("Five-Dimension Scorecard & Evidence")
    dim_df = pd.DataFrame(
        [
            {
                "Dimension": d.get("dimension_name") or d.get("dimension"),
                "Assessment Status": d.get("status") or d.get("assessment_status"),
                "Score": f"{d['score']:.2f}%" if d.get("score") is not None else "Not Assessed",
                "Configured Weight": f"{float(d['configured_weight']) * 100:.0f}%",
                "Effective Weight": f"{float(d['effective_weight']) * 100:.1f}%" if d.get("score") is not None else "0.0% (Excluded)",
                "Records / Cells Evaluated": d["total_evaluated"],
                "Passing": d["passing_count"],
                "Failing": d["failing_count"],
                "Evidence Summary": json.dumps(d.get("evidence", {})),
            }
            for d in dims
        ]
    )
    render_data_table(dim_df, key="qa_dims_table")

    rule_results = qa.get("rule_results", [])
    if rule_results:
        st.subheader("Evaluated Quality Rules Breakdown")
        rule_df = pd.DataFrame(
            [
                {
                    "Rule ID": r["rule_id"],
                    "Rule Name": r["rule_name"],
                    "Dimension": r["dimension"],
                    "Columns": ", ".join(r.get("target_columns") or []) or "Dataset-wide",
                    "Status": r.get("status") or r.get("evaluation_status"),
                    "Affected Rows": r.get("affected_row_count") if "affected_row_count" in r else r.get("affected_rows", 0),
                    "Evidence": json.dumps(r.get("evidence", {})),
                }
                for r in rule_results
            ]
        )
        render_data_table(rule_df, key="qa_rules_table")
