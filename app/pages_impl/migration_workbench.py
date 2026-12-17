"""Module 14 UI: Enterprise Migration Planning & Execution Workbench (Stage 9)."""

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
    status_badge_html,
)
from core.exceptions import DataBridgeError
from services.auth_service import check_ui_permission
from services.dashboard_service import get_explorer_dataset_rows
from services.migration_export_service import generate_migration_export_package
from services.migration_workbench_service import (
    approve_batch_for_export,
    approve_mapping,
    create_migration_batch,
    create_target_schema,
    ensure_preset_target_schemas,
    fail_migration_batch,
    get_batch_details,
    get_exception_history,
    get_mapping_with_evaluation,
    get_simulation_details,
    list_batches,
    list_exceptions,
    list_mappings,
    list_simulations,
    list_target_schemas,
    list_transformation_configs,
    preview_transformations,
    reject_mapping,
    run_dry_run_simulation,
    save_mapping,
    save_transformation_config,
    submit_batch_for_review,
    submit_mapping_for_review,
    suggest_mapping_draft,
    update_exception_review,
)


def _arrow_safe_df(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize heterogeneous object columns to string so Streamlit Arrow serialization stays clean."""
    if df.empty:
        return df
    clean = df.copy()
    for col in clean.columns:
        if clean[col].dtype == object:
            non_null = [v for v in clean[col].tolist() if v is not None and not (isinstance(v, float) and pd.isna(v))]
            types_seen = {type(v) for v in non_null}
            if len(types_seen) > 1 or any(isinstance(v, (list, dict, tuple)) for v in non_null):
                clean[col] = clean[col].map(lambda v: None if v is None or (isinstance(v, float) and pd.isna(v)) else str(v))
    return clean


def _render_schema_and_mapping_tab(
    *,
    db_path: Any,
    user: dict[str, Any],
    selected_ds: dict[str, Any],
    can_configure: bool,
    can_approve: bool,
) -> None:
    st.subheader("Target Schema Management")
    schemas = list_target_schemas(db_path=db_path)

    c_seed, c_custom = st.columns([1, 2])
    with c_seed:
        if st.button(
            "Load ERP Preset Schemas",
            key="mig_seed_presets",
            disabled=not can_configure,
        ):
            try:
                schemas = ensure_preset_target_schemas(
                    actor_user_id=int(user["user_id"]),
                    db_path=db_path,
                )
                show_notification("success", "SnackSphere SAP S/4HANA preset target schemas loaded.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    with c_custom:
        with st.expander("Define / Import Custom Target Schema (JSON)", expanded=False):
            with st.form("mig_create_schema_form"):
                sname = st.text_input("Schema Name", placeholder="ERP_Vendor_Master_v1")
                tsys = st.text_input("Target System", value="SAP S/4HANA")
                tent = st.text_input("Target Entity", placeholder="VendorMaster")
                sdesc = st.text_input("Description", placeholder="Target enterprise schema")
                default_fields_json = json.dumps(
                    [
                        {
                            "field_name": "record_id",
                            "data_type": "identifier",
                            "mandatory": True,
                            "is_business_key": True,
                            "max_length": 32,
                            "description": "Primary business key",
                        },
                        {
                            "field_name": "record_name",
                            "data_type": "string",
                            "mandatory": True,
                            "is_business_key": False,
                            "max_length": 120,
                            "description": "Canonical entity name",
                        },
                    ],
                    indent=2,
                )
                fields_raw = st.text_area("Fields Definition JSON", value=default_fields_json, height=180)
                create_btn = st.form_submit_button("Create Target Schema", disabled=not can_configure)
                if create_btn:
                    try:
                        parsed_fields = json.loads(fields_raw)
                        create_target_schema(
                            user_id=int(user["user_id"]),
                            schema_name=sname,
                            target_system=tsys,
                            target_entity=tent,
                            fields=parsed_fields,
                            description=sdesc,
                            db_path=db_path,
                        )
                        show_notification("success", f"Target schema '{sname}' created.")
                        st.rerun()
                    except (ValueError, DataBridgeError) as exc:
                        show_notification("error", str(exc))

    if not schemas:
        render_empty_state(
            "No Target Schemas Registered",
            "Load the SnackSphere ERP preset schemas or create a custom target schema JSON definition.",
        )
        return

    schema_map = {int(s["target_schema_id"]): s for s in schemas}
    schema_ids = list(schema_map.keys())
    chosen_schema_id = st.selectbox(
        "Target Schema",
        options=schema_ids,
        format_func=lambda sid: (
            f"{schema_map[sid]['schema_name']} ({schema_map[sid]['target_system']} · "
            f"{schema_map[sid]['target_entity']} v{schema_map[sid]['version_number']})"
        ),
        key="mig_target_schema_sel",
    )
    active_schema = schema_map[int(chosen_schema_id)]

    with st.expander(f"Inspect Target Schema Fields ({len(active_schema['fields'])} fields)", expanded=False):
        render_data_table(pd.DataFrame(active_schema["fields"]), key="mig_schema_fields_tbl")

    st.divider()
    st.subheader("Source-to-Target Mapping Editor")

    ds_id = int(selected_ds["dataset_id"])
    existing_mappings = list_mappings(source_dataset_id=ds_id, db_path=db_path)

    draft_key = f"mig_draft_rows_{ds_id}_{active_schema['target_schema_id']}"
    editor_key = f"mig_map_editor_{ds_id}_{active_schema['target_schema_id']}"
    if st.button(
        "Auto-Suggest Draft Column Mappings",
        key=f"mig_auto_suggest_{ds_id}_{active_schema['target_schema_id']}",
        disabled=not can_configure,
    ):
        try:
            draft = suggest_mapping_draft(
                dataset_id=ds_id,
                target_schema_id=int(active_schema["target_schema_id"]),
                db_path=db_path,
            )
            st.session_state[draft_key] = draft["suggested_mappings"]
            st.session_state.pop(editor_key, None)
            show_notification("info", "Draft mapping suggestions populated (unapproved until governed review).")
            st.rerun()
        except DataBridgeError as exc:
            show_notification("error", str(exc))

    if draft_key not in st.session_state:
        matching_existing = [
            m for m in existing_mappings if int(m["target_schema_id"]) == int(active_schema["target_schema_id"])
        ]
        if matching_existing:
            st.session_state[draft_key] = matching_existing[0]["mappings"]
        else:
            try:
                draft = suggest_mapping_draft(
                    dataset_id=ds_id,
                    target_schema_id=int(active_schema["target_schema_id"]),
                    db_path=db_path,
                )
                st.session_state[draft_key] = draft["suggested_mappings"]
            except DataBridgeError:
                st.session_state[draft_key] = []

    current_rows = list(st.session_state.get(draft_key, []))
    target_names = [f["field_name"] for f in active_schema["fields"]]

    # Clean JSON/table editor representation
    editable_df = pd.DataFrame(
        current_rows
        if current_rows
        else [
            {
                "source_column": "",
                "target_column": fn,
                "mapping_status": "Optional Mapped",
                "transformation_requirement": "None",
                "business_description": "",
            }
            for fn in target_names[:1]
        ]
    )
    keep_cols = [
        c
        for c in [
            "source_column",
            "target_column",
            "mapping_status",
            "transformation_requirement",
            "business_description",
        ]
        if c in editable_df.columns
    ]
    edited_df = st.data_editor(
        editable_df[keep_cols] if keep_cols else editable_df,
        num_rows="dynamic",
        width="stretch",
        key=f"mig_map_editor_{ds_id}_{active_schema['target_schema_id']}",
    )

    default_keys = [f["field_name"] for f in active_schema["fields"] if f.get("is_business_key")]
    comp_keys = st.multiselect(
        "Composite / Target Business Key Columns",
        options=target_names,
        default=[k for k in default_keys if k in target_names],
        key=f"mig_comp_keys_{ds_id}_{active_schema['target_schema_id']}",
    )
    map_name = st.text_input(
        "Mapping Configuration Name",
        value=f"{selected_ds['logical_name']} -> {active_schema['target_entity']}",
        key=f"mig_map_name_{ds_id}_{active_schema['target_schema_id']}",
    )

    matching_maps = [
        m for m in existing_mappings if int(m["target_schema_id"]) == int(active_schema["target_schema_id"])
    ]
    base_mapping_id = int(matching_maps[0]["mapping_id"]) if matching_maps else None

    if st.button("Save Mapping Version (Draft)", type="primary", disabled=not can_configure):
        try:
            records_to_save = edited_df.fillna("").to_dict(orient="records")
            saved = save_mapping(
                user_id=int(user["user_id"]),
                source_dataset_id=ds_id,
                target_schema_id=int(active_schema["target_schema_id"]),
                mapping_name=map_name,
                mappings=records_to_save,
                composite_key_columns=comp_keys,
                mapping_id=base_mapping_id,
                db_path=db_path,
            )
            st.session_state[draft_key] = saved["mappings"]
            show_notification(
                "success",
                f"Saved mapping '{saved['mapping_name']}' v{saved['version_number']} "
                f"({saved['approval_status']}, completeness {saved['mapping_completeness_pct']}%).",
            )
            st.rerun()
        except DataBridgeError as exc:
            show_notification("error", str(exc))

    if existing_mappings:
        st.divider()
        st.subheader("Registered Mapping Versions & Governance")
        map_lookup = {int(m["mapping_id"]): m for m in existing_mappings}
        sel_map_id = st.selectbox(
            "Inspect Mapping Version",
            options=list(map_lookup.keys()),
            format_func=lambda mid: (
                f"#{mid} {map_lookup[mid]['mapping_name']} v{map_lookup[mid]['version_number']} "
                f"[{map_lookup[mid]['approval_status']}] · {map_lookup[mid]['mapping_completeness_pct']}% complete"
            ),
            key="mig_inspect_mapping_sel",
        )
        details = get_mapping_with_evaluation(int(sel_map_id), db_path=db_path)
        ev = details["evaluation"]

        k1, k2, k3, k4 = st.columns(4)
        with k1:
            render_kpi_card("Status", details["approval_status"], f"Version {details['version_number']}")
        with k2:
            render_kpi_card(
                "Mandatory Completeness",
                f"{ev['mapping_completeness_pct']:.1f}%",
                f"{len(ev['unmapped_mandatory_targets'])} unmapped mandatory",
                tone="success" if not ev["unmapped_mandatory_targets"] else "warning",
            )
        with k3:
            render_kpi_card(
                "Unmapped Sources",
                str(len(ev["unmapped_source_columns"])),
                ", ".join(ev["unmapped_source_columns"][:3]) or "All source columns mapped",
            )
        with k4:
            render_kpi_card(
                "Type Checks",
                f"{len(ev['type_mismatches'])} Flagged",
                "Transformation Required or Incompatible",
                tone="warning" if ev["type_mismatches"] else "success",
            )

        if ev["evaluated_mappings"]:
            render_data_table(pd.DataFrame(ev["evaluated_mappings"]), key="mig_eval_mappings_tbl")
        if ev["unmapped_mandatory_targets"]:
            show_notification(
                "warning",
                f"Unmapped mandatory target columns: {', '.join(ev['unmapped_mandatory_targets'])}",
            )

        g1, g2, g3 = st.columns(3)
        with g1:
            if st.button(
                "Submit for Review",
                disabled=not can_configure or details["approval_status"] != "Draft",
                key=f"mig_submit_map_{sel_map_id}",
            ):
                try:
                    submit_mapping_for_review(user_id=int(user["user_id"]), mapping_id=int(sel_map_id), db_path=db_path)
                    show_notification("success", "Mapping submitted for Data Steward / Admin approval.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
        with g2:
            if st.button(
                "Approve Mapping",
                disabled=not can_approve or details["approval_status"] not in {"Draft", "Pending Review"},
                key=f"mig_approve_map_{sel_map_id}",
            ):
                try:
                    approve_mapping(user_id=int(user["user_id"]), mapping_id=int(sel_map_id), db_path=db_path)
                    show_notification("success", f"Mapping v{details['version_number']} approved.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))
        with g3:
            rej_reason = st.text_input("Rejection Reason", key=f"mig_rej_reason_{sel_map_id}")
            if st.button(
                "Reject Mapping",
                disabled=not can_approve or details["approval_status"] in {"Approved", "Rejected"},
                key=f"mig_reject_map_{sel_map_id}",
            ):
                try:
                    reject_mapping(
                        user_id=int(user["user_id"]),
                        mapping_id=int(sel_map_id),
                        rejection_reason=rej_reason,
                        db_path=db_path,
                    )
                    show_notification("warning", "Mapping rejected with recorded reason.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))


def _render_transformations_tab(
    *,
    db_path: Any,
    user: dict[str, Any],
    selected_ds: dict[str, Any],
    can_configure: bool,
) -> None:
    st.subheader("Transformation Rules Configuration")
    mappings = list_mappings(source_dataset_id=int(selected_ds["dataset_id"]), db_path=db_path)
    if not mappings:
        render_empty_state(
            "No Mappings Available",
            "Create and save a source-to-target mapping first before configuring transformations.",
        )
        return

    map_lookup = {int(m["mapping_id"]): m for m in mappings}
    sel_map_id = st.selectbox(
        "Target Mapping",
        options=list(map_lookup.keys()),
        format_func=lambda mid: f"#{mid} {map_lookup[mid]['mapping_name']} v{map_lookup[mid]['version_number']} [{map_lookup[mid]['approval_status']}]",
        key="mig_tr_map_sel",
    )
    configs = list_transformation_configs(int(sel_map_id), db_path=db_path)
    existing_rules = configs[0]["rules"] if configs else []

    rules_key = f"mig_tr_rules_json_{sel_map_id}"
    if rules_key not in st.session_state:
        st.session_state[rules_key] = json.dumps(existing_rules, indent=2)

    st.caption(
        "Supported types: `trim`, `uppercase`, `lowercase`, `date_convert`, `to_numeric`, "
        "`string_to_number`, `standardize_categorical`, `lookup_replace`, `concatenate`, "
        "`split_column`, `default_value` (requires `authorized: true`), `null_handling`."
    )

    with st.expander("Quick Add Transformation Rule Helper", expanded=False):
        q_col1, q_col2, q_col3 = st.columns(3)
        with q_col1:
            q_type = st.selectbox(
                "Rule Type",
                options=[
                    "trim",
                    "uppercase",
                    "lowercase",
                    "date_convert",
                    "to_numeric",
                    "string_to_number",
                    "standardize_categorical",
                    "lookup_replace",
                    "concatenate",
                    "split_column",
                    "default_value",
                    "null_handling",
                ],
                key="mig_q_tr_type",
            )
        with q_col2:
            q_src = st.text_input("Source Column", key="mig_q_tr_src")
            q_tgt = st.text_input("Target Column", key="mig_q_tr_tgt")
        with q_col3:
            q_param_json = st.text_input(
                "Params JSON",
                value='{"output_format": "%Y-%m-%d"}' if q_type == "date_convert" else "{}",
                key="mig_q_tr_params",
            )
        if st.button("Append Rule to Draft JSON", disabled=not can_configure):
            try:
                cur_list = json.loads(st.session_state[rules_key] or "[]")
                new_rule: dict[str, Any] = {
                    "rule_id": f"TRF_{len(cur_list) + 1:03d}",
                    "transformation_type": q_type,
                    "source_column": q_src.strip(),
                    "target_column": q_tgt.strip() or q_src.strip(),
                    "params": json.loads(q_param_json or "{}"),
                }
                cur_list.append(new_rule)
                st.session_state[rules_key] = json.dumps(cur_list, indent=2)
                st.rerun()
            except ValueError as exc:
                show_notification("error", f"Invalid JSON: {exc}")

    rules_text = st.text_area("Transformation Rules JSON", key=rules_key, height=220)
    cfg_name = st.text_input("Configuration Version Name", value="Standard Cleansing Rules", key="mig_tr_cfg_name")

    c_prev, c_save = st.columns(2)
    with c_prev:
        if st.button("Preview Before & After (Non-Destructive)", key="mig_tr_preview_btn"):
            try:
                parsed = json.loads(rules_text or "[]")
                prev = preview_transformations(
                    dataset_id=int(selected_ds["dataset_id"]),
                    rules=parsed,
                    mapping_id=int(sel_map_id),
                    preview_limit=15,
                    db_path=db_path,
                )
                if prev["preview_rows"]:
                    render_data_table(_arrow_safe_df(pd.DataFrame(prev["preview_rows"])), key="mig_tr_prev_tbl")
                else:
                    show_notification("info", "No preview rows produced (dataset empty or no rules specified).")
                if prev["transformation_errors"]:
                    show_notification("warning", f"{len(prev['transformation_errors'])} transformation error(s) previewed.")
                    render_data_table(_arrow_safe_df(pd.DataFrame(prev["transformation_errors"][:25])), key="mig_tr_prev_errs")
            except (ValueError, DataBridgeError) as exc:
                show_notification("error", str(exc))

    with c_save:
        if st.button("Save Transformation Config Version", type="primary", disabled=not can_configure):
            try:
                parsed = json.loads(rules_text or "[]")
                saved = save_transformation_config(
                    user_id=int(user["user_id"]),
                    mapping_id=int(sel_map_id),
                    config_name=cfg_name,
                    rules=parsed,
                    db_path=db_path,
                )
                show_notification(
                    "success",
                    f"Saved transformation config '{saved['config_name']}' v{saved['version_number']} ({len(saved['rules'])} rules).",
                )
                st.rerun()
            except (ValueError, DataBridgeError) as exc:
                show_notification("error", str(exc))


def _render_simulation_tab(
    *,
    db_path: Any,
    user: dict[str, Any],
    selected_ds: dict[str, Any],
    can_configure: bool,
) -> None:
    st.subheader("Migration Dry-Run Simulation & Reconciliation")
    st.info(
        "Simulation Mode: Dry runs validate mappings, transformations, keys, and control totals "
        "on read-only dataset copies. Original files are never altered and no live ERP writes occur."
    )
    ds_id = int(selected_ds["dataset_id"])
    mappings = list_mappings(source_dataset_id=ds_id, db_path=db_path)
    if not mappings:
        render_empty_state("No Mappings Configured", "Save a mapping in the Schema & Mapping tab first.")
        return

    map_lookup = {int(m["mapping_id"]): m for m in mappings}
    sel_map_id = st.selectbox(
        "Select Mapping for Simulation",
        options=list(map_lookup.keys()),
        format_func=lambda mid: f"#{mid} {map_lookup[mid]['mapping_name']} v{map_lookup[mid]['version_number']} [{map_lookup[mid]['approval_status']}]",
        key="mig_sim_map_sel",
    )
    tcs = list_transformation_configs(int(sel_map_id), db_path=db_path)
    tc_id: int | None = None
    if tcs:
        tc_lookup = {int(t["transform_config_id"]): t for t in tcs}
        tc_id = int(
            st.selectbox(
                "Transformation Config Version",
                options=list(tc_lookup.keys()),
                format_func=lambda tid: f"v{tc_lookup[tid]['version_number']} · {tc_lookup[tid]['config_name']} ({len(tc_lookup[tid]['rules'])} rules)",
                key="mig_sim_tc_sel",
            )
        )

    if st.button("Execute Migration Dry Run", type="primary", disabled=not can_configure):
        try:
            res = run_dry_run_simulation(
                user_id=int(user["user_id"]),
                mapping_id=int(sel_map_id),
                transform_config_id=tc_id,
                db_path=db_path,
            )
            show_notification(
                "success",
                f"Simulation #{res['simulation_id']} completed: {res['valid_count']} Valid, "
                f"{res['warning_count']} Warnings, {res['rejected_count']} Rejected.",
            )
            st.rerun()
        except DataBridgeError as exc:
            show_notification("error", str(exc))

    sims = list_simulations(source_dataset_id=ds_id, db_path=db_path)
    if not sims:
        render_empty_state("No Simulations Recorded", "Execute a dry-run simulation to view validation & reconciliation results.")
        return

    sim_lookup = {int(s["simulation_id"]): s for s in sims}
    sel_sim_id = st.selectbox(
        "Simulation Run History (Immutable Snapshots)",
        options=list(sim_lookup.keys()),
        format_func=lambda sid: (
            f"Sim #{sid} · Mapping v{sim_lookup[sid]['mapping_version']} · "
            f"Valid {sim_lookup[sid]['valid_count']} / Warn {sim_lookup[sid]['warning_count']} / "
            f"Rej {sim_lookup[sid]['rejected_count']} ({sim_lookup[sid]['reconciliation_status']}) · "
            f"{sim_lookup[sid]['executed_at']}"
        ),
        key="mig_sim_hist_sel",
    )
    sim = get_simulation_details(int(sel_sim_id), db_path=db_path)

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        render_kpi_card("Source Records", str(sim["total_source_rows"]), "Input snapshot rows")
    with k2:
        render_kpi_card("Valid", str(sim["valid_count"]), "Clean load-ready rows", tone="success")
    with k3:
        render_kpi_card("Warnings", str(sim["warning_count"]), "Valid with warnings", tone="warning" if sim["warning_count"] else "muted")
    with k4:
        render_kpi_card("Rejected", str(sim["rejected_count"]), f"Dup keys: {sim['duplicate_target_key_count']}", tone="danger" if sim["rejected_count"] else "success")
    with k5:
        pct_txt = f"{sim['validation_success_pct']:.1f}%" if sim["validation_success_pct"] is not None else "N/A"
        render_kpi_card("Validation Pass %", pct_txt, "Output / Total source")

    recon = sim["reconciliation"]
    st.markdown(
        f"**Reconciliation Status:** {status_badge_html(recon.get('status', 'Cannot Assess'))} "
        f"&nbsp;·&nbsp; **Mode:** `Simulation-Only (No Live Target Extract)`",
        unsafe_allow_html=True,
    )
    st.caption(recon.get("notes", ""))

    num_totals = recon.get("numeric_control_totals") or {}
    if num_totals:
        st.markdown("**Numeric Control Totals Comparison**")
        render_data_table(
            pd.DataFrame([{"target_column": col, **vals} for col, vals in num_totals.items()]),
            key="mig_recon_num_tbl",
        )


def _render_exceptions_tab(
    *,
    db_path: Any,
    user: dict[str, Any],
    selected_ds: dict[str, Any],
    can_review_ex: bool,
) -> None:
    st.subheader("Migration Exception Explorer")
    st.info(
        "Governance Integrity Rule: Reviewing or marking an exception as Resolved / Accepted Risk "
        "does NOT change historical simulation counts. Re-run a simulation after fixing source data or mappings."
    )
    sims = list_simulations(source_dataset_id=int(selected_ds["dataset_id"]), db_path=db_path)
    if not sims:
        render_empty_state("No Simulation Runs", "Run a dry-run simulation first to inspect record exceptions.")
        return

    sim_lookup = {int(s["simulation_id"]): s for s in sims}
    sel_sim_id = st.selectbox(
        "Simulation Run",
        options=list(sim_lookup.keys()),
        format_func=lambda sid: f"Sim #{sid} ({sim_lookup[sid]['executed_at']}) · Rejected {sim_lookup[sid]['rejected_count']}",
        key="mig_exc_sim_sel",
    )

    f1, f2, f3 = st.columns(3)
    with f1:
        sev_filter = st.selectbox("Severity", options=["All", "Critical", "High", "Medium", "Low"], key="mig_exc_sev")
    with f2:
        out_filter = st.selectbox("Outcome", options=["All", "Rejected", "Valid with Warnings"], key="mig_exc_out")
    with f3:
        rev_filter = st.selectbox(
            "Review Status",
            options=["All", "Open", "Under Review", "Resolved", "Accepted Risk"],
            key="mig_exc_rev",
        )

    exceptions = list_exceptions(
        simulation_id=int(sel_sim_id),
        severity=None if sev_filter == "All" else sev_filter,
        record_outcome=None if out_filter == "All" else out_filter,
        review_status=None if rev_filter == "All" else rev_filter,
        db_path=db_path,
    )
    if not exceptions:
        render_empty_state("No Matching Exceptions", "No exceptions match the selected filter criteria.")
        return

    ex_df = pd.DataFrame(exceptions)[
        [
            "exception_id",
            "record_reference",
            "failed_rule",
            "severity",
            "record_outcome",
            "review_status",
            "error_description",
            "transformation_involved",
            "reviewer_username",
        ]
    ]
    render_data_table(ex_df, key="mig_exc_tbl")

    st.divider()
    ex_lookup = {int(e["exception_id"]): e for e in exceptions}
    sel_ex_id = st.selectbox(
        "Select Exception to Review",
        options=list(ex_lookup.keys()),
        format_func=lambda eid: f"Ex #{eid} · {ex_lookup[eid]['record_reference']} · {ex_lookup[eid]['failed_rule']} [{ex_lookup[eid]['review_status']}]",
        key="mig_exc_pick",
    )
    selected_ex = ex_lookup[int(sel_ex_id)]

    with st.form("mig_ex_review_form"):
        new_status = st.selectbox(
            "New Review Status",
            options=["Open", "Under Review", "Resolved", "Accepted Risk"],
            index=["Open", "Under Review", "Resolved", "Accepted Risk"].index(selected_ex["review_status"]),
        )
        notes = st.text_area("Reviewer Notes", value=selected_ex.get("reviewer_notes") or "")
        submit_ex = st.form_submit_button("Save Exception Review", disabled=not can_review_ex)
        if submit_ex:
            try:
                update_exception_review(
                    user_id=int(user["user_id"]),
                    exception_id=int(sel_ex_id),
                    review_status=new_status,
                    reviewer_notes=notes,
                    db_path=db_path,
                )
                show_notification("success", f"Exception #{sel_ex_id} updated to '{new_status}'.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    hist = get_exception_history(int(sel_ex_id), db_path=db_path)
    if hist:
        with st.expander("Exception Review Audit History", expanded=False):
            render_data_table(pd.DataFrame(hist), key="mig_exc_hist_tbl")


def _render_batches_and_export_tab(
    *,
    db_path: Any,
    user: dict[str, Any],
    selected_ds: dict[str, Any],
    can_configure: bool,
    can_approve: bool,
) -> None:
    st.subheader("Migration Batch Management & Export Packages")
    sims = list_simulations(source_dataset_id=int(selected_ds["dataset_id"]), db_path=db_path)

    with st.expander("Create Migration Batch from Simulation", expanded=False):
        if not sims:
            st.caption("Run a dry-run simulation first to create a migration batch.")
        else:
            sim_lookup = {int(s["simulation_id"]): s for s in sims}
            chosen_sim = st.selectbox(
                "Source Simulation Snapshot",
                options=list(sim_lookup.keys()),
                format_func=lambda sid: (
                    f"Sim #{sid} · Mapping v{sim_lookup[sid]['mapping_version']} [{sim_lookup[sid]['mapping_approval_status']}] · "
                    f"Valid {sim_lookup[sid]['valid_count']} / Rej {sim_lookup[sid]['rejected_count']}"
                ),
                key="mig_batch_sim_sel",
            )
            b_name = st.text_input(
                "Batch Name",
                value=f"{selected_ds['logical_name']} Export Batch",
                key="mig_batch_name_input",
            )
            if st.button("Create Draft Batch", disabled=not can_configure):
                try:
                    batch = create_migration_batch(
                        user_id=int(user["user_id"]),
                        simulation_id=int(chosen_sim),
                        batch_name=b_name,
                        db_path=db_path,
                    )
                    show_notification("success", f"Created batch '{batch['batch_name']}' ({batch['batch_code']}).")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

    batches = list_batches(db_path=db_path)
    if not batches:
        render_empty_state("No Migration Batches Yet", "Create a batch from a completed dry-run simulation.")
        return

    b_df = pd.DataFrame(batches)[
        [
            "batch_id",
            "batch_code",
            "batch_name",
            "source_dataset_name",
            "source_version",
            "target_entity",
            "mapping_version",
            "mapping_approval_status",
            "execution_status",
            "valid_count",
            "warning_count",
            "rejected_count",
        ]
    ]
    render_data_table(b_df, key="mig_batches_tbl")

    batch_lookup = {int(b["batch_id"]): b for b in batches}
    sel_batch_id = st.selectbox(
        "Manage Selected Batch",
        options=list(batch_lookup.keys()),
        format_func=lambda bid: f"#{bid} {batch_lookup[bid]['batch_name']} [{batch_lookup[bid]['execution_status']}]",
        key="mig_manage_batch_sel",
    )
    details = get_batch_details(int(sel_batch_id), db_path=db_path)
    b = details["batch"]

    a1, a2, a3 = st.columns(3)
    with a1:
        if st.button(
            "Submit Batch for Review",
            disabled=not can_configure or b["execution_status"] != "Draft",
            key=f"mig_submit_batch_{sel_batch_id}",
        ):
            try:
                submit_batch_for_review(user_id=int(user["user_id"]), batch_id=int(sel_batch_id), db_path=db_path)
                show_notification("success", "Batch submitted for export approval.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))
    with a2:
        if st.button(
            "Approve Batch for Export",
            disabled=not can_approve or b["execution_status"] not in {"Draft", "Pending Review"},
            key=f"mig_approve_batch_{sel_batch_id}",
        ):
            try:
                approve_batch_for_export(user_id=int(user["user_id"]), batch_id=int(sel_batch_id), db_path=db_path)
                show_notification("success", "Batch approved for export package generation.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))
    with a3:
        fail_reason = st.text_input("Fail Reason", key=f"mig_fail_batch_reason_{sel_batch_id}")
        if st.button(
            "Mark Batch Failed",
            disabled=not can_approve or b["execution_status"] == "Failed",
            key=f"mig_fail_batch_{sel_batch_id}",
        ):
            try:
                fail_migration_batch(
                    user_id=int(user["user_id"]),
                    batch_id=int(sel_batch_id),
                    reason=fail_reason,
                    db_path=db_path,
                )
                show_notification("warning", "Batch marked Failed.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    st.divider()
    st.subheader("Export Migration Package")
    st.caption(
        "Valid output never includes rejected records. Rejected rows are strictly isolated in a separate exceptions file/sheet."
    )
    e1, e2, e3 = st.columns([1, 1, 2])
    with e1:
        exp_fmt = st.selectbox("Package Format", options=["xlsx", "csv", "json"], key="mig_exp_fmt")
    with e2:
        inc_warn = st.checkbox("Include Separated Warning Records", value=True, key="mig_exp_warn")
    with e3:
        can_export_batch = can_configure and b["execution_status"] in {"Approved for Export", "Exported"}
        if st.button("Generate Export Package", type="primary", disabled=not can_export_batch):
            try:
                pkg = generate_migration_export_package(
                    user_id=int(user["user_id"]),
                    batch_id=int(sel_batch_id),
                    export_format=exp_fmt,
                    include_warnings_in_valid_bundle=inc_warn,
                    db_path=db_path,
                )
                st.session_state["mig_last_export_pkg"] = pkg
                show_notification(
                    "success",
                    f"Export package '{pkg['filename']}' ready (Valid={pkg['valid_records_exported']}, "
                    f"Warnings={pkg['warning_records_exported']}, Rejected Isolated={pkg['rejected_records_exported']}).",
                )
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    last_pkg = st.session_state.get("mig_last_export_pkg")
    if (
        last_pkg
        and can_export_batch
        and int(last_pkg.get("batch_metadata", {}).get("batch_id", -1)) == int(sel_batch_id)
    ):
        st.download_button(
            label=f"Download {last_pkg['filename']}",
            data=last_pkg["file_bytes"],
            file_name=last_pkg["filename"],
            mime=last_pkg["mime_type"],
            key="mig_exp_download_btn",
        )

    if details["history"] or details["exports"]:
        with st.expander("Batch Lifecycle & Export History", expanded=False):
            if details["history"]:
                render_data_table(pd.DataFrame(details["history"]), key="mig_batch_hist_tbl")
            if details["exports"]:
                render_data_table(pd.DataFrame(details["exports"]), key="mig_batch_exp_tbl")


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]
    role = user["role"]

    render_page_header(
        "Migration Planning & Execution Workbench",
        "Map legacy schemas, configure safe transformations, run reproducible dry-run simulations, "
        "manage exceptions, reconcile totals, and export governed migration packages.",
        badge_text="Simulation Mode",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    if not datasets:
        render_empty_state(
            "No Datasets Available",
            "Upload and profile at least one dataset in Dataset Explorer before planning a migration.",
        )
        return

    selected_ds = dataset_selector_bar(datasets, key_prefix="mig_wb")
    if selected_ds is None:
        return

    can_configure = check_ui_permission(user, "configure_migration")
    can_approve = check_ui_permission(user, "approve_governance")
    can_review_ex = check_ui_permission(user, "review_migration_exceptions")

    t1, t2, t3, t4, t5 = st.tabs(
        [
            "1. Schema & Mapping",
            "2. Transformations",
            "3. Dry Run & Reconciliation",
            "4. Exception Explorer",
            "5. Batches & Export",
        ]
    )
    with t1:
        _render_schema_and_mapping_tab(
            db_path=db_path,
            user=user,
            selected_ds=selected_ds,
            can_configure=can_configure,
            can_approve=can_approve,
        )
    with t2:
        _render_transformations_tab(
            db_path=db_path,
            user=user,
            selected_ds=selected_ds,
            can_configure=can_configure,
        )
    with t3:
        _render_simulation_tab(
            db_path=db_path,
            user=user,
            selected_ds=selected_ds,
            can_configure=can_configure,
        )
    with t4:
        _render_exceptions_tab(
            db_path=db_path,
            user=user,
            selected_ds=selected_ds,
            can_review_ex=can_review_ex,
        )
    with t5:
        _render_batches_and_export_tab(
            db_path=db_path,
            user=user,
            selected_ds=selected_ds,
            can_configure=can_configure,
            can_approve=can_approve,
        )
