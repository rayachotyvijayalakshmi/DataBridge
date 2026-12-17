"""Reusable UI components for KPI cards, badges, tables, empty states, and confirmations."""

from __future__ import annotations

import html
from typing import Any, Callable

import pandas as pd
import streamlit as st

from app.theme import PRIMARY_ACCENT, STATUS_COLORS


def status_badge_html(label: str) -> str:
    """Return compact HTML pill badge colored by enterprise governance status."""
    clean = str(label or "Unknown")
    fg, bg = STATUS_COLORS.get(clean, ("#334155", "#F1F5F9"))
    return (
        f'<span class="db-badge" style="color:{fg};background:{bg};">'
        f"{html.escape(clean)}</span>"
    )


def render_page_header(title: str, subtitle: str, badge_text: str | None = None) -> None:
    """Render clean top page banner with title, context subtitle, and optional badge."""
    badge_html = f"&nbsp;&nbsp;{status_badge_html(badge_text)}" if badge_text else ""
    st.markdown(
        f"""
        <div class="db-page-header">
            <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;">
                <div>
                    <div class="db-page-title">{html.escape(title)}{badge_html}</div>
                    <p class="db-page-subtitle">{html.escape(subtitle)}</p>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_kpi_card(
    label: str,
    value: str,
    help_text: str,
    tone: str = "neutral",
) -> None:
    """Render a compact SaaS KPI card with status-aligned top border accent."""
    accent_map = {
        "neutral": PRIMARY_ACCENT,
        "success": "#15803D",
        "warning": "#B45309",
        "danger": "#B91C1C",
        "muted": "#64748B",
    }
    border_top = accent_map.get(tone, PRIMARY_ACCENT)
    st.markdown(
        f"""
        <div class="db-kpi-card" style="border-top: 3px solid {border_top};">
            <div class="db-kpi-label">{html.escape(label)}</div>
            <div class="db-kpi-value">{html.escape(value)}</div>
            <div class="db-kpi-sub">{html.escape(help_text)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_empty_state(title: str, message: str, guidance: str | None = None) -> None:
    """Render structured empty state instead of blank panels or fabricated KPIs."""
    guid_html = (
        f'<p style="color:#475569;font-size:0.86rem;margin-top:8px;">{html.escape(guidance)}</p>'
        if guidance
        else ""
    )
    st.markdown(
        f"""
        <div class="db-empty-state">
            <div style="font-size:1.05rem;font-weight:600;color:#0F172A;">{html.escape(title)}</div>
            <div style="color:#475569;font-size:0.92rem;margin-top:6px;">{html.escape(message)}</div>
            {guid_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def show_notification(level: str, message: str) -> None:
    """Display consistent inline notification banner."""
    if level == "success":
        st.success(message)
    elif level == "warning":
        st.warning(message)
    elif level == "error":
        st.error(message)
    else:
        st.info(message)


def render_confirm_action(
    *,
    state_key: str,
    trigger_label: str,
    prompt_message: str,
    confirm_label: str = "Confirm Action",
    on_confirm: Callable[[], None],
    disabled: bool = False,
) -> None:
    """Two-step confirmation flow protecting sensitive or non-trivial actions."""
    if not st.session_state.get(state_key):
        if st.button(trigger_label, key=f"{state_key}_trigger", disabled=disabled):
            st.session_state[state_key] = True
            st.rerun()
        return

    st.warning(prompt_message)
    c1, c2 = st.columns([1, 1])
    with c1:
        if st.button(confirm_label, key=f"{state_key}_yes", type="primary"):
            st.session_state[state_key] = False
            on_confirm()
            st.rerun()
    with c2:
        if st.button("Cancel", key=f"{state_key}_no"):
            st.session_state[state_key] = False
            st.rerun()


def format_bytes(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "-"
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0:
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def render_data_table(df: pd.DataFrame, *, key: str | None = None, height: int | None = None) -> None:
    """Render clean full-width enterprise DataFrame table without row index noise."""
    kwargs: dict[str, Any] = {"width": "stretch", "hide_index": True}
    if key is not None:
        kwargs["key"] = key
    if height is not None:
        kwargs["height"] = height
    st.dataframe(df, **kwargs)


def resolve_dataset_index(options: list[int | None], selected_value: Any) -> int:
    """Safely resolve a selectbox index from session state without raising TypeError/ValueError on None."""
    if selected_value is None or not options:
        return 0
    try:
        target_id = int(selected_value)
    except (TypeError, ValueError):
        return 0
    return options.index(target_id) if target_id in options else 0


def dataset_selector_bar(
    datasets: list[dict[str, Any]],
    *,
    key_prefix: str,
    label: str = "Active Dataset Version",
) -> dict[str, Any] | None:
    """Shared dataset selector synchronized across DataBridge modules via session state."""
    if not datasets:
        return None
    id_to_ds = {int(d["dataset_id"]): d for d in datasets}
    ids: list[int | None] = list(id_to_ds.keys())
    current_id = st.session_state.get("selected_dataset_id")
    default_idx = resolve_dataset_index(ids, current_id)

    chosen_id = st.selectbox(
        label,
        options=ids,
        index=default_idx,
        format_func=lambda did: (
            f"{id_to_ds[did]['dataset_code']} - {id_to_ds[did]['logical_name']} "
            f"(v{id_to_ds[did]['version_number']}, {id_to_ds[did]['row_count']} rows)"
        ),
        key=f"{key_prefix}_ds_select",
    )
    if chosen_id is None:
        return None
    st.session_state["selected_dataset_id"] = int(chosen_id)
    return id_to_ds[int(chosen_id)]
