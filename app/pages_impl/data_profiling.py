"""Module 3 UI: Automated Data Profiling & Interactive Data Dictionary."""

from __future__ import annotations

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
from services.dataset_service import (
    get_data_dictionary,
    get_dataset_details,
    update_business_keys,
    update_data_dictionary_column,
)


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Data Profiling & Dictionary",
        "Inspect column statistics, semantic types, duplicate indicators, business keys, and Data Dictionary entries.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    ds = dataset_selector_bar(datasets, key_prefix="prof")
    if ds is None:
        render_empty_state("No Datasets Available", "Upload a dataset in Dataset Explorer to inspect its profile.")
        return

    did = int(ds["dataset_id"])
    cols_meta = get_data_dictionary(did, db_path=db_path)
    details = get_dataset_details(did, db_path=db_path)
    bkeys = json.loads((details or {}).get("business_key_columns_json") or "[]")

    total_missing = sum(int(c.get("missing_count") or 0) for c in cols_meta)
    total_cells = sum(int(c.get("total_count") or 0) for c in cols_meta)
    empty_cols = [c["column_name"] for c in cols_meta if int(c.get("is_empty_column") or 0) == 1]
    const_cols = [c["column_name"] for c in cols_meta if int(c.get("is_constant_column") or 0) == 1]
    high_miss_cols = [c["column_name"] for c in cols_meta if float(c.get("missing_pct") or 0.0) >= 15.0]
    id_suggestions = [c["column_name"] for c in cols_meta if int(c.get("is_potential_id") or 0) == 1]

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        render_kpi_card("Total Rows", f"{int(ds['row_count']):,}", f"{ds['file_extension']} file", "neutral")
    with k2:
        render_kpi_card("Total Columns", str(ds["column_count"]), "Profiled automatically", "neutral")
    with k3:
        miss_pct = (total_missing / total_cells * 100.0) if total_cells > 0 else 0.0
        render_kpi_card("Missing Cells", f"{total_missing:,}", f"{miss_pct:.1f}% of all cells", "warning" if total_missing > 0 else "success")
    with k4:
        render_kpi_card("Attention Columns", str(len(set(empty_cols + const_cols + high_miss_cols))), "Empty / Constant / >=15% Null", "warning" if (empty_cols or const_cols or high_miss_cols) else "success")
    with k5:
        render_kpi_card("Business Keys", ", ".join(bkeys) if bkeys else "Unassigned", f"ID candidates: {', '.join(id_suggestions[:3]) or 'None'}", "neutral")

    if empty_cols or const_cols or high_miss_cols:
        st.warning(
            "Columns requiring attention: "
            + "; ".join(
                [p for p in (
                    f"Empty={empty_cols}" if empty_cols else "",
                    f"Constant={const_cols}" if const_cols else "",
                    f"High Missing (>15%)={high_miss_cols}" if high_miss_cols else "",
                ) if p]
            )
        )

    tab_stats, tab_dict = st.tabs(["Column Profiling Statistics", "Data Dictionary & Business Keys"])

    with tab_stats:
        stats_df = pd.DataFrame(
            [
                {
                    "Column": c["column_name"],
                    "Detected Type": c["detected_dtype"],
                    "Semantic Type": c["semantic_type"],
                    "Total": c["total_count"],
                    "Non-Null": c["non_null_count"],
                    "Missing": c["missing_count"],
                    "Missing %": c["missing_pct"],
                    "Unique": c["unique_count"],
                    "Duplicate Freq": c["duplicate_freq"],
                    "Min": c.get("min_value") or "-",
                    "Max": c.get("max_value") or "-",
                    "Flags": ", ".join(
                        [
                            f
                            for f, cond in (
                                ("Business Key", int(c.get("is_business_key") or 0) == 1),
                                ("ID Candidate", int(c.get("is_potential_id") or 0) == 1),
                                ("Empty", int(c.get("is_empty_column") or 0) == 1),
                                ("Constant", int(c.get("is_constant_column") or 0) == 1),
                            )
                            if cond
                        ]
                    ) or "-",
                }
                for c in cols_meta
            ]
        )
        render_data_table(stats_df, key="prof_stats_table")

    with tab_dict:
        dict_df = pd.DataFrame(
            [
                {
                    "Column": c["column_name"],
                    "Semantic Type": c["semantic_type"],
                    "Required": bool(c.get("is_required")),
                    "Business Key": bool(c.get("is_business_key")),
                    "Missing %": c["missing_pct"],
                    "Unique": c["unique_count"],
                    "Example Format (Masked)": c.get("example_format") or "-",
                    "Business Description": c.get("business_description") or "",
                }
                for c in cols_meta
            ]
        )
        render_data_table(dict_df, key="prof_dict_table")

        can_edit = check_ui_permission(user, "edit_metadata")
        if not can_edit:
            show_notification("info", f"Role '{user['role']}' has read-only access to the Data Dictionary.")
        else:
            st.markdown("---")
            c_left, c_right = st.columns(2)
            with c_left:
                st.markdown("**Edit Data Dictionary Column**")
                col_map = {int(c["column_id"]): c for c in cols_meta}
                sel_cid = st.selectbox(
                    "Select Column",
                    options=list(col_map.keys()),
                    format_func=lambda cid: col_map[cid]["column_name"],
                    key="prof_edit_col_sel",
                )
                target_col = col_map[int(sel_cid)]
                new_desc = st.text_area(
                    "Business Description",
                    value=str(target_col.get("business_description") or ""),
                    key="prof_edit_col_desc",
                )
                new_req = st.checkbox(
                    "Required Field for Completeness Scoring",
                    value=bool(target_col.get("is_required")),
                    key="prof_edit_col_req",
                )
                if st.button("Save Dictionary Entry", type="primary", key="prof_save_dict_btn"):
                    try:
                        update_data_dictionary_column(
                            dataset_id=did,
                            column_id=int(sel_cid),
                            business_description=new_desc,
                            is_required=new_req,
                            updated_by=user["user_id"],
                            db_path=db_path,
                        )
                        show_notification("success", f"Updated Data Dictionary entry for '{target_col['column_name']}'.")
                        st.rerun()
                    except DataBridgeError as exc:
                        show_notification("error", str(exc))

            with c_right:
                st.markdown("**Configure Single or Composite Business Key**")
                all_col_names = [c["column_name"] for c in cols_meta]
                selected_bkeys = st.multiselect(
                    "Business Key Column(s)",
                    options=all_col_names,
                    default=[k for k in bkeys if k in all_col_names],
                    key="prof_bkey_multi",
                )
                if st.button("Update Business Keys", key="prof_save_bkey_btn"):
                    try:
                        update_business_keys(
                            dataset_id=did,
                            key_columns=selected_bkeys,
                            updated_by=user["user_id"],
                            db_path=db_path,
                        )
                        show_notification("success", f"Updated business key columns to {selected_bkeys or ['None']}.")
                        st.rerun()
                    except DataBridgeError as exc:
                        show_notification("error", str(exc))
