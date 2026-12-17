"""Module 6 UI: Interactive Data Quality Issue Explorer & Governance Review."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.ui_elements import (
    render_data_table,
    render_empty_state,
    render_page_header,
    resolve_dataset_index,
    show_notification,
    status_badge_html,
)
from core.exceptions import DataBridgeError
from engines.quality import QUALITY_DIMENSIONS, REVIEW_STATUSES, SEVERITY_LEVELS
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.quality_service import (
    get_issue_details_with_records,
    get_issues,
    update_issue_review_status,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Issue Explorer",
        "Inspect detected rule violations, read-only affected source rows, suggested corrections, and governance review history.",
    )
    st.info(
        "Governance Separation Rule: Updating an issue's review status (e.g. Resolved or Accepted Risk) tracks human review "
        "without altering the original file or inflating measured dataset quality scores."
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    ds_opts: dict[int | None, str] = {None: "All Datasets"}
    for d in datasets:
        ds_opts[int(d["dataset_id"])] = f"{d['dataset_code']} - {d['logical_name']} (v{d['version_number']})"

    f1, f2, f3, f4 = st.columns(4)
    with f1:
        default_ds = st.session_state.get("selected_dataset_id")
        opt_keys: list[int | None] = list(ds_opts.keys())
        ds_idx = resolve_dataset_index(opt_keys, default_ds)
        sel_ds_id = st.selectbox("Dataset", options=opt_keys, index=ds_idx, format_func=lambda k: ds_opts[k], key="iss_f_ds")
    with f2:
        sel_dim = st.selectbox("Dimension", options=["All", *QUALITY_DIMENSIONS], key="iss_f_dim")
    with f3:
        sel_sev = st.selectbox("Severity", options=["All", *SEVERITY_LEVELS], key="iss_f_sev")
    with f4:
        sel_status = st.selectbox("Review Status", options=["All", *REVIEW_STATUSES], key="iss_f_status")

    if not datasets:
        render_empty_state(
            "No Datasets Available",
            "Upload a dataset in Dataset Explorer and run a Data Quality assessment to investigate detected issues.",
        )
        return

    issues = get_issues(
        dataset_id=sel_ds_id,
        dimension=None if sel_dim == "All" else sel_dim,
        severity=None if sel_sev == "All" else sel_sev,
        review_status=None if sel_status == "All" else sel_status,
        db_path=db_path,
    )

    if not issues:
        render_empty_state(
            "No Matching Quality Issues",
            "Adjust your filter selections or run Data Quality assessments on uploaded datasets.",
        )
        return

    iss_table = pd.DataFrame(
        [
            {
                "Issue ID": i["issue_id"],
                "Dataset": f"{i['dataset_name']} (v{i['version_number']})",
                "Dimension": i["dimension"],
                "Column": i["column_name"] or "-",
                "Rule": i["rule_id"],
                "Severity": i["severity"],
                "Affected Rows": i["affected_count"],
                "Review Status": i["review_status"],
                "Reviewer": i.get("reviewer_username") or "-",
            }
            for i in issues
        ]
    )
    render_data_table(iss_table, key="iss_list_table")

    st.subheader("Issue Detail Investigation")
    iss_map = {i["issue_id"]: i for i in issues}
    sel_issue_id = st.selectbox(
        "Select Issue ID to inspect records and review history",
        options=list(iss_map.keys()),
        format_func=lambda iid: f"{iid} | {iss_map[iid]['severity']} | {iss_map[iid]['dataset_name']} ({iss_map[iid]['column_name'] or 'Row'})",
        key="iss_detail_sel",
    )

    detail = get_issue_details_with_records(sel_issue_id, limit=30, db_path=db_path)

    c_left, c_right = st.columns([1.4, 1.0])
    with c_left:
        st.markdown(
            f"**Rule:** `{detail['rule_id']}` - {detail.get('rule_name', '')} &nbsp; "
            f"{status_badge_html(detail['severity'])} &nbsp; {status_badge_html(detail['review_status'])}",
            unsafe_allow_html=True,
        )
        st.markdown(f"**Explanation:** {detail['explanation']}")
        st.markdown(f"**Suggested Correction:** {detail.get('suggested_correction') or '-'}")
        if detail.get("reviewer_notes"):
            st.markdown(f"**Latest Reviewer Notes:** {detail['reviewer_notes']}")

        st.markdown(f"**Read-Only Affected Source Rows** (showing up to 30 of {detail['affected_count']})")
        aff_records = detail.get("affected_records", [])
        if aff_records:
            render_data_table(pd.DataFrame(aff_records), key="iss_affected_rows_tbl")
        else:
            st.caption("No individual row sample available.")

    with c_right:
        st.markdown("**Governance Review Action**")
        can_review = check_ui_permission(user, "review_issues")
        if not can_review:
            show_notification("info", f"Role '{user['role']}' has read-only issue inspection access.")
        else:
            next_status = st.selectbox(
                "Update Review Status",
                options=list(REVIEW_STATUSES),
                index=list(REVIEW_STATUSES).index(detail["review_status"]) if detail["review_status"] in REVIEW_STATUSES else 0,
                key="iss_next_status",
            )
            notes = st.text_area(
                "Reviewer Notes",
                value=str(detail.get("reviewer_notes") or ""),
                placeholder="Document root cause, owner follow-up, or accepted-risk rationale...",
                key="iss_rev_notes",
            )
            if st.button("Save Issue Review", type="primary", width="stretch", key="iss_save_rev_btn"):
                try:
                    update_issue_review_status(
                        sel_issue_id,
                        reviewer_id=user["user_id"],
                        new_status=next_status,
                        reviewer_notes=notes,
                        db_path=db_path,
                    )
                    show_notification("success", f"Updated issue {sel_issue_id} status to '{next_status}'.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

        st.markdown("**Audit & Review History**")
        rev_hist = detail.get("review_history", [])
        if not rev_hist:
            st.caption("No governance transitions recorded yet.")
        else:
            hist_df = pd.DataFrame(
                [
                    {
                        "Timestamp": h["reviewed_at"],
                        "From": h.get("previous_status") or "-",
                        "To": h["new_status"],
                        "Reviewer": h.get("reviewer_username") or "system",
                        "Notes": h.get("reviewer_notes") or "-",
                    }
                    for h in rev_hist
                ]
            )
            render_data_table(hist_df, key="iss_hist_table")
