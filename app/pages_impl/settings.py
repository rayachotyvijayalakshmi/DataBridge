"""Module 11 UI: Platform Settings, Scoring Weights, Rules & RBAC Matrix."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from app.components.ui_elements import (
    render_data_table,
    render_page_header,
    show_notification,
)
from core.exceptions import DataBridgeError
from core.security import ROLE_PERMISSIONS
from engines.metadata_catalogue import TRACKED_DATASET_METADATA_FIELDS
from engines.quality import SEVERITY_LEVELS
from services.auth_service import check_ui_permission, list_users_directory
from services.dashboard_service import get_settings_state, update_scoring_settings
from services.metadata_service import configure_mandatory_metadata_fields
from services.quality_service import configure_rule


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]

    render_page_header(
        "Platform Settings & Governance Config",
        "Configure scoring weights, quality rules, mandatory metadata fields, and inspect RBAC permissions.",
    )

    is_admin = check_ui_permission(user, "manage_settings")
    if not is_admin:
        show_notification(
            "info",
            f"Signed in as '{user['role']}'. Administrative settings are shown read-only; only Admin accounts can modify platform configuration.",
        )

    state = get_settings_state(db_path=db_path)
    weights = state["weights"]
    thresholds = state["thresholds"]

    tab_scoring, tab_rules, tab_meta, tab_rbac = st.tabs(
        ["Scoring Weights & Thresholds", "Quality Rules", "Mandatory Metadata Fields", "RBAC Users & Roles"]
    )

    with tab_scoring:
        with st.form("set_scoring_form"):
            st.markdown("**Dimension Weights (must sum to 1.00; unassessed dimensions renormalize dynamically)**")
            w1, w2, w3, w4, w5 = st.columns(5)
            w_comp = w1.number_input("Completeness", 0.0, 1.0, float(weights.get("completeness", 0.25)), 0.05)
            w_uniq = w2.number_input("Uniqueness", 0.0, 1.0, float(weights.get("uniqueness", 0.20)), 0.05)
            w_val = w3.number_input("Validity", 0.0, 1.0, float(weights.get("validity", 0.20)), 0.05)
            w_cons = w4.number_input("Consistency", 0.0, 1.0, float(weights.get("consistency", 0.15)), 0.05)
            w_ri = w5.number_input("Referential Integrity", 0.0, 1.0, float(weights.get("referential_integrity", 0.20)), 0.05)

            st.markdown("**Readiness Tier & Similarity Thresholds**")
            t1, t2, t3 = st.columns(3)
            t_ready = t1.number_input("Ready Min Score (%)", 50.0, 100.0, float(thresholds.get("ready_min_score", 85.0)), 1.0)
            t_rem = t2.number_input("Remediation Min Score (%)", 10.0, 90.0, float(thresholds.get("remediation_min_score", 60.0)), 1.0)
            t_fuzzy = t3.number_input("Fuzzy Duplicate Cutoff", 0.50, 0.99, float(thresholds.get("fuzzy_similarity_cutoff", 0.85)), 0.01)

            submitted = st.form_submit_button("Save Scoring Configuration", disabled=not is_admin)

        if submitted and is_admin:
            try:
                update_scoring_settings(
                    actor_user_id=user["user_id"],
                    weights={
                        "completeness": w_comp,
                        "uniqueness": w_uniq,
                        "validity": w_val,
                        "consistency": w_cons,
                        "referential_integrity": w_ri,
                    },
                    thresholds={
                        **thresholds,
                        "ready_min_score": t_ready,
                        "remediation_min_score": t_rem,
                        "fuzzy_similarity_cutoff": t_fuzzy,
                    },
                    db_path=db_path,
                )
                show_notification("success", "Updated quality weights and thresholds.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    with tab_rules:
        rules = state["quality_rules"]
        rules_df = pd.DataFrame(
            [
                {
                    "Rule ID": r["rule_id"],
                    "Rule Name": r["rule_name"],
                    "Dimension": r["dimension"],
                    "Type": r["rule_type"],
                    "Severity": r["default_severity"],
                    "Enabled": bool(r["is_enabled"]),
                }
                for r in rules
            ]
        )
        render_data_table(rules_df, key="set_rules_tbl")

        if is_admin and rules:
            r_map = {r["rule_id"]: r for r in rules}
            rc1, rc2, rc3 = st.columns([2, 1, 1])
            sel_rule_id = rc1.selectbox("Rule to Configure", options=list(r_map.keys()), format_func=lambda rid: f"{rid} - {r_map[rid]['rule_name']}", key="set_rule_sel")
            cur_rule = r_map[sel_rule_id]
            new_sev = rc2.selectbox("Severity", options=list(SEVERITY_LEVELS), index=list(SEVERITY_LEVELS).index(cur_rule["default_severity"]), key="set_rule_sev")
            new_en = rc3.checkbox("Enabled", value=bool(cur_rule["is_enabled"]), key="set_rule_en")
            if st.button("Update Quality Rule", key="set_rule_btn"):
                try:
                    configure_rule(
                        sel_rule_id,
                        actor_user_id=user["user_id"],
                        is_enabled=new_en,
                        default_severity=new_sev,
                        db_path=db_path,
                    )
                    show_notification("success", f"Updated rule '{sel_rule_id}'.")
                    st.rerun()
                except DataBridgeError as exc:
                    show_notification("error", str(exc))

    with tab_meta:
        cur_req = state["mandatory_metadata_fields"]
        selected_req = st.multiselect(
            "Mandatory Metadata Fields Required for Governance Approval",
            options=list(TRACKED_DATASET_METADATA_FIELDS),
            default=[f for f in cur_req if f in TRACKED_DATASET_METADATA_FIELDS],
            disabled=not is_admin,
            key="set_meta_req",
        )
        if st.button("Save Mandatory Metadata Fields", disabled=not is_admin, key="set_meta_btn"):
            try:
                configure_mandatory_metadata_fields(selected_req, actor_user_id=user["user_id"], db_path=db_path)
                show_notification("success", "Updated mandatory metadata field configuration.")
                st.rerun()
            except DataBridgeError as exc:
                show_notification("error", str(exc))

    with tab_rbac:
        st.markdown("**Configured RBAC Accounts (Credentials Strictly Excluded)**")
        users_list = list_users_directory(actor_user_id=user["user_id"], db_path=db_path)
        render_data_table(
            pd.DataFrame(
                [
                    {
                        "Username": u["username"],
                        "Full Name": u["full_name"],
                        "Role": u["role"],
                        "Department": u["department"],
                        "Active": bool(u["is_active"]),
                    }
                    for u in users_list
                ]
            ),
            key="set_users_tbl",
        )

        st.markdown("**Role Permission Matrix**")
        render_data_table(
            pd.DataFrame(
                [
                    {
                        "Role": role,
                        "Granted Permissions": ", ".join(sorted(perms)),
                    }
                    for role, perms in ROLE_PERMISSIONS.items()
                ]
            ),
            key="set_roles_tbl",
        )
