"""Clean, consistent Plotly chart builders for DataBridge visualizations."""

from __future__ import annotations

import math
from typing import Any

import plotly.graph_objects as go

from app.theme import MUTED_TEXT, NAVY_TEXT, PRIMARY_ACCENT

DISTRIBUTION_PALETTE: dict[str, str] = {
    "Healthy": "#15803D",
    "Ready": "#15803D",
    "Ready for Migration": "#15803D",
    "Ready with Conditions": "#D97706",
    "Needs Attention": "#D97706",
    "Needs Remediation": "#D97706",
    "Critical": "#B91C1C",
    "Not Ready": "#B91C1C",
    "Not Assessed": "#94A3B8",
    "Cannot Assess": "#94A3B8",
    "Master Data": "#0F766E",
    "Transactional Data": "#2563EB",
    "Reference Data": "#7C3AED",
    "Relational / Mapping Data": "#D97706",
    "Historical / Archival Data": "#64748B",
    "Configuration / Operational Data": "#0891B2",
    "Unclassified": "#CBD5E1",
}


def build_donut_distribution_chart(
    title: str,
    counts: dict[str, int],
    *,
    height: int = 290,
) -> go.Figure:
    """Create a clean horizontal legend donut chart excluding zero-count buckets when non-empty."""
    non_zero = [(k, int(v)) for k, v in counts.items() if int(v) > 0]
    if not non_zero:
        labels = ["No Data"]
        values = [1]
        colors = ["#E2E8F0"]
        hover = "No records yet<extra></extra>"
    else:
        labels = [k for k, _ in non_zero]
        values = [v for _, v in non_zero]
        colors = [DISTRIBUTION_PALETTE.get(k, PRIMARY_ACCENT) for k in labels]
        hover = "%{label}: %{value} dataset(s) (%{percent})<extra></extra>"

    fig = go.Figure(
        data=[
            go.Pie(
                labels=labels,
                values=values,
                hole=0.58,
                marker={"colors": colors, "line": {"color": "#FFFFFF", "width": 2}},
                textinfo="value" if non_zero else "none",
                hovertemplate=hover,
            )
        ]
    )
    fig.update_layout(
        title={"text": title, "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.02},
        height=height,
        margin={"l": 10, "r": 10, "t": 42, "b": 10},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        legend={"orientation": "h", "y": -0.15, "font": {"size": 11, "color": MUTED_TEXT}},
    )
    return fig


def build_quality_dimensions_bar_chart(dimensions: list[dict[str, Any]], *, height: int = 320) -> go.Figure:
    """Bar chart of all 5 dimensions keeping 'Not Assessed' visibly distinct from 0%."""
    names: list[str] = []
    values: list[float] = []
    colors: list[str] = []
    texts: list[str] = []
    hovers: list[str] = []

    for dim in dimensions:
        name = str(dim.get("dimension_name") or dim.get("dimension") or "")
        score = dim.get("score")
        status = str(dim.get("status") or dim.get("assessment_status") or "Not Assessed")
        names.append(name)
        if score is None or status != "Assessed":
            # Render subtle reference stub with clear 'Not Assessed' label (never 0.0% score)
            values.append(4.0)
            colors.append("#CBD5E1")
            texts.append("Not Assessed")
            hovers.append(f"{name}: Not Assessed (excluded from weighted average)<extra></extra>")
        else:
            sc = float(score)
            values.append(sc)
            colors.append("#15803D" if sc >= 85.0 else ("#D97706" if sc >= 60.0 else "#B91C1C"))
            texts.append(f"{sc:.1f}%")
            hovers.append(f"{name}: {sc:.2f}% (weight={dim.get('effective_weight', 0):.2f})<extra></extra>")

    fig = go.Figure(
        data=[
            go.Bar(
                x=values,
                y=names,
                orientation="h",
                marker={"color": colors},
                text=texts,
                textposition="outside",
                hovertemplate=hovers,
            )
        ]
    )
    fig.update_layout(
        title={"text": "Quality Dimension Scores (0-100%)", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        xaxis={"range": [0, 114], "title": "Score (%)", "gridcolor": "#E2E8F0"},
        yaxis={"autorange": "reversed"},
        height=height,
        margin={"l": 10, "r": 30, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_severity_bar_chart(severity_counts: dict[str, int], *, height: int = 280) -> go.Figure:
    order = ["Critical", "High", "Medium", "Low", "Informational"]
    sev_colors = {
        "Critical": "#B91C1C",
        "High": "#DC2626",
        "Medium": "#D97706",
        "Low": "#0F766E",
        "Informational": "#64748B",
    }
    vals = [int(severity_counts.get(s, 0)) for s in order]
    fig = go.Figure(
        data=[
            go.Bar(
                x=order,
                y=vals,
                marker={"color": [sev_colors[s] for s in order]},
                text=vals,
                textposition="outside",
            )
        ]
    )
    fig.update_layout(
        title={"text": "Issues by Severity", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        yaxis={"title": "Issue Count", "gridcolor": "#E2E8F0", "rangemode": "tozero"},
        height=height,
        margin={"l": 10, "r": 10, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_classification_scores_chart(category_scores: dict[str, float], *, height: int = 300) -> go.Figure:
    items = sorted(category_scores.items(), key=lambda kv: kv[1], reverse=True)
    cats = [k for k, _ in items]
    scores = [round(float(v), 2) for _, v in items]
    colors = [PRIMARY_ACCENT if i == 0 else "#94A3B8" for i in range(len(cats))]

    fig = go.Figure(
        data=[
            go.Bar(
                x=scores,
                y=cats,
                orientation="h",
                marker={"color": colors},
                text=[f"{s:.1f}" for s in scores],
                textposition="outside",
            )
        ]
    )
    fig.update_layout(
        title={"text": "6-Category Evidence Score Breakdown", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        xaxis={"title": "Rule Score", "gridcolor": "#E2E8F0"},
        yaxis={"autorange": "reversed"},
        height=height,
        margin={"l": 10, "r": 30, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_relationship_graph(relationships: list[dict[str, Any]], *, height: int = 400) -> go.Figure:
    """Clean, uncrowded network graph separating edge status colors and metric hover details."""
    nodes = sorted(
        {r["parent_dataset_name"] for r in relationships}
        | {r["child_dataset_name"] for r in relationships}
    )
    fig = go.Figure()
    if not nodes:
        fig.update_layout(height=height, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
        return fig

    n = len(nodes)
    pos: dict[str, tuple[float, float]] = {}
    for idx, name in enumerate(nodes):
        angle = (2.0 * math.pi * idx) / n
        pos[name] = (math.cos(angle) * 2.2, math.sin(angle) * 1.5)

    edge_colors = {
        "Confirmed Valid": "#15803D",
        "Broken / Orphans Found": "#B91C1C",
        "Pending Confirmation": "#D97706",
        "Rejected": "#94A3B8",
        "Inactive": "#94A3B8",
    }

    for status, color in edge_colors.items():
        subset = [r for r in relationships if r["validation_status"] == status]
        if not subset:
            continue
        ex: list[float | None] = []
        ey: list[float | None] = []
        mx: list[float] = []
        my: list[float] = []
        hover_texts: list[str] = []
        for r in subset:
            x0, y0 = pos[r["parent_dataset_name"]]
            x1, y1 = pos[r["child_dataset_name"]]
            ex.extend([x0, x1, None])
            ey.extend([y0, y1, None])
            mx.append((x0 + x1) / 2.0)
            my.append((y0 + y1) / 2.0)
            ri_str = (
                f"{r['referential_integrity_pct']:.1f}%"
                if r.get("referential_integrity_pct") is not None
                else "Not Assessed"
            )
            hover_texts.append(
                f"{r['parent_dataset_name']}.{r['parent_column']} -> "
                f"{r['child_dataset_name']}.{r['child_column']}<br>"
                f"Status: {status}<br>"
                f"Discovery Confidence: {r.get('discovery_confidence_score', 0):.1f}%<br>"
                f"Referential Integrity: {ri_str} (Orphans: {r.get('orphan_count', 0)})"
            )
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=ey,
                mode="lines",
                line={"width": 2.2, "color": color},
                name=status,
                hoverinfo="skip",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=mx,
                y=my,
                mode="markers",
                marker={"size": 8, "color": color, "symbol": "diamond"},
                text=hover_texts,
                hovertemplate="%{text}<extra></extra>",
                showlegend=False,
            )
        )

    fig.add_trace(
        go.Scatter(
            x=[pos[name][0] for name in nodes],
            y=[pos[name][1] for name in nodes],
            mode="markers+text",
            marker={"size": 22, "color": NAVY_TEXT, "line": {"width": 2, "color": PRIMARY_ACCENT}},
            text=nodes,
            textposition="top center",
            textfont={"size": 11, "color": NAVY_TEXT},
            name="Datasets",
            hovertemplate="%{text}<extra></extra>",
        )
    )
    fig.update_layout(
        title={"text": "Enterprise Dataset Relationship Topology", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        height=height,
        xaxis={"visible": False, "range": [-3.1, 3.1]},
        yaxis={"visible": False, "range": [-2.2, 2.2]},
        margin={"l": 10, "r": 10, "t": 42, "b": 20},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#FFFFFF",
        legend={"orientation": "h", "y": -0.05},
    )
    return fig


def build_risk_prioritization_chart(risk_rows: list[dict[str, Any]], *, height: int = 340) -> go.Figure:
    """Horizontal bar chart ranking active datasets by documented Risk Score (0-100)."""
    top = list(risk_rows)[:12]
    names = [f"{r['dataset_code']} {r['logical_name']} (v{r['version_number']})" for r in top]
    scores = [float(r["risk_score"]) for r in top]
    cat_colors = {
        "Critical": "#B91C1C",
        "High": "#DC2626",
        "Medium": "#D97706",
        "Low": "#15803D",
    }
    colors = [cat_colors.get(str(r["risk_category"]), "#64748B") for r in top]
    texts = [f"{sc:.1f} ({r['risk_category']})" for sc, r in zip(scores, top)]

    fig = go.Figure(
        data=[
            go.Bar(
                x=scores,
                y=names,
                orientation="h",
                marker={"color": colors},
                text=texts,
                textposition="outside",
                hovertemplate="%{y}<br>Risk Score: %{x:.1f}/100<extra></extra>",
            )
        ]
    )
    fig.update_layout(
        title={"text": "Dataset Governance & Migration Risk Priority (0-100)", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        xaxis={"range": [0, 118], "title": "Risk Score", "gridcolor": "#E2E8F0"},
        yaxis={"autorange": "reversed"},
        height=height,
        margin={"l": 10, "r": 30, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_quality_trend_chart(points: list[dict[str, Any]], title: str, *, height: int = 310) -> go.Figure:
    """Plot persisted quality score progression across dataset versions/runs (never plots None as 0)."""
    x_labels = [p["label"] for p in points]
    series_specs = [
        ("Overall Quality", "overall_quality_score", PRIMARY_ACCENT, 3.0),
        ("Completeness", "completeness_score", "#15803D", 1.8),
        ("Uniqueness", "uniqueness_score", "#2563EB", 1.8),
        ("Validity", "validity_score", "#D97706", 1.8),
        ("Consistency", "consistency_score", "#7C3AED", 1.8),
        ("Referential Integrity", "referential_score", "#DC2626", 1.8),
    ]
    fig = go.Figure()
    for label, field, color, width in series_specs:
        y_vals = [float(p[field]) if p.get(field) is not None else None for p in points]
        if all(v is None for v in y_vals):
            continue
        fig.add_trace(
            go.Scatter(
                x=x_labels,
                y=y_vals,
                mode="lines+markers",
                name=label,
                line={"color": color, "width": width},
                connectgaps=False,
            )
        )
    fig.update_layout(
        title={"text": title, "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        yaxis={"range": [0, 105], "title": "Score (%)", "gridcolor": "#E2E8F0"},
        height=height,
        margin={"l": 10, "r": 10, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#FFFFFF",
        legend={"orientation": "h", "y": -0.22, "font": {"size": 11}},
    )
    return fig


def build_bottleneck_bar_chart(bottlenecks: list[dict[str, Any]], *, height: int = 300) -> go.Figure:
    """Horizontal Pareto bar chart of top migration blockers across datasets."""
    top = list(bottlenecks)[:10]
    labels = [b["bottleneck"] for b in top]
    counts = [int(b["dataset_count"]) for b in top]
    fig = go.Figure(
        data=[
            go.Bar(
                x=counts,
                y=labels,
                orientation="h",
                marker={"color": "#B91C1C"},
                text=counts,
                textposition="outside",
            )
        ]
    )
    fig.update_layout(
        title={"text": "Systemic Migration Blockers (Datasets Affected)", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        xaxis={"title": "Affected Datasets", "gridcolor": "#E2E8F0", "rangemode": "tozero"},
        yaxis={"autorange": "reversed"},
        height=height,
        margin={"l": 10, "r": 25, "t": 40, "b": 30},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


def build_comparative_grouped_chart(comparison_rows: list[dict[str, Any]], *, height: int = 330) -> go.Figure:
    """Compare Data Quality, Metadata Completeness, and Risk Score across active datasets."""
    names = [r["dataset_name"] for r in comparison_rows]
    q_vals = [float(r["quality_score"]) if r.get("quality_score") is not None else 0.0 for r in comparison_rows]
    m_vals = [float(r["metadata_completeness_pct"] or 0.0) for r in comparison_rows]
    rk_vals = [float(r["risk_score"] or 0.0) for r in comparison_rows]

    fig = go.Figure(
        data=[
            go.Bar(name="Quality (%)", x=names, y=q_vals, marker_color=PRIMARY_ACCENT),
            go.Bar(name="Metadata (%)", x=names, y=m_vals, marker_color="#2563EB"),
            go.Bar(name="Risk Score", x=names, y=rk_vals, marker_color="#B91C1C"),
        ]
    )
    fig.update_layout(
        title={"text": "Cross-Dataset Governance Comparison", "font": {"size": 14, "color": NAVY_TEXT}, "x": 0.01},
        barmode="group",
        yaxis={"range": [0, 108], "title": "Score / Percentage", "gridcolor": "#E2E8F0"},
        height=height,
        margin={"l": 10, "r": 10, "t": 40, "b": 40},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="#FFFFFF",
        legend={"orientation": "h", "y": -0.25},
    )
    return fig

