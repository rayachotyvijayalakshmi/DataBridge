"""Module 13 UI: Operations, System Health, Backup/Restore, Alerts & Automation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.components.ui_elements import (
    format_bytes,
    render_data_table,
    render_kpi_card,
    render_page_header,
    show_notification,
    status_badge_html,
)
from core.exceptions import DataBridgeError
from core.logging_setup import read_recent_error_entries, safe_user_error_message
from services.auth_service import check_ui_permission
from services.backup_service import create_database_backup, list_backups, restore_database_backup
from services.monitoring_service import collect_system_health
from services.operations_service import (
    OPERATIONAL_TASKS,
    list_alerts,
    list_operational_task_history,
    run_operational_task,
    update_alert_status,
)


def _tone_for_health(status: str) -> str:
    if status == "Healthy":
        return "success"
    if status == "Warning":
        return "warning"
    if status == "Critical":
        return "danger"
    return "muted"


def render(ctx: dict[str, Any]) -> None:
    db_path: Path = ctx["db_path"]
    uploads_dir: Path = ctx["uploads_dir"]
    backups_dir: Path = ctx["backups_dir"]
    logs_dir: Path = ctx["logs_dir"]
    user = ctx["user"]
    is_admin = check_ui_permission(user, "manage_settings")

    render_page_header(
        "Operations & System Health",
        "Monitor database integrity, storage availability, verified backups, operational task history, and system alerts.",
    )

    health = collect_system_health(
        db_path=db_path,
        uploads_dir=uploads_dir,
        backups_dir=backups_dir,
        logs_dir=logs_dir,
    )
    overall = health["overall_status"]
    db_m = health["database_metrics"]
    st_m = health["storage_metrics"]
    last_bak = health["last_verified_backup"]

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        render_kpi_card("Overall System Health", overall, f"Checked: {health['checked_at']}", _tone_for_health(overall))
    with k2:
        render_kpi_card(
            "Database Integrity",
            str(db_m.get("integrity_check", "Unknown")).upper(),
            f"FK violations: {db_m.get('foreign_key_violations')} | Tables: {db_m.get('table_count')}",
            "success" if str(db_m.get("integrity_check", "")).lower() == "ok" and db_m.get("foreign_key_violations") == 0 else "danger",
        )
    with k3:
        render_kpi_card(
            "Free Disk Space",
            f"{st_m['free_disk_mb']:,.1f} MB",
            f"Uploads: {format_bytes(st_m['uploads_bytes'])} | Backups: {format_bytes(st_m['backups_bytes'])}",
            _tone_for_health(health["components"][1]["status"]),
        )
    with k4:
        render_kpi_card(
            "Active Alerts",
            str(health["active_alerts_count"]),
            f"Last backup: {last_bak['created_at'] if last_bak else 'None recorded'}",
            "danger" if health["active_alerts_count"] > 0 else ("muted" if last_bak is None else "success"),
        )

    if not is_admin:
        show_notification(
            "info",
            f"Signed in as '{user['role']}'. Monitoring overview is visible read-only; backups, restores, alerts, and logs require Admin authorization.",
        )

    st.write("")
    tab_health, tab_backup, tab_ops = st.tabs(
        ["System Health & Storage", "Backup & Recovery", "Alerts, Automation & Logs"]
    )

    # -------------------------------------------------------------------------
    # TAB 1: SYSTEM HEALTH & STORAGE
    # -------------------------------------------------------------------------
    with tab_health:
        st.subheader("Subsystem Health Checks")
        comp_df = pd.DataFrame(
            [
                {
                    "Subsystem": c["component"],
                    "Status": c["status"],
                    "Details": c["detail"],
                }
                for c in health["components"]
            ]
        )
        render_data_table(comp_df, key="ops_comp_tbl")

        c_left, c_right = st.columns(2)
        with c_left:
            st.markdown("**Runtime Configuration Summary (Secrets Redacted)**")
            st.json(health["config_summary"])
        with c_right:
            st.markdown("**Recent Authentication Activity**")
            auth_events = health.get("recent_auth_events", [])
            if not auth_events:
                st.caption("No recent sign-in or sign-out audit records.")
            else:
                render_data_table(
                    pd.DataFrame(
                        [
                            {
                                "Timestamp": e["created_at"],
                                "User": e.get("username") or "system",
                                "Event": e["action_type"],
                                "Summary": e["summary"],
                            }
                            for e in auth_events
                        ]
                    ),
                    key="ops_auth_tbl",
                )

    # -------------------------------------------------------------------------
    # TAB 2: WAL-SAFE BACKUP & CONFIRMED RESTORE
    # -------------------------------------------------------------------------
    with tab_backup:
        c_b1, c_b2 = st.columns([2.5, 1.2])
        with c_b1:
            bak_notes = st.text_input(
                "Backup Notes (optional)",
                placeholder="e.g., Pre-migration checkpoint or manual archive",
                disabled=not is_admin,
                key="ops_bak_notes",
            )
        with c_b2:
            st.write("")
            if st.button(
                "Create Verified SQLite Backup",
                type="primary",
                disabled=not is_admin,
                width="stretch",
                key="ops_create_bak_btn",
            ):
                try:
                    rec = create_database_backup(
                        actor_user_id=user["user_id"],
                        trigger_type="Manual",
                        notes=bak_notes,
                        db_path=db_path,
                        backups_dir=backups_dir,
                    )
                    show_notification("success", f"Verified backup '{rec['backup_filename']}' created successfully.")
                    st.rerun()
                except Exception as exc:
                    show_notification("error", safe_user_error_message(exc, fallback="Backup creation failed."))

        backups = list_backups(db_path=db_path, limit=50)
        st.subheader(f"Backup History ({len(backups)})")
        if not backups:
            st.caption("No backups recorded yet. Existing backups are never deleted automatically.")
        else:
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "ID": b["backup_id"],
                            "Filename": b["backup_filename"],
                            "Trigger": b["trigger_type"],
                            "Status": b["status"],
                            "Integrity": b["integrity_status"],
                            "Size": format_bytes(b["file_size_bytes"]),
                            "SHA-256 Prefix": str(b["sha256_hash"])[:12] or "-",
                            "On Disk": "Yes" if b.get("file_exists_on_disk") else "Missing",
                            "Created By": b.get("created_by_username") or "system",
                            "Created At": b["created_at"],
                        }
                        for b in backups
                    ]
                ),
                key="ops_bak_tbl",
            )

        verified_existing = [
            b for b in backups if b["integrity_status"] == "Verified" and b.get("file_exists_on_disk")
        ]
        if is_admin and verified_existing:
            with st.expander("Restore Active Database from Verified Backup (Requires Explicit Confirmation)"):
                st.warning(
                    "Restoring overwrites the active database contents with the selected backup after automatically creating a "
                    "Pre-Restore Safety Snapshot and verifying backup integrity + foreign keys."
                )
                b_map = {int(b["backup_id"]): b for b in verified_existing}
                sel_bid = st.selectbox(
                    "Select Verified Backup",
                    options=list(b_map.keys()),
                    format_func=lambda bid: f"#{bid} {b_map[bid]['backup_filename']} ({b_map[bid]['created_at']})",
                    key="ops_restore_sel",
                )
                chosen_bak = b_map[int(sel_bid)]
                expected_phrase = f"RESTORE {chosen_bak['backup_filename']}"
                st.caption(f"Confirmation phrase required: `{expected_phrase}`")
                phrase_input = st.text_input("Type confirmation phrase exactly", key="ops_restore_phrase")
                if st.button("Execute Confirmed Restore", width="stretch", key="ops_restore_btn"):
                    try:
                        res = restore_database_backup(
                            backup_id=int(sel_bid),
                            confirmation_phrase=phrase_input,
                            actor_user_id=user["user_id"],
                            db_path=db_path,
                            backups_dir=backups_dir,
                        )
                        show_notification(
                            "success",
                            f"Database restored from '{res['restored_from']}'. Safety snapshot saved as '{res['safety_snapshot']}'.",
                        )
                        st.rerun()
                    except DataBridgeError as exc:
                        show_notification("error", str(exc))

    # -------------------------------------------------------------------------
    # TAB 3: ALERTS, CONTROLLED AUTOMATION & ADMIN ERROR LOGS
    # -------------------------------------------------------------------------
    with tab_ops:
        st.subheader("System Alerts")
        alerts = list_alerts(db_path=db_path, limit=50)
        if not alerts:
            st.markdown(status_badge_html("Healthy"), unsafe_allow_html=True)
            st.caption("No system alerts recorded.")
        else:
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Alert ID": a["alert_id"],
                            "Category": a["alert_category"],
                            "Severity": a["severity"],
                            "Title": a["title"],
                            "Message": a["message"],
                            "Status": a["status"],
                            "Created At": a["created_at"],
                        }
                        for a in alerts
                    ]
                ),
                key="ops_alerts_tbl",
            )
            active_list = [a for a in alerts if a["status"] == "Active"]
            if is_admin and active_list:
                a_map = {int(a["alert_id"]): a for a in active_list}
                ac1, ac2, ac3 = st.columns([2.2, 1.0, 1.0])
                sel_aid = ac1.selectbox(
                    "Active Alert",
                    options=list(a_map.keys()),
                    format_func=lambda aid: f"#{aid} [{a_map[aid]['severity']}] {a_map[aid]['title']}",
                    key="ops_alert_sel",
                )
                if ac2.button("Acknowledge", width="stretch", key="ops_alert_ack"):
                    update_alert_status(int(sel_aid), new_status="Acknowledged", actor_user_id=user["user_id"], db_path=db_path)
                    st.rerun()
                if ac3.button("Resolve Alert", width="stretch", key="ops_alert_res"):
                    update_alert_status(int(sel_aid), new_status="Resolved", actor_user_id=user["user_id"], db_path=db_path)
                    st.rerun()

        st.markdown("---")
        st.subheader("Controlled Operational Automation")
        tc1, tc2 = st.columns([2.2, 1.2])
        task_choice = tc1.selectbox("Operational Task", options=list(OPERATIONAL_TASKS), key="ops_task_sel")
        tc2.write("")
        if tc2.button("Run Task Manually", disabled=not is_admin, width="stretch", key="ops_run_task_btn"):
            try:
                res = run_operational_task(
                    task_choice,
                    actor_user_id=user["user_id"],
                    trigger_type="Manual",
                    db_path=db_path,
                    uploads_dir=uploads_dir,
                    backups_dir=backups_dir,
                    logs_dir=logs_dir,
                )
                show_notification("success", f"Task '{task_choice}' -> {res['status']}: {res['summary']}")
                st.rerun()
            except Exception as exc:
                show_notification("error", safe_user_error_message(exc, fallback="Operational task failed."))

        task_runs = list_operational_task_history(db_path=db_path, limit=30)
        if task_runs:
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Run ID": t["task_run_id"],
                            "Task": t["task_name"],
                            "Trigger": t["trigger_type"],
                            "Status": t["status"],
                            "Duration (ms)": t["duration_ms"],
                            "Summary": t["summary"],
                            "Started At": t["started_at"],
                        }
                        for t in task_runs
                    ]
                ),
                key="ops_tasks_tbl",
            )

        if is_admin:
            st.markdown("---")
            st.subheader("Recent Application Error Logs (Admin Diagnostics - Secrets Redacted)")
            err_entries = read_recent_error_entries(logs_dir, limit=25)
            if not err_entries:
                st.caption("No application errors recorded in databridge_errors.log.")
            else:
                render_data_table(pd.DataFrame(err_entries), key="ops_err_logs_tbl")
