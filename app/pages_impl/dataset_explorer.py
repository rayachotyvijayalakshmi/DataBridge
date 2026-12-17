"""Module 2 UI: Dataset Explorer & Version-Safe Multi-File Ingestion."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.components.ui_elements import (
    format_bytes,
    render_data_table,
    render_empty_state,
    render_page_header,
    resolve_dataset_index,
    show_notification,
)
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.dataset_service import (
    check_existing_logical_dataset,
    derive_logical_name,
    get_dataset_details,
    ingest_uploaded_bytes,
    inspect_upload,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    uploads_dir = ctx["uploads_dir"]
    user = ctx["user"]

    render_page_header(
        "Dataset Explorer",
        "Upload CSV/XLSX/XLS datasets safely, inspect previews, manage versions, and explore active assets.",
    )

    # --- File Upload & Preview Section ---
    with st.expander("Upload New Dataset or Version (CSV, XLSX, XLS)", expanded=False):
        if not check_ui_permission(user, "upload"):
            show_notification("info", f"Role '{user['role']}' has read-only access and cannot upload datasets.")
        else:
            uploaded_files = st.file_uploader(
                "Select one or more business files",
                type=["csv", "xlsx", "xls"],
                accept_multiple_files=True,
                key="de_multi_uploader",
            )
            if uploaded_files:
                for idx, up_file in enumerate(uploaded_files):
                    raw_bytes = up_file.getvalue()
                    st.markdown(f"**File {idx + 1}: `{up_file.name}`** ({format_bytes(len(raw_bytes))})")
                    if not raw_bytes:
                        show_notification("error", f"File '{up_file.name}' is empty (0 bytes) and cannot be ingested.")
                        continue

                    suffix = Path(up_file.name).suffix.lower()
                    try:
                        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                            tmp.write(raw_bytes)
                            tmp_path = Path(tmp.name)
                        try:
                            initial_preview = inspect_upload(tmp_path, sample_rows=8)
                            selected_sheet: str | None = initial_preview.selected_sheet
                            if initial_preview.sheet_names and len(initial_preview.sheet_names) > 1:
                                selected_sheet = st.selectbox(
                                    f"Select Excel worksheet for {up_file.name}",
                                    options=initial_preview.sheet_names,
                                    key=f"de_sheet_{idx}_{up_file.name}",
                                )
                                if selected_sheet != initial_preview.selected_sheet:
                                    initial_preview = inspect_upload(tmp_path, sheet_name=selected_sheet, sample_rows=8)
                        finally:
                            tmp_path.unlink(missing_ok=True)
                    except DataBridgeError as exc:
                        show_notification("error", f"Validation failed for '{up_file.name}': {exc}")
                        continue

                    c1, c2, c3, c4 = st.columns(4)
                    c1.metric("Extension", initial_preview.file_extension)
                    c2.metric("Rows", f"{initial_preview.row_count:,}")
                    c3.metric("Columns", str(initial_preview.column_count))
                    c4.metric("Sheet", initial_preview.selected_sheet or "N/A")

                    if initial_preview.sample_records:
                        render_data_table(pd.DataFrame(initial_preview.sample_records), key=f"de_prev_{idx}_{up_file.name}")
                    else:
                        st.info("Header-only file (0 data rows). It can still be registered cleanly.")

                    default_lname = derive_logical_name(up_file.name)
                    logical_name = st.text_input(
                        "Logical Dataset Name",
                        value=default_lname,
                        key=f"de_lname_{idx}_{up_file.name}",
                    )
                    existing = check_existing_logical_dataset(logical_name, db_path=db_path)
                    confirm_version = False
                    if existing is not None:
                        st.warning(
                            f"Dataset '{existing['logical_name']}' ({existing['dataset_code']}) already exists with "
                            f"{len(existing['versions'])} version(s). Confirm creating a new immutable version."
                        )
                        confirm_version = st.checkbox(
                            f"Confirm upload as new version (v{len(existing['versions']) + 1}) without overwriting earlier files",
                            key=f"de_ver_{idx}_{up_file.name}",
                        )

                    if st.button(
                        f"Ingest & Profile '{up_file.name}'",
                        type="primary",
                        disabled=bool(existing is not None and not confirm_version),
                        key=f"de_ingest_{idx}_{up_file.name}",
                    ):
                        try:
                            res = ingest_uploaded_bytes(
                                up_file.name,
                                raw_bytes,
                                logical_name=logical_name,
                                sheet_name=selected_sheet,
                                confirm_new_version=confirm_version,
                                is_demo_data=(ctx["workspace_mode"] == "demo"),
                                uploaded_by=user["user_id"],
                                db_path=db_path,
                                uploads_dir=uploads_dir,
                            )
                            st.session_state["selected_dataset_id"] = res.dataset_id
                            show_notification(
                                "success",
                                f"Ingested {res.logical_name} ({res.dataset_code}) v{res.version_number} "
                                f"with {res.profile.row_count} rows.",
                            )
                            st.rerun()
                        except DataBridgeError as exc:
                            show_notification("error", str(exc))
                    st.divider()

    # --- Search & Filters ---
    rows = get_explorer_dataset_rows(db_path=db_path)
    if not rows:
        render_empty_state(
            "No Active Datasets Found",
            "Use the Upload panel above to register your first dataset.",
        )
        return

    f1, f2, f3, f4 = st.columns([2, 1.3, 1.3, 1.4])
    with f1:
        query = st.text_input("Search dataset name, code, or filename", key="de_search").strip().lower()
    with f2:
        cls_opts = ["All"] + sorted({str(r["classification_category"]) for r in rows})
        cls_filter = st.selectbox("Classification", options=cls_opts, key="de_f_cls")
    with f3:
        health_opts = ["All"] + sorted({str(r["health_bucket"]) for r in rows})
        health_filter = st.selectbox("Quality Status", options=health_opts, key="de_f_health")
    with f4:
        mr_opts = ["All"] + sorted({str(r["readiness_outcome"]) for r in rows})
        mr_filter = st.selectbox("Migration Status", options=mr_opts, key="de_f_mr")

    filtered = []
    for r in rows:
        if query and query not in f"{r['logical_name']} {r['dataset_code']} {r['original_filename']}".lower():
            continue
        if cls_filter != "All" and r["classification_category"] != cls_filter:
            continue
        if health_filter != "All" and r["health_bucket"] != health_filter:
            continue
        if mr_filter != "All" and r["readiness_outcome"] != mr_filter:
            continue
        filtered.append(r)

    table_df = pd.DataFrame(
        [
            {
                "Code": r["dataset_code"],
                "Dataset Name": r["logical_name"],
                "Version": f"v{r['version_number']}",
                "File": r["original_filename"],
                "Size": format_bytes(r["file_size_bytes"]),
                "Rows": r["row_count"],
                "Cols": r["column_count"],
                "Classification": r["classification_category"],
                "Quality": f"{r['quality_score']:.1f}%" if r["quality_score"] is not None else "Not Assessed",
                "Migration Readiness": r["readiness_outcome"],
            }
            for r in filtered
        ]
    )
    render_data_table(table_df, key="de_main_table")

    if filtered:
        st.subheader("Inspect Dataset Details & Version History")
        id_map = {int(r["dataset_id"]): r for r in filtered}
        ids: list[int | None] = list(id_map.keys())
        cur = st.session_state.get("selected_dataset_id")
        idx = resolve_dataset_index(ids, cur)
        chosen_id = st.selectbox(
            "Select dataset to inspect",
            options=ids,
            index=idx,
            format_func=lambda did: f"{id_map[did]['dataset_code']} - {id_map[did]['logical_name']} (v{id_map[did]['version_number']})",
            key="de_detail_select",
        )
        st.session_state["selected_dataset_id"] = int(chosen_id)
        details = get_dataset_details(int(chosen_id), db_path=db_path)
        if details:
            nav1, nav2, nav3, nav4 = st.columns(4)
            if nav1.button("Open Profiling", key="de_go_prof", width="stretch"):
                st.session_state["active_page"] = "Data Profiling"
                st.rerun()
            if nav2.button("Open Quality", key="de_go_qual", width="stretch"):
                st.session_state["active_page"] = "Data Quality"
                st.rerun()
            if nav3.button("Open Metadata", key="de_go_meta", width="stretch"):
                st.session_state["active_page"] = "Metadata Catalogue"
                st.rerun()
            if nav4.button("Open Readiness", key="de_go_mr", width="stretch"):
                st.session_state["active_page"] = "Migration Readiness"
                st.rerun()

            st.caption(
                f"Stored immutably as `{Path(details['stored_filepath']).name}` | "
                f"SHA-256: `{details['file_hash_sha256'][:16]}...` | Uploaded: `{details['uploaded_at']}`"
            )
            versions_df = pd.DataFrame(
                [
                    {
                        "Version": f"v{v['version_number']}",
                        "Current": "Yes" if int(v["is_current"]) == 1 else "Historical",
                        "Original Filename": v["original_filename"],
                        "Rows": v["row_count"],
                        "Columns": v["column_count"],
                        "SHA-256 Prefix": str(v["file_hash_sha256"])[:12],
                        "Uploaded At": v["uploaded_at"],
                    }
                    for v in details["versions"]
                ]
            )
            render_data_table(versions_df, key="de_versions_table")
