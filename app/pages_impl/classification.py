"""Module 4 UI: Explainable Data Classification & Human Governance Approval."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.charts import build_classification_scores_chart
from app.components.ui_elements import (
    dataset_selector_bar,
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    show_notification,
    status_badge_html,
)
from core.config import DATA_CATEGORIES
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.classification_service import (
    classify_and_save_dataset,
    confirm_classification,
    get_classification_history,
    get_dataset_classification,
    override_classification,
    reject_classification,
)
from services.dashboard_service import get_explorer_dataset_rows


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Intelligent Data Classification",
        "AI/rule-based recommendations with multi-signal confidence calibration. Humans make the final decision.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    ds = dataset_selector_bar(datasets, key_prefix="cls")
    if ds is None:
        render_empty_state("No Datasets Available", "Upload a dataset first to generate a classification recommendation.")
        return

    did = int(ds["dataset_id"])
    cls = get_dataset_classification(did, db_path=db_path)

    can_classify = check_ui_permission(user, "classify")
    can_approve = check_ui_permission(user, "approve_governance")

    top_left, top_right = st.columns([3, 1])
    with top_right:
        btn_label = "Reassess Classification" if cls else "Run Classification"
        if st.button(btn_label, type="primary", disabled=not can_classify, width="stretch", key="cls_run_btn"):
            try:
                classify_and_save_dataset(did, actor_user_id=user["user_id"], db_path=db_path)
                show_notification("success", "Generated fresh classification recommendation (Pending Review).")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    if cls is None:
        render_empty_state(
            "Dataset Not Yet Classified",
            "Click 'Run Classification' to analyze dataset structure, column semantics, keys, and relationships.",
        )
        return

    # KPI summary
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        render_kpi_card("Recommended Category", cls["recommended_category"], f"Engine v{cls['engine_version']}", "neutral")
    with k2:
        conf = float(cls["confidence_score"])
        render_kpi_card("Confidence Score", f"{conf:.1f}%", "Multi-signal evidence strength", "success" if conf >= 75 else "warning")
    with k3:
        render_kpi_card("Review Status", cls["review_status"], "Never auto-confirmed", "success" if cls["review_status"] in ("Confirmed", "Overridden") else ("danger" if cls["review_status"] == "Rejected" else "warning"))
    with k4:
        render_kpi_card("Approved Category", cls.get("final_category") or "Awaiting Review", f"Reviewer: {cls.get('reviewer_username') or '-'}", "neutral")

    st.write("")
    c_chart, c_ev = st.columns([1.1, 1.2])
    with c_chart:
        st.plotly_chart(build_classification_scores_chart(cls["category_scores"]), width="stretch", key="cls_bar")
    with c_ev:
        st.markdown("**Business Explanation**")
        st.info(cls["explanation"])

        st.markdown("**Positive Supporting Evidence**")
        for item in cls.get("positive_evidence", []):
            st.markdown(f"- {item}")

        contra = cls.get("contradictory_evidence", [])
        if contra:
            st.markdown("**Contradictory / Cautionary Signals**")
            for item in contra:
                st.markdown(f"- {item}")

        alts = cls.get("alternatives", [])
        if alts:
            st.markdown(
                "**Close Alternatives:** "
                + ", ".join(f"{a['category']} (score {a['score']})" for a in alts)
            )

    # Human Governance Workflow
    st.markdown("---")
    st.subheader("Human Classification Governance")
    if not can_approve:
        show_notification(
            "info",
            f"Role '{user['role']}' can review recommendations but only Data Steward or Admin can Confirm, Override, or Reject.",
        )
    else:
        act1, act2, act3 = st.columns(3)
        with act1:
            st.markdown("**Confirm AI Recommendation**")
            st.markdown(status_badge_html(cls["recommended_category"]), unsafe_allow_html=True)
            st.write("")
            if st.button("Confirm Classification", type="primary", width="stretch", key="cls_confirm_btn"):
                try:
                    confirm_classification(did, reviewer_id=user["user_id"], db_path=db_path)
                    show_notification("success", f"Confirmed classification as '{cls['recommended_category']}'.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

        with act2:
            st.markdown("**Override with Different Category**")
            override_cat = st.selectbox("Select Approved Category", options=list(DATA_CATEGORIES), key="cls_ovr_cat")
            override_reason = st.text_input("Override Justification (required)", key="cls_ovr_reason")
            if st.button("Override Classification", width="stretch", key="cls_ovr_btn"):
                try:
                    override_classification(
                        did,
                        reviewer_id=user["user_id"],
                        new_category=override_cat,
                        reason=override_reason,
                        db_path=db_path,
                    )
                    show_notification("success", f"Classification overridden to '{override_cat}'.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

        with act3:
            st.markdown("**Reject Recommendation**")
            rej_reason = st.text_input("Rejection Reason (required)", key="cls_rej_reason")
            if st.button("Reject Classification", width="stretch", key="cls_rej_btn"):
                try:
                    reject_classification(did, reviewer_id=user["user_id"], reason=rej_reason, db_path=db_path)
                    show_notification("warning", "Classification recommendation marked as Rejected.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

    history = get_classification_history(did, db_path=db_path)
    if history:
        st.subheader("Classification Decision History")
        hist_df = pd.DataFrame(
            [
                {
                    "Timestamp": h["created_at"],
                    "Action": h.get("event_type") or h.get("action_type") or "-",
                    "Recommended": h["recommended_category"],
                    "Confidence %": h["confidence_score"],
                    "Status": h["review_status"],
                    "Approved": h.get("final_category") or "-",
                    "Actor": h.get("reviewer_username") or h.get("actor_username") or "system",
                    "Reason": h.get("override_reason") or h.get("reason") or "-",
                }
                for h in history
            ]
        )
        render_data_table(hist_df, key="cls_history_table")
