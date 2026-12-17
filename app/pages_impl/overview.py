"""Module 1 UI: Executive Overview Dashboard."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.charts import build_donut_distribution_chart
from app.components.ui_elements import (
    render_confirm_action,
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    show_notification,
)
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.dashboard_service import get_overview_metrics
from services.demo_workspace_service import get_demo_workspace_status, initialize_demo_workspace


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]
    is_demo = ctx["workspace_mode"] == "demo"

    header_col, action_col = st.columns([4, 1.3])
    with header_col:
        render_page_header(
            "Executive Overview",
            "Enterprise Data Quality, Governance & Migration Readiness across active datasets.",
            badge_text="SnackSphere Demo" if is_demo else "Production Workspace",
        )
    with action_col:
        st.write("")
        if st.button(
            "Upload Dataset",
            type="primary",
            width="stretch",
            disabled=not check_ui_permission(user, "upload"),
            key="overview_upload_cta",
        ):
            st.session_state["active_page"] = "Dataset Explorer"
            st.rerun()

    metrics = get_overview_metrics(db_path=db_path)

    if metrics["last_updated"]:
        st.caption(f"Last persisted platform activity: `{metrics['last_updated']}`")

    # Priority 0: Explicit, Honest Empty State (Zero fabricated KPIs)
    if metrics["total_datasets"] == 0:
        render_empty_state(
            "No Datasets Registered in This Workspace",
            "Upload CSV, XLSX, or XLS business files in Dataset Explorer to begin automated profiling, classification, and readiness checks.",
            guidance="Production workspaces never mix synthetic demo records with real uploaded datasets.",
        )
        if not is_demo and ctx.get("enable_demo_workspace", True) and check_ui_permission(user, "upload"):
            demo_status = get_demo_workspace_status(ctx["demo_db_path"])
            st.markdown("---")
            st.subheader("Optional Isolated Demo Workspace (SnackSphere Foods)")
            st.caption(
                "Initialize all 11 synthetic SnackSphere Foods datasets into a completely separate demo database "
                "without modifying your production database."
            )
            c1, c2 = st.columns([1.5, 2.5])
            with c1:
                render_confirm_action(
                    state_key="confirm_init_demo_ws",
                    trigger_label="Initialize Demo Workspace",
                    prompt_message="Create/refresh isolated SnackSphere demo database under data/demo_workspace/? Production data remains untouched.",
                    confirm_label="Confirm Demo Setup",
                    on_confirm=lambda: _run_demo_init(user["user_id"], ctx),
                )
            with c2:
                if demo_status["exists"] and demo_status["dataset_count"] > 0:
                    if st.button("Switch to Existing Demo Workspace", key="switch_demo_existing"):
                        st.session_state["workspace_mode"] = "demo"
                        st.rerun()
        return

    # Priority 1: Executive KPI Row (Calculated 100% from stored DB)
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    avg_q = metrics["avg_quality_score"]
    avg_q_str = f"{avg_q:.1f}%" if avg_q is not None else "Not Assessed"
    avg_tone = (
        "muted" if avg_q is None else ("success" if avg_q >= 85.0 else ("warning" if avg_q >= 60.0 else "danger"))
    )

    with k1:
        render_kpi_card("Total Datasets", str(metrics["total_datasets"]), f"{metrics['total_records']:,} active rows", "neutral")
    with k2:
        render_kpi_card("Avg Quality Score", avg_q_str, "Weighted 5-dimension avg", avg_tone)
    with k3:
        render_kpi_card(
            "Ready for Migration",
            str(metrics["ready_for_migration_count"]),
            f"{metrics['strictly_ready_count']} unconditional",
            "success" if metrics["ready_for_migration_count"] > 0 else "muted",
        )
    with k4:
        render_kpi_card(
            "Needs Remediation",
            str(metrics["needs_remediation_count"]),
            "Blocked or below threshold",
            "warning" if metrics["needs_remediation_count"] > 0 else "success",
        )
    with k5:
        render_kpi_card(
            "Critical Issues",
            str(metrics["critical_issues_count"]),
            "Open Critical findings",
            "danger" if metrics["critical_issues_count"] > 0 else "success",
        )
    with k6:
        render_kpi_card(
            "Pending Approvals",
            str(metrics["pending_approvals_count"]),
            "Metadata / Class. / Rel.",
            "warning" if metrics["pending_approvals_count"] > 0 else "success",
        )

    st.write("")

    # Priority 2: Overall Platform Health & Migration Readiness
    col_health, col_ready = st.columns(2)
    with col_health:
        st.plotly_chart(
            build_donut_distribution_chart("1. Dataset Health Distribution", metrics["health_distribution"]),
            width="stretch",
            key="ov_health_chart",
        )
    with col_ready:
        st.plotly_chart(
            build_donut_distribution_chart("2. Migration Readiness Distribution", metrics["readiness_distribution"]),
            width="stretch",
            key="ov_readiness_chart",
        )

    # Priority 3: Attention Required
    st.subheader("3. Attention Required")
    att = metrics["attention_required"]
    if not att:
        show_notification("success", "No critical blockers or remediation alerts across active datasets.")
    else:
        att_df = pd.DataFrame(
            [
                {
                    "Code": item["dataset_code"],
                    "Dataset": item["logical_name"],
                    "Version": f"v{item['version_number']}",
                    "Quality Score": f"{item['quality_score']:.1f}%" if item["quality_score"] is not None else "Not Assessed",
                    "Readiness": item["readiness_outcome"],
                    "Critical Issues": item["critical_issues_count"],
                    "Action Needed": item["reasons"],
                }
                for item in att
            ]
        )
        render_data_table(att_df, key="ov_attention_table")

    # Priority 4 & 5: Dataset Classification & Recent Activity
    col_cls, col_act = st.columns([1.05, 1.35])
    with col_cls:
        st.plotly_chart(
            build_donut_distribution_chart("4. Data Classification Distribution", metrics["classification_distribution"]),
            width="stretch",
            key="ov_cls_chart",
        )
    with col_act:
        st.markdown("**5. Recent Governance & Analysis Activity**")
        acts = metrics["recent_activity"]
        if not acts:
            st.caption("No recent audit events recorded.")
        else:
            act_df = pd.DataFrame(
                [
                    {
                        "Timestamp": a["created_at"],
                        "Actor": a.get("username") or "system",
                        "Action": a["action_type"],
                        "Summary": a["summary"],
                    }
                    for a in acts[:10]
                ]
            )
            render_data_table(act_df, key="ov_activity_table", height=265)


def _run_demo_init(user_id: int, ctx: dict[str, Any]) -> None:
    try:
        initialize_demo_workspace(
            actor_user_id=user_id,
            source_db_path=ctx["prod_db_path"],
            demo_db_path=ctx["demo_db_path"],
            demo_uploads_dir=ctx["demo_uploads_dir"],
        )
        st.session_state["workspace_mode"] = "demo"
        st.session_state["selected_dataset_id"] = None
        show_notification("success", "Isolated SnackSphere Demo Workspace initialized successfully.")
    except DataBridgeError as exc:
        show_notification("error", str(exc))
