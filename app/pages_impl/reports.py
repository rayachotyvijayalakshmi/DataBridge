"""Module 10 UI: Enterprise Report Generation & Export (CSV, XLSX, PDF)."""

from __future__ import annotations

from typing import Any

import streamlit as st

from app.components.ui_elements import (
    render_data_table,
    render_empty_state,
    render_page_header,
    resolve_dataset_index,
    show_notification,
)
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.report_service import REPORT_FORMATS, REPORT_TYPES, generate_report_payload


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Reports & Exports",
        "Generate verified CSV, Excel (XLSX), and PDF summaries directly from persisted DataBridge analysis records.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    if not datasets:
        render_empty_state("No Data to Export", "Upload and analyze datasets before exporting governance reports.")
        return

    if not check_ui_permission(user, "export"):
        show_notification("warning", f"Role '{user['role']}' does not have report export permissions.")
        return

    c1, c2, c3 = st.columns([1.6, 1.6, 1.0])
    with c1:
        rep_type = st.selectbox(
            "Report Category",
            options=list(REPORT_TYPES.keys()),
            format_func=lambda k: REPORT_TYPES[k],
            key="rep_type_sel",
        )
    with c2:
        scope_opts: dict[int | None, str] = {None: "All Active Datasets (Portfolio Summary)"}
        for d in datasets:
            scope_opts[int(d["dataset_id"])] = f"{d['dataset_code']} - {d['logical_name']} (v{d['version_number']})"
        scope_keys: list[int | None] = list(scope_opts.keys())
        default_ds = st.session_state.get("selected_dataset_id")
        scope_idx = resolve_dataset_index(scope_keys, default_ds)
        sel_scope = st.selectbox(
            "Dataset Scope",
            options=scope_keys,
            index=scope_idx,
            format_func=lambda k: scope_opts[k],
            key="rep_scope_sel",
        )
    with c3:
        rep_fmt = st.selectbox(
            "Export Format",
            options=list(REPORT_FORMATS),
            format_func=lambda f: f.upper(),
            key="rep_fmt_sel",
        )

    if st.button("Generate Report", type="primary", key="rep_gen_btn"):
        try:
            payload = generate_report_payload(
                report_type=rep_type,
                file_format=rep_fmt,
                actor_user_id=user["user_id"],
                dataset_id=sel_scope,
                db_path=db_path,
            )
            st.session_state["last_report_payload"] = payload
            show_notification("success", f"Generated {payload['title']} ({rep_fmt.upper()}).")
        except DataBridgeError as exc:
            show_notification("error", str(exc))

    payload = st.session_state.get("last_report_payload")
    if payload:
        st.markdown("---")
        m_col, d_col = st.columns([3, 1.2])
        with m_col:
            st.subheader(payload["title"])
            st.json(payload["meta_summary"])
        with d_col:
            st.write("")
            st.download_button(
                label=f"Download {payload['filename']}",
                data=payload["bytes"],
                file_name=payload["filename"],
                mime=payload["mime_type"],
                type="primary",
                width="stretch",
                key="rep_download_btn",
            )

        for sheet_name, df in payload["preview_tables"].items():
            st.markdown(f"**Preview: {sheet_name.replace('_', ' ')}**")
            if df.empty:
                st.caption("No records in this section.")
            else:
                render_data_table(df, key=f"rep_prev_{sheet_name}")
