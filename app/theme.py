"""Clean enterprise SaaS visual theme and semantic color tokens for DataBridge."""

from __future__ import annotations

import streamlit as st

PRIMARY_ACCENT = "#0F766E"
NAVY_TEXT = "#0F172A"
MUTED_TEXT = "#475569"
BORDER_COLOR = "#E2E8F0"
CANVAS_BG = "#F8FAFC"
CARD_BG = "#FFFFFF"

STATUS_COLORS: dict[str, tuple[str, str]] = {
    "Healthy": ("#15803D", "#DCFCE7"),
    "Ready": ("#15803D", "#DCFCE7"),
    "Ready for Migration": ("#15803D", "#DCFCE7"),
    "Confirmed Valid": ("#15803D", "#DCFCE7"),
    "Confirmed": ("#15803D", "#DCFCE7"),
    "Approved": ("#15803D", "#DCFCE7"),
    "Resolved": ("#15803D", "#DCFCE7"),
    "Completed": ("#15803D", "#DCFCE7"),
    "Passed": ("#15803D", "#DCFCE7"),
    "Active": ("#15803D", "#DCFCE7"),
    "Overridden": ("#0F766E", "#CCFBF1"),
    "Ready with Conditions": ("#B45309", "#FEF3C7"),
    "Needs Attention": ("#B45309", "#FEF3C7"),
    "Needs Remediation": ("#B45309", "#FEF3C7"),
    "Pending Confirmation": ("#B45309", "#FEF3C7"),
    "Pending Review": ("#B45309", "#FEF3C7"),
    "Under Review": ("#B45309", "#FEF3C7"),
    "In Progress": ("#B45309", "#FEF3C7"),
    "Accepted Risk": ("#B45309", "#FEF3C7"),
    "Medium": ("#B45309", "#FEF3C7"),
    "Critical": ("#B91C1C", "#FEE2E2"),
    "High": ("#B91C1C", "#FEE2E2"),
    "Not Ready": ("#B91C1C", "#FEE2E2"),
    "Broken / Orphans Found": ("#B91C1C", "#FEE2E2"),
    "Rejected": ("#B91C1C", "#FEE2E2"),
    "Failed": ("#B91C1C", "#FEE2E2"),
    "Deprecated": ("#B91C1C", "#FEE2E2"),
    "Open": ("#B91C1C", "#FEE2E2"),
    "Not Assessed": ("#475569", "#F1F5F9"),
    "Unknown / Not Assessed": ("#475569", "#F1F5F9"),
    "Cannot Assess": ("#475569", "#F1F5F9"),
    "Cannot Assess - No Records": ("#475569", "#F1F5F9"),
    "Inactive": ("#475569", "#F1F5F9"),
    "Draft": ("#475569", "#F1F5F9"),
    "Not Classified": ("#475569", "#F1F5F9"),
    "Unclassified": ("#475569", "#F1F5F9"),
    "Informational": ("#475569", "#F1F5F9"),
    "Verified": ("#15803D", "#DCFCE7"),
    "Succeeded": ("#15803D", "#DCFCE7"),
    "Acknowledged": ("#B45309", "#FEF3C7"),
    "Skipped - Duplicate": ("#475569", "#F1F5F9"),
    "Low": ("#0F766E", "#F0FDFA"),
    "Approved for Export": ("#15803D", "#DCFCE7"),
    "Exported": ("#0F766E", "#CCFBF1"),
    "Matched": ("#15803D", "#DCFCE7"),
    "Matched with Differences": ("#B45309", "#FEF3C7"),
    "Mismatch": ("#B91C1C", "#FEE2E2"),
    "Valid": ("#15803D", "#DCFCE7"),
    "Valid with Warnings": ("#B45309", "#FEF3C7"),
    "Compatible": ("#15803D", "#DCFCE7"),
    "Transformation Required": ("#B45309", "#FEF3C7"),
    "Incompatible": ("#B91C1C", "#FEE2E2"),
}


def inject_enterprise_css() -> None:
    """Apply clean SaaS styling with generous whitespace and subtle borders."""
    st.markdown(
        f"""
        <style>
        .stApp {{
            background-color: {CANVAS_BG};
            color: {NAVY_TEXT};
        }}
        section[data-testid="stSidebar"] {{
            background-color: #FFFFFF;
            border-right: 1px solid {BORDER_COLOR};
        }}
        .db-page-header {{
            background: {CARD_BG};
            border: 1px solid {BORDER_COLOR};
            border-radius: 10px;
            padding: 18px 22px;
            margin-bottom: 18px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
        }}
        .db-page-title {{
            font-size: 1.45rem;
            font-weight: 700;
            color: {NAVY_TEXT};
            margin: 0;
            letter-spacing: -0.01em;
        }}
        .db-page-subtitle {{
            font-size: 0.92rem;
            color: {MUTED_TEXT};
            margin-top: 4px;
            margin-bottom: 0;
        }}
        .db-kpi-card {{
            background: {CARD_BG};
            border: 1px solid {BORDER_COLOR};
            border-radius: 10px;
            padding: 14px 16px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
            height: 100%;
        }}
        .db-kpi-label {{
            font-size: 0.78rem;
            font-weight: 600;
            color: {MUTED_TEXT};
            text-transform: uppercase;
            letter-spacing: 0.04em;
            margin-bottom: 6px;
        }}
        .db-kpi-value {{
            font-size: 1.65rem;
            font-weight: 700;
            color: {NAVY_TEXT};
            line-height: 1.2;
            margin-bottom: 4px;
        }}
        .db-kpi-sub {{
            font-size: 0.80rem;
            color: {MUTED_TEXT};
        }}
        .db-badge {{
            display: inline-block;
            padding: 2px 10px;
            border-radius: 999px;
            font-size: 0.78rem;
            font-weight: 600;
            line-height: 1.5;
            white-space: nowrap;
        }}
        .db-section-card {{
            background: {CARD_BG};
            border: 1px solid {BORDER_COLOR};
            border-radius: 10px;
            padding: 16px 18px;
            margin-bottom: 14px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
        }}
        .db-empty-state {{
            background: {CARD_BG};
            border: 1px dashed #CBD5E1;
            border-radius: 10px;
            padding: 28px 24px;
            text-align: center;
            margin: 12px 0;
        }}
        .db-blocker-box {{
            background: #FEF2F2;
            border-left: 4px solid #B91C1C;
            border-radius: 6px;
            padding: 10px 14px;
            margin-bottom: 8px;
            color: #7F1D1D;
            font-size: 0.90rem;
        }}
        .db-warning-box {{
            background: #FFFBEB;
            border-left: 4px solid #B45309;
            border-radius: 6px;
            padding: 10px 14px;
            margin-bottom: 8px;
            color: #78350F;
            font-size: 0.90rem;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )
