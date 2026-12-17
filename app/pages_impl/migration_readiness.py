"""Module 9 UI: Migration Readiness Assessment & Governance Recommendations."""

from __future__ import annotations

import html
import json
from typing import Any

import pandas as pd
import streamlit as st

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
from services.migration_service import (
    RECOMMENDATION_STATUSES,
    assess_migration_readiness,
    get_latest_readiness,
    get_recommendations,
    update_recommendation_status,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Migration Readiness Assessment",
        "Evaluate whether each dataset is safe to move to the target ERP with clear separation of blockers, warnings, and evidence.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    ds = dataset_selector_bar(datasets, key_prefix="mr")
    if ds is None:
        render_empty_state("No Datasets Available", "Upload and profile a dataset first to assess migration readiness.")
        return

    did = int(ds["dataset_id"])
    can_assess = check_ui_permission(user, "run_quality")

    c1, c2 = st.columns([2.4, 1.2])
    with c1:
        target_override = st.text_input(
            "Target System Override (leave blank to use Metadata Catalogue target system)",
            value="",
            placeholder="e.g., SnackSphere S/4HANA ERP",
            key="mr_target_sys",
        )
    with c2:
        st.write("")
        if st.button("Assess Migration Readiness", type="primary", disabled=not can_assess, width="stretch", key="mr_assess_btn"):
            try:
                assess_migration_readiness(
                    did,
                    actor_user_id=user["user_id"],
                    target_system=target_override.strip() or None,
                    db_path=db_path,
                )
                show_notification("success", "Completed fresh Migration Readiness assessment.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    mr = get_latest_readiness(did, db_path=db_path)
    if mr is None:
        render_empty_state(
            "Dataset Migration Readiness Not Assessed",
            "Unassessed datasets are never assumed Ready. Click 'Assess Migration Readiness' to run the readiness gate check.",
        )
        return

    outcome = str(mr["readiness_outcome"])
    score = mr.get("overall_readiness_score")
    ev = mr.get("evidence", {})

    outcome_tone = (
        "success"
        if outcome == "Ready for Migration"
        else ("warning" if outcome in ("Ready with Conditions", "Needs Remediation") else ("muted" if outcome == "Cannot Assess" else "danger"))
    )

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        render_kpi_card("Readiness Outcome", outcome, f"Target: {mr['target_system']}", outcome_tone)
    with k2:
        render_kpi_card(
            "Readiness Score",
            f"{score:.1f}%" if score is not None else "Cannot Assess",
            "Composite readiness index",
            outcome_tone,
        )
    with k3:
        qa_val = ev.get("data_quality_score")
        render_kpi_card("Data Quality", f"{qa_val:.1f}%" if isinstance(qa_val, (int, float)) else "Not Assessed", f"Crit: {ev.get('critical_issues_count', 0)} | High: {ev.get('high_issues_count', 0)}", "neutral")
    with k4:
        meta_val = ev.get("metadata_completeness_score")
        render_kpi_card(
            "Metadata & Owner",
            f"{meta_val:.0f}%" if isinstance(meta_val, (int, float)) else "-",
            f"Owner: {ev.get('business_owner', 'Unassigned')} ({ev.get('metadata_approval_status', 'Draft')})",
            "success" if ev.get("metadata_approval_status") == "Approved" else "warning",
        )
    with k5:
        bkeys = ev.get("business_key_columns") or []
        compat = ev.get("target_compatible")
        render_kpi_card(
            "Target Compatibility",
            "Compatible" if compat else ("Blocked" if compat is False else "Not Assessed"),
            f"Keys: {', '.join(bkeys) if bkeys else 'None configured'}",
            "success" if compat else ("danger" if compat is False else "muted"),
        )

    st.write("")

    # Clear visual separation between Blockers and Warnings
    b_col, w_col = st.columns(2)
    with b_col:
        st.subheader(f"Blocking Issues ({len(mr['blocking_issues'])})")
        if not mr["blocking_issues"]:
            show_notification("success", "No migration blockers identified.")
        else:
            for b in mr["blocking_issues"]:
                st.markdown(f'<div class="db-blocker-box"><strong>Blocker:</strong> {html.escape(b)}</div>', unsafe_allow_html=True)

    with w_col:
        st.subheader(f"Warnings & Conditions ({len(mr['warnings'])})")
        if not mr["warnings"]:
            st.caption("No advisory warnings or conditions.")
        else:
            for w in mr["warnings"]:
                st.markdown(f'<div class="db-warning-box"><strong>Warning:</strong> {html.escape(w)}</div>', unsafe_allow_html=True)

    with st.expander("Underlying Readiness Evidence & Relationship Health"):
        st.json(ev)

    # Governance Recommendations Table
    recs = get_recommendations(dataset_id=did, db_path=db_path)
    st.subheader("Recommended Remediation & Governance Actions")
    if not recs:
        st.caption("No open recommendations for this dataset.")
        return

    rec_df = pd.DataFrame(
        [
            {
                "Rec ID": r["mig_rec_id"],
                "Priority": r["priority"],
                "Category": r["category"],
                "Explanation": r["reason"],
                "Suggested Action": r["suggested_action"],
                "Evidence": json.dumps(r.get("evidence", {})),
                "Status": r["status"],
            }
            for r in recs
        ]
    )
    render_data_table(rec_df, key="mr_recs_tbl")

    can_edit_rec = check_ui_permission(user, "edit_metadata")
    can_accept_risk = check_ui_permission(user, "approve_governance")
    if not can_edit_rec:
        show_notification("info", f"Role '{user['role']}' has read-only access to recommendations.")
    else:
        r_map = {int(r["mig_rec_id"]): r for r in recs}
        c_rec1, c_rec2, c_rec3 = st.columns([2.2, 1.3, 1.0])
        sel_rec_id = c_rec1.selectbox(
            "Select Recommendation to Update",
            options=list(r_map.keys()),
            format_func=lambda rid: f"#{rid} [{r_map[rid]['priority']}] {r_map[rid]['description']} ({r_map[rid]['status']})",
            key="mr_rec_sel",
        )
        allowed_statuses = [
            s for s in RECOMMENDATION_STATUSES if (s != "Accepted Risk" or can_accept_risk)
        ]
        next_rec_status = c_rec2.selectbox("New Status", options=allowed_statuses, key="mr_rec_status_sel")
        c_rec3.write("")
        if c_rec3.button("Update Status", width="stretch", key="mr_rec_upd_btn"):
            try:
                update_recommendation_status(
                    int(sel_rec_id),
                    actor_user_id=user["user_id"],
                    new_status=next_rec_status,
                    db_path=db_path,
                )
                show_notification("success", f"Updated recommendation #{sel_rec_id} to '{next_rec_status}'.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))
