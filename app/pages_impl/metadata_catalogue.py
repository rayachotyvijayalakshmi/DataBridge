"""Module 7 UI: Centralized Metadata Catalogue, Governance & Version Comparison."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.ui_elements import (
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    resolve_dataset_index,
    show_notification,
)
from core.exceptions import DataBridgeError
from engines.metadata_catalogue import METADATA_LIFECYCLE_STATUSES, METADATA_SENSITIVITIES
from services.auth_service import check_ui_permission
from services.dataset_service import get_version_history
from services.metadata_service import (
    approve_metadata,
    compare_metadata_versions,
    get_dataset_metadata_bundle,
    get_metadata_history,
    propose_or_update_metadata,
    reject_metadata,
    search_catalogue,
    update_column_catalogue_metadata,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Metadata Catalogue",
        "Govern business ownership, stewardship, lifecycle, inheritance across versions, and column catalogue definitions.",
    )

    # Search & filters
    all_items = search_catalogue(current_only=True, db_path=db_path)
    if not all_items:
        render_empty_state("Catalogue Empty", "Upload a dataset to register its technical and business metadata.")
        return

    f1, f2, f3, f4, f5 = st.columns([1.8, 1.1, 1.1, 1.1, 1.1])
    with f1:
        q = st.text_input("Search dataset, owner, description", key="mc_q").strip()
    with f2:
        domains = ["All"] + sorted({str(m.get("business_domain") or "Unassigned") for m in all_items})
        f_dom = st.selectbox("Domain", options=domains, key="mc_dom")
    with f3:
        owners = ["All"] + sorted({str(m.get("business_owner") or "Unassigned") for m in all_items})
        f_own = st.selectbox("Business Owner", options=owners, key="mc_own")
    with f4:
        f_life = st.selectbox("Lifecycle", options=["All", *METADATA_LIFECYCLE_STATUSES], key="mc_life")
    with f5:
        f_app = st.selectbox("Approval", options=["All", "Draft", "Pending Review", "Approved", "Rejected"], key="mc_app")

    filtered = search_catalogue(
        query=q or None,
        business_domain=None if f_dom == "All" else f_dom,
        business_owner=None if f_own == "All" else f_own,
        lifecycle_status=None if f_life == "All" else f_life,
        approval_status=None if f_app == "All" else f_app,
        current_only=True,
        db_path=db_path,
    )

    cat_df = pd.DataFrame(
        [
            {
                "Dataset": f"{m['dataset_code']} - {m['logical_name']}",
                "Version": f"v{m['version_number']}",
                "Domain": m.get("business_domain") or "",
                "Owner": m.get("business_owner") or "",
                "Steward": m.get("data_steward") or "",
                "Target System": m.get("target_system") or "",
                "Lifecycle": m.get("dataset_status") or "",
                "Approval": m.get("approval_status") or "",
                "Completeness %": m["completeness_report"]["completeness_score"],
            }
            for m in filtered
        ]
    )
    render_data_table(cat_df, key="mc_search_tbl")

    if not filtered:
        st.info("No datasets matched the selected metadata filters.")
        return

    id_map = {int(m["dataset_id"]): m for m in filtered}
    ids: list[int | None] = list(id_map.keys())
    cur = st.session_state.get("selected_dataset_id")
    idx = resolve_dataset_index(ids, cur)
    sel_did = st.selectbox(
        "Inspect Dataset Catalogue",
        options=ids,
        index=idx,
        format_func=lambda did: f"{id_map[did]['dataset_code']} - {id_map[did]['logical_name']} (v{id_map[did]['version_number']})",
        key="mc_sel_ds",
    )
    st.session_state["selected_dataset_id"] = int(sel_did)

    bundle = get_dataset_metadata_bundle(int(sel_did), db_path=db_path)
    meta = bundle["metadata"]
    comp = meta["completeness_report"]
    cls = bundle.get("classification")

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        render_kpi_card("Completeness", f"{comp['completeness_score']:.1f}%", f"{comp['mandatory_populated']}/{comp['mandatory_total']} mandatory", "success" if comp["is_valid_for_approval"] else "warning")
    with k2:
        render_kpi_card("Approval Status", meta["approval_status"], f"Lifecycle: {meta['dataset_status']}", "success" if meta["approval_status"] == "Approved" else ("danger" if meta["approval_status"] == "Rejected" else "warning"))
    with k3:
        cls_label = (cls.get("final_category") or cls.get("recommended_category")) if cls else "Unclassified"
        render_kpi_card("Classification", str(cls_label), (cls or {}).get("review_status", "Not Classified"), "neutral")
    with k4:
        render_kpi_card("Version Tracking", f"v{bundle['dataset']['version_number']}", f"Inherited: {len(meta['inherited_fields'])} | Edited: {len(meta['edited_fields'])}", "neutral")

    if comp["missing_mandatory_fields"]:
        st.warning(f"Missing mandatory fields blocking approval: {', '.join(comp['missing_mandatory_fields'])}")

    tab_ds, tab_cols, tab_diff, tab_hist = st.tabs(
        ["Dataset Metadata & Governance", "Column Catalogue", "Version Comparison", "Audit History"]
    )

    can_edit = check_ui_permission(user, "edit_metadata")
    can_approve = check_ui_permission(user, "approve_governance")

    with tab_ds:
        if meta["inherited_fields"]:
            st.caption(f"Inherited from previous version (editable defaults): `{', '.join(meta['inherited_fields'])}`")
        if meta["edited_fields"]:
            st.caption(f"Explicitly edited on this version: `{', '.join(meta['edited_fields'])}`")

        with st.form("mc_edit_form"):
            c1, c2 = st.columns(2)
            with c1:
                desc = st.text_area("Business Description", value=meta.get("description") or "")
                tech_desc = st.text_area("Technical Description", value=meta.get("technical_description") or "")
                domain = st.text_input("Business Domain", value=meta.get("business_domain") or "")
                subdomain = st.text_input("Subdomain", value=meta.get("subdomain") or "")
                owner = st.text_input("Business Owner", value=meta.get("business_owner") or "")
                tech_owner = st.text_input("Technical Owner", value=meta.get("technical_owner") or "")
            with c2:
                steward = st.text_input("Data Steward", value=meta.get("data_steward") or "")
                source_sys = st.text_input("Source System", value=meta.get("source_system") or "")
                target_sys = st.text_input("Target System", value=meta.get("target_system") or "")
                sens = st.selectbox(
                    "Sensitivity",
                    options=list(METADATA_SENSITIVITIES),
                    index=list(METADATA_SENSITIVITIES).index(meta["sensitivity"]) if meta.get("sensitivity") in METADATA_SENSITIVITIES else 1,
                )
                lifecycle = st.selectbox(
                    "Lifecycle Status",
                    options=list(METADATA_LIFECYCLE_STATUSES),
                    index=list(METADATA_LIFECYCLE_STATUSES).index(meta["dataset_status"]) if meta.get("dataset_status") in METADATA_LIFECYCLE_STATUSES else 0,
                )
                mig_notes = st.text_input("Migration Notes", value=meta.get("migration_notes") or "")

            submit_review = st.checkbox("Submit for Governance Review after saving", value=False)
            saved_btn = st.form_submit_button("Save Metadata", disabled=not can_edit)

        if saved_btn and can_edit:
            try:
                propose_or_update_metadata(
                    int(sel_did),
                    actor_user_id=user["user_id"],
                    updates={
                        "description": desc,
                        "technical_description": tech_desc,
                        "business_domain": domain,
                        "subdomain": subdomain,
                        "business_owner": owner,
                        "technical_owner": tech_owner,
                        "data_steward": steward,
                        "source_system": source_sys,
                        "target_system": target_sys,
                        "sensitivity": sens,
                        "dataset_status": lifecycle,
                        "migration_notes": mig_notes,
                    },
                    submit_for_review=submit_review,
                    db_path=db_path,
                )
                show_notification("success", "Metadata saved successfully.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

        if can_approve:
            st.markdown("---")
            g1, g2 = st.columns([1, 2])
            with g1:
                if st.button("Approve Metadata", type="primary", width="stretch", key="mc_app_btn"):
                    try:
                        approve_metadata(int(sel_did), reviewer_id=user["user_id"], db_path=db_path)
                        show_notification("success", "Metadata approved.")
                        st.rerun()
                    except DataBridgeError as exc:
                        show_notification("error", str(exc))
            with g2:
                rej_col1, rej_col2 = st.columns([2, 1])
                rej_reason = rej_col1.text_input("Rejection Reason", key="mc_rej_reason", label_visibility="collapsed", placeholder="Enter rejection reason...")
                if rej_col2.button("Reject Metadata", width="stretch", key="mc_rej_btn"):
                    try:
                        reject_metadata(int(sel_did), reviewer_id=user["user_id"], reason=rej_reason, db_path=db_path)
                        show_notification("warning", "Metadata marked Rejected.")
                        st.rerun()
                    except DataBridgeError as exc:
                        show_notification("error", str(exc))

    with tab_cols:
        cols = bundle["columns"]
        render_data_table(
            pd.DataFrame(
                [
                    {
                        "Column": c["column_name"],
                        "Business Name": c.get("business_name") or "-",
                        "Physical / Semantic": f"{c['detected_dtype']} / {c['semantic_type']}",
                        "PK": bool(c.get("is_primary_key")),
                        "FK": bool(c.get("is_foreign_key")),
                        "Business Key": bool(c.get("is_business_key")),
                        "Sensitivity": c.get("column_sensitivity") or "Internal",
                        "Validation Notes": c.get("validation_notes") or "-",
                    }
                    for c in cols
                ]
            ),
            key="mc_cols_tbl",
        )
        if can_edit and cols:
            cmap = {int(c["column_id"]): c for c in cols}
            sel_cid = st.selectbox("Column to Edit", options=list(cmap.keys()), format_func=lambda cid: cmap[cid]["column_name"], key="mc_col_sel")
            tc = cmap[int(sel_cid)]
            c_bname = st.text_input("Business Name", value=str(tc.get("business_name") or ""), key="mc_c_bname")
            c_notes = st.text_input("Validation Notes", value=str(tc.get("validation_notes") or ""), key="mc_c_notes")
            c_pk = st.checkbox("Primary Key", value=bool(tc.get("is_primary_key")), key="mc_c_pk")
            c_fk = st.checkbox("Foreign Key", value=bool(tc.get("is_foreign_key")), key="mc_c_fk")
            if st.button("Update Column Catalogue", key="mc_c_save"):
                try:
                    update_column_catalogue_metadata(
                        int(sel_did),
                        int(sel_cid),
                        actor_user_id=user["user_id"],
                        updates={"business_name": c_bname, "validation_notes": c_notes, "is_primary_key": c_pk, "is_foreign_key": c_fk},
                        db_path=db_path,
                    )
                    show_notification("success", f"Updated column metadata for '{tc['column_name']}'.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

    with tab_diff:
        versions = get_version_history(int(bundle["dataset"]["logical_dataset_id"]), db_path=db_path)
        if len(versions) < 2:
            st.info("Only one version exists for this logical dataset; upload a newer version to compare metadata changes.")
        else:
            v_map = {int(v["dataset_id"]): v for v in versions}
            v_ids = list(v_map.keys())
            d1, d2 = st.columns(2)
            v_a = d1.selectbox("Version A", options=v_ids, index=len(v_ids) - 1, format_func=lambda i: f"v{v_map[i]['version_number']} ({v_map[i]['original_filename']})", key="mc_diff_a")
            v_b = d2.selectbox("Version B", options=v_ids, index=0, format_func=lambda i: f"v{v_map[i]['version_number']} ({v_map[i]['original_filename']})", key="mc_diff_b")
            diff = compare_metadata_versions(int(v_a), int(v_b), db_path=db_path)
            if not diff["has_changes"]:
                st.success("No metadata differences between these two versions.")
            else:
                if diff.get("dataset_field_diffs"):
                    render_data_table(pd.DataFrame(diff["dataset_field_diffs"]), key="mc_diff_ds_tbl")
                if diff.get("column_metadata_diffs"):
                    render_data_table(
                        pd.DataFrame(
                            [
                                {
                                    "Column": cd["column"],
                                    "Change": cd["change"],
                                    "Details": str(cd.get("fields") or ""),
                                }
                                for cd in diff["column_metadata_diffs"]
                            ]
                        ),
                        key="mc_diff_cols_tbl",
                    )

    with tab_hist:
        hist = get_metadata_history(int(sel_did), db_path=db_path)
        if hist:
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Timestamp": h["created_at"],
                            "Event": h["event_type"],
                            "Approval": h["approval_status"],
                            "Actor": h.get("actor_username") or "system",
                            "Changed Fields": ", ".join(h["changed_fields"]),
                            "Reason": h.get("reason") or "-",
                        }
                        for h in hist
                    ]
                ),
                key="mc_hist_tbl",
            )
