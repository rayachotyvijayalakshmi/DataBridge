"""Module 8 UI: Data Relationship Discovery, Validation & Graph Explorer."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.charts import build_relationship_graph
from app.components.ui_elements import (
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    show_notification,
    status_badge_html,
)
from core.exceptions import DataBridgeError
from engines.relationship_validation import RELATIONSHIP_STATUSES, RELATIONSHIP_TYPES
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.dataset_service import get_data_dictionary
from services.relationship_service import (
    confirm_relationship,
    deactivate_relationship,
    discover_and_stage_relationships,
    get_relationship_history,
    list_relationships,
    propose_relationship,
    reject_relationship,
    revalidate_relationship,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Relationship Validation",
        "Discover candidate parent-child links, validate Referential Integrity independently from Discovery Confidence, and govern active relationships.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    if len(datasets) < 2:
        render_empty_state(
            "At Least Two Datasets Required",
            "Upload related parent and child datasets in Dataset Explorer to discover and validate foreign-key relationships.",
        )
        return

    can_manage = check_ui_permission(user, "manage_relationships")
    can_approve = check_ui_permission(user, "approve_governance")

    t1, t2 = st.columns([2.5, 1.3])
    with t1:
        status_filter = st.selectbox("Filter by Validation Status", options=["All", *RELATIONSHIP_STATUSES], key="rel_status_f")
    with t2:
        st.write("")
        if st.button("Discover Candidate Relationships", type="primary", disabled=not can_manage, width="stretch", key="rel_disc_btn"):
            try:
                staged = discover_and_stage_relationships(actor_user_id=user["user_id"], db_path=db_path)
                show_notification("success", f"Discovered/updated {len(staged)} candidate link(s) as Pending Confirmation.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    all_rels = list_relationships(db_path=db_path)
    rels = [r for r in all_rels if status_filter == "All" or r["validation_status"] == status_filter]

    # KPI Summary
    confirmed_valid = sum(1 for r in all_rels if r["validation_status"] == "Confirmed Valid")
    broken_cnt = sum(1 for r in all_rels if r["validation_status"] == "Broken / Orphans Found")
    pending_cnt = sum(1 for r in all_rels if r["validation_status"] == "Pending Confirmation")

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        render_kpi_card("Total Links", str(len(all_rels)), "Discovered or proposed", "neutral")
    with k2:
        render_kpi_card("Confirmed Valid", str(confirmed_valid), "100% parent integrity", "success" if confirmed_valid > 0 else "muted")
    with k3:
        render_kpi_card("Broken / Orphans Found", str(broken_cnt), "Active links with orphans", "danger" if broken_cnt > 0 else "success")
    with k4:
        render_kpi_card("Pending Confirmation", str(pending_cnt), "Excluded from Stage 4 RI", "warning" if pending_cnt > 0 else "success")

    if all_rels:
        st.plotly_chart(build_relationship_graph(rels or all_rels), width="stretch", key="rel_graph")

    if rels:
        st.subheader("Relationship Metrics (Discovery Confidence & Referential Integrity Separated)")
        rel_df = pd.DataFrame(
            [
                {
                    "ID": r["relationship_id"],
                    "Parent Dataset": f"{r['parent_dataset_name']} (v{r['parent_version']})",
                    "Parent Key": r["parent_column"],
                    "Child Dataset": f"{r['child_dataset_name']} (v{r['child_version']})",
                    "Child FK": r["child_column"],
                    "Type": r["relationship_type"],
                    "Discovery Confidence %": f"{float(r['discovery_confidence_score']):.1f}%",
                    "Referential Integrity %": (
                        f"{float(r['referential_integrity_pct']):.2f}%"
                        if r.get("referential_integrity_pct") is not None
                        else "Not Assessed"
                    ),
                    "Orphan Count": r["orphan_count"],
                    "Dup Parent Keys": r["duplicate_parent_keys"],
                    "Null FK Count": r["null_fk_count"],
                    "Validation Status": r["validation_status"],
                }
                for r in rels
            ]
        )
        render_data_table(rel_df, key="rel_main_tbl")

        # Detail & Governance Panel
        st.subheader("Relationship Governance & Inspection")
        r_map = {int(r["relationship_id"]): r for r in rels}
        sel_rid = st.selectbox(
            "Select Relationship",
            options=list(r_map.keys()),
            format_func=lambda rid: (
                f"#{rid}: {r_map[rid]['parent_dataset_name']}.{r_map[rid]['parent_column']} -> "
                f"{r_map[rid]['child_dataset_name']}.{r_map[rid]['child_column']} [{r_map[rid]['validation_status']}]"
            ),
            key="rel_sel_id",
        )
        cur_r = r_map[int(sel_rid)]

        ri_txt = f"{cur_r['referential_integrity_pct']:.2f}%" if cur_r.get("referential_integrity_pct") is not None else "Not Assessed"
        st.markdown(
            f"**Status:** {status_badge_html(cur_r['validation_status'])} &nbsp; | &nbsp; "
            f"**Discovery Confidence:** `{cur_r['discovery_confidence_score']:.1f}%` &nbsp; | &nbsp; "
            f"**Referential Integrity:** `{ri_txt}` &nbsp; | &nbsp; "
            f"**Orphans:** `{cur_r['orphan_count']}` &nbsp; | &nbsp; **Null FKs:** `{cur_r['null_fk_count']}`",
            unsafe_allow_html=True,
        )
        ev = cur_r.get("evidence", {})
        if ev.get("confidence_vs_ri_explanation"):
            st.caption(ev["confidence_vs_ri_explanation"])
        if ev.get("sample_orphan_keys"):
            st.warning(f"Sample orphan foreign keys: {', '.join(str(k) for k in ev['sample_orphan_keys'][:10])}")

        g1, g2, g3, g4 = st.columns(4)
        with g1:
            if st.button("Revalidate Metrics", disabled=not can_manage, width="stretch", key="rel_reval_btn"):
                try:
                    revalidate_relationship(int(sel_rid), actor_user_id=user["user_id"], db_path=db_path)
                    show_notification("success", "Relationship metrics revalidated.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
        with g2:
            if st.button("Confirm Relationship", type="primary", disabled=not can_approve, width="stretch", key="rel_conf_btn"):
                try:
                    confirm_relationship(int(sel_rid), reviewer_id=user["user_id"], db_path=db_path)
                    show_notification("success", "Relationship confirmed and activated for Referential Integrity checks.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
        with g3:
            rej_r = st.text_input("Reject reason", key="rel_rej_reason", label_visibility="collapsed", placeholder="Reject reason...")
            if st.button("Reject", disabled=not can_approve, width="stretch", key="rel_rej_btn"):
                try:
                    reject_relationship(int(sel_rid), reviewer_id=user["user_id"], reason=rej_r, db_path=db_path)
                    show_notification("warning", "Relationship rejected.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
        with g4:
            deact_r = st.text_input("Deactivate reason", key="rel_deact_reason", label_visibility="collapsed", placeholder="Deactivate reason...")
            if st.button("Deactivate", disabled=not can_approve, width="stretch", key="rel_deact_btn"):
                try:
                    deactivate_relationship(int(sel_rid), reviewer_id=user["user_id"], reason=deact_r, db_path=db_path)
                    show_notification("info", "Relationship deactivated.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

        rel_hist = get_relationship_history(int(sel_rid), db_path=db_path)
        if rel_hist:
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Timestamp": h["created_at"],
                            "Previous": h.get("previous_status") or "-",
                            "New Status": h["new_status"],
                            "Actor": h.get("actor_username") or "system",
                            "Reason": h.get("reason") or "-",
                        }
                        for h in rel_hist
                    ]
                ),
                key="rel_hist_tbl",
            )

    # Manual Single or Composite Key Proposal
    with st.expander("Propose Relationship Manually (Supports Single & Composite Keys)"):
        if not can_manage:
            show_notification("info", f"Role '{user['role']}' cannot propose relationships.")
        else:
            ds_map = {int(d["dataset_id"]): d for d in datasets}
            ds_ids = list(ds_map.keys())
            p_col1, p_col2, p_col3 = st.columns([1.2, 1.2, 1.0])
            p_ds_id = p_col1.selectbox("Parent Dataset", options=ds_ids, index=0, format_func=lambda i: f"{ds_map[i]['logical_name']} (v{ds_map[i]['version_number']})", key="rel_prop_p_ds")
            c_ds_id = p_col2.selectbox("Child Dataset", options=ds_ids, index=1 if len(ds_ids) > 1 else 0, format_func=lambda i: f"{ds_map[i]['logical_name']} (v{ds_map[i]['version_number']})", key="rel_prop_c_ds")
            r_type = p_col3.selectbox("Cardinality Type", options=list(RELATIONSHIP_TYPES), key="rel_prop_type")

            p_cols = [c["column_name"] for c in get_data_dictionary(int(p_ds_id), db_path=db_path)]
            c_cols = [c["column_name"] for c in get_data_dictionary(int(c_ds_id), db_path=db_path)]
            pk_sel = st.multiselect("Parent Key Column(s) (select >1 for composite key in order)", options=p_cols, key="rel_prop_p_cols")
            fk_sel = st.multiselect("Child Foreign Key Column(s) (matching order)", options=c_cols, key="rel_prop_c_cols")

            if st.button("Propose Relationship (Pending Confirmation)", key="rel_prop_btn"):
                try:
                    propose_relationship(
                        parent_dataset_id=int(p_ds_id),
                        parent_column=pk_sel,
                        child_dataset_id=int(c_ds_id),
                        child_column=fk_sel,
                        relationship_type=r_type,
                        actor_user_id=user["user_id"],
                        db_path=db_path,
                    )
                    show_notification("success", "Proposed relationship staged as Pending Confirmation.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
