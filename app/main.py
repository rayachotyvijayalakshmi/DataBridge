"""DataBridge - Enterprise Data Quality, Discovery & Migration Readiness Platform (Streamlit App)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

import streamlit as st

# Ensure workspace root is importable when launched via `streamlit run app/main.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.components.ui_elements import show_notification, status_badge_html
from app.pages_impl import (
    advanced_analytics,
    classification,
    data_profiling,
    data_quality,
    dataset_explorer,
    issue_explorer,
    metadata_catalogue,
    migration_readiness,
    migration_workbench,
    operations_health,
    overview,
    relationships,
    reports,
    settings,
)
from app.theme import inject_enterprise_css
from core.config import DATA_DIR, DB_PATH, RAW_UPLOADS_DIR
from core.exceptions import AuthorizationError, ConfigurationError, DataBridgeError
from core.logging_setup import get_logger, safe_user_error_message
from core.security import has_permission
from core.settings import load_runtime_settings
from services.auth_service import authenticate_user, get_user_context, record_logout
from services.demo_workspace_service import (
    DEMO_DB_PATH,
    DEMO_UPLOADS_DIR,
    get_demo_workspace_status,
)
from services.monitoring_service import collect_system_health

_APP_LOGGER = get_logger(__name__)

NAV_PAGES: list[tuple[str, str, Callable[[dict[str, Any]], None]]] = [
    ("Overview Dashboard", "1. Overview Dashboard", overview.render),
    ("Dataset Explorer", "2. Dataset Explorer", dataset_explorer.render),
    ("Data Profiling", "3. Data Profiling", data_profiling.render),
    ("Classification", "4. Classification", classification.render),
    ("Data Quality", "5. Data Quality", data_quality.render),
    ("Issue Explorer", "6. Issue Explorer", issue_explorer.render),
    ("Metadata Catalogue", "7. Metadata Catalogue", metadata_catalogue.render),
    ("Relationships", "8. Relationships", relationships.render),
    ("Migration Readiness", "9. Migration Readiness", migration_readiness.render),
    ("Migration Workbench", "10. Migration Workbench", migration_workbench.render),
    ("Reports", "11. Reports", reports.render),
    ("Advanced Analytics", "12. Advanced Analytics", advanced_analytics.render),
    ("Settings", "13. Settings", settings.render),
    ("Operations & System Health", "14. Operations & System Health", operations_health.render),
]

PAGE_ICONS: dict[str, str] = {
    "Overview Dashboard": "📊",
    "Dataset Explorer": "🗂️",
    "Data Profiling": "🔎",
    "Classification": "🏷️",
    "Data Quality": "✅",
    "Issue Explorer": "🚩",
    "Metadata Catalogue": "📚",
    "Relationships": "🔗",
    "Migration Readiness": "🚀",
    "Migration Workbench": "🛠️",
    "Reports": "📄",
    "Advanced Analytics": "📈",
    "Settings": "⚙️",
    "Operations & System Health": "🩺",
}


def _resolve_active_paths() -> tuple[Path, Path, str]:
    """Resolve active workspace database and upload directory (supports isolated demo and test env)."""
    prod_db = Path(os.environ.get("DATABRIDGE_DB_PATH") or DB_PATH)
    prod_uploads = Path(os.environ.get("DATABRIDGE_UPLOADS_DIR") or RAW_UPLOADS_DIR)
    demo_db = Path(os.environ.get("DATABRIDGE_DEMO_DB_PATH") or DEMO_DB_PATH)
    demo_uploads = Path(os.environ.get("DATABRIDGE_DEMO_UPLOADS_DIR") or DEMO_UPLOADS_DIR)

    mode = st.session_state.get("workspace_mode", "production")
    if mode == "demo" and demo_db.exists():
        return demo_db, demo_uploads, "demo"
    if mode == "demo" and not demo_db.exists():
        st.session_state["workspace_mode"] = "production"
    return prod_db, prod_uploads, "production"


def _render_login(auth_db_path: Path) -> dict[str, Any] | None:
    """Render clean enterprise login form backed by salted PBKDF2 authentication."""
    _, center_col, _ = st.columns([1.1, 1.5, 1.1])
    with center_col:
        st.write("")
        st.write("")
        st.markdown(
            """
            <div class="db-page-header" style="text-align:center;">
                <div class="db-page-title">DataBridge</div>
                <p class="db-page-subtitle">Enterprise Data Quality & Migration Readiness Platform</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        with st.form("db_login_form", clear_on_submit=False):
            st.subheader("Sign In")
            username = st.text_input("Username", key="login_username", placeholder="Enter assigned username")
            password = st.text_input("Password", key="login_password", type="password", placeholder="Enter password")
            submit = st.form_submit_button("Sign In", type="primary", width="stretch")

        if submit:
            try:
                user_ctx = authenticate_user(username, password, db_path=auth_db_path)
                st.session_state["auth_user"] = user_ctx
                st.session_state["_auth_last_active_ts"] = time.time()
                st.session_state["active_page"] = "Overview Dashboard"
                st.session_state["workspace_mode"] = "production"
                return user_ctx
            except (AuthorizationError, ConfigurationError) as exc:
                show_notification("error", str(exc))

        st.caption(
            "Accounts use PBKDF2-HMAC-SHA256 authentication. Contact your DataBridge Administrator for credentials."
        )
    return None


def main() -> None:
    st.set_page_config(
        page_title="DataBridge - Enterprise Data Governance",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    inject_enterprise_css()

    try:
        runtime_cfg = load_runtime_settings(strict_production=False)
    except ConfigurationError as exc:
        show_notification("error", f"Configuration error: {exc}")
        return

    # Optional non-sensitive health-check probe (?healthz=1) for container/orchestrator checks
    if st.query_params.get("healthz") == "1":
        health = collect_system_health(
            db_path=runtime_cfg.db_path,
            uploads_dir=runtime_cfg.uploads_dir,
            backups_dir=runtime_cfg.backups_dir,
            logs_dir=runtime_cfg.logs_dir,
        )
        st.json(
            {
                "overall_status": health["overall_status"],
                "environment": runtime_cfg.environment,
                "checked_at": health["checked_at"],
            }
        )
        return

    prod_db = runtime_cfg.db_path
    user = st.session_state.get("auth_user")

    # Re-validate active user context and enforce inactivity session timeout
    if user is not None:
        now_ts = time.time()
        last_active_ts = st.session_state.get("_auth_last_active_ts")
        max_idle_sec = int(runtime_cfg.session_timeout_minutes) * 60
        if last_active_ts is not None and (now_ts - float(last_active_ts)) > max_idle_sec:
            record_logout(user_id=int(user["user_id"]), username=user["username"], db_path=prod_db)
            for k in (
                "auth_user",
                "_auth_last_active_ts",
                "selected_dataset_id",
                "last_report_payload",
                "mig_last_export_pkg",
                "active_page",
            ):
                st.session_state.pop(k, None)
            user = None
            show_notification("warning", "Your session expired due to inactivity. Please sign in again.")
        else:
            fresh_user = get_user_context(int(user["user_id"]), db_path=prod_db)
            if fresh_user is None:
                st.session_state.pop("auth_user", None)
                st.session_state.pop("_auth_last_active_ts", None)
                user = None
            else:
                st.session_state["auth_user"] = fresh_user
                st.session_state["_auth_last_active_ts"] = now_ts
                user = fresh_user

    login_holder = st.empty()
    if user is None:
        with login_holder.container():
            user = _render_login(prod_db)
        if user is None:
            return
        login_holder.empty()

    active_db, active_uploads, ws_mode = _resolve_active_paths()

    # Sidebar Navigation
    with st.sidebar:
        st.markdown(
            """
            <div style="padding:4px 0 10px 0;border-bottom:1px solid #E2E8F0;margin-bottom:12px;">
                <div style="font-size:1.2rem;font-weight:700;color:#0F172A;">DataBridge</div>
                <div style="font-size:0.78rem;color:#475569;">MDM & Migration Readiness</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        # Workspace Isolation Selector (Production vs Isolated Demo)
        demo_db_file = Path(os.environ.get("DATABRIDGE_DEMO_DB_PATH") or DEMO_DB_PATH)
        demo_status = get_demo_workspace_status(demo_db_file)
        if runtime_cfg.enable_demo_workspace and demo_status["exists"]:
            if ws_mode != st.session_state.get("_synced_workspace_mode"):
                st.session_state["sb_workspace_radio"] = ws_mode
            ws_choice = st.radio(
                "Workspace",
                options=["production", "demo"],
                index=0 if ws_mode == "production" else 1,
                format_func=lambda m: "Production Workspace" if m == "production" else "SnackSphere Demo Workspace",
                key="sb_workspace_radio",
            )
            st.session_state["_synced_workspace_mode"] = ws_choice
            if ws_choice != ws_mode:
                st.session_state["workspace_mode"] = ws_choice
                st.session_state["selected_dataset_id"] = None
                st.rerun()

        page_keys = [k for k, _, _ in NAV_PAGES]
        page_labels = {k: lbl for k, lbl, _ in NAV_PAGES}
        cur_page = st.session_state.get("active_page", "Overview Dashboard")
        if cur_page not in page_keys:
            cur_page = "Overview Dashboard"

        # If a button or caller changed active_page externally, sync the sidebar radio before instantiation
        if cur_page != st.session_state.get("_synced_page"):
            st.session_state["sb_nav_radio"] = cur_page

        chosen_page = st.radio(
            "Navigation",
            options=page_keys,
            index=page_keys.index(cur_page),
            format_func=lambda k: f"{PAGE_ICONS.get(k, '')} {page_labels[k]}",
            label_visibility="collapsed",
            key="sb_nav_radio",
        )
        st.session_state["active_page"] = chosen_page
        st.session_state["_synced_page"] = chosen_page

        st.markdown("---")
        st.markdown(
            f"<div style='font-size:0.86rem;font-weight:600;color:#0F172A;'>{user['full_name']}</div>"
            f"<div style='margin:4px 0 8px 0;'>{status_badge_html(user['role'])}</div>",
            unsafe_allow_html=True,
        )
        if st.button("Sign Out", width="stretch", key="sb_logout_btn"):
            record_logout(user_id=int(user["user_id"]), username=user["username"], db_path=prod_db)
            for k in (
                "auth_user",
                "_auth_last_active_ts",
                "selected_dataset_id",
                "last_report_payload",
                "mig_last_export_pkg",
                "active_page",
            ):
                st.session_state.pop(k, None)
            st.rerun()

    ctx: dict[str, Any] = {
        "user": user,
        "db_path": active_db,
        "uploads_dir": active_uploads,
        "backups_dir": runtime_cfg.backups_dir,
        "logs_dir": runtime_cfg.logs_dir,
        "enable_demo_workspace": runtime_cfg.enable_demo_workspace,
        "workspace_mode": ws_mode,
        "prod_db_path": prod_db,
        "demo_db_path": Path(os.environ.get("DATABRIDGE_DEMO_DB_PATH") or DEMO_DB_PATH),
        "demo_uploads_dir": Path(os.environ.get("DATABRIDGE_DEMO_UPLOADS_DIR") or DEMO_UPLOADS_DIR),
    }
    page_map = {k: fn for k, _, fn in NAV_PAGES}
    try:
        page_map[chosen_page](ctx)
    except DataBridgeError as exc:
        show_notification("error", safe_user_error_message(exc))
    except Exception as exc:
        _APP_LOGGER.exception("Unhandled UI page error in '%s'", chosen_page)
        if has_permission(str(user.get("role", "")), "manage_settings"):
            show_notification("error", f"Operational error in {chosen_page}: {safe_user_error_message(exc, fallback=str(exc))}")
        else:
            show_notification("error", "An unexpected application error occurred. Administrators have logged redacted diagnostics.")


if __name__ == "__main__":
    main()
