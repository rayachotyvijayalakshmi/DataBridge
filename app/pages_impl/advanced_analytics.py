"""Module 12 UI: Stage 7 Advanced Analytics & Intelligent Data Insights."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import streamlit as st

from app.components.charts import (
    build_bottleneck_bar_chart,
    build_comparative_grouped_chart,
    build_quality_trend_chart,
    build_risk_prioritization_chart,
)
from app.components.ui_elements import (
    dataset_selector_bar,
    render_data_table,
    render_empty_state,
    render_kpi_card,
    render_page_header,
    show_notification,
    status_badge_html,
)
from engines.analytics import RISK_FORMULA_DOC
from services.analytics_service import (
    get_comparative_analytics,
    get_dataset_anomaly_insights,
    get_duplicate_analysis,
    get_migration_analytics,
    get_quality_trends,
    get_relationship_impact,
    get_risk_prioritization,
)
from services.dashboard_service import get_explorer_dataset_rows


def render(ctx: dict[str, Any]) -> None:
    db_path = ctx["db_path"]
    user = ctx["user"]
    uid = int(user["user_id"])

    render_page_header(
        "Advanced Analytics & Insights",
        "Version trends, migration bottlenecks, statistical anomaly insights, deep duplicate clustering, relationship impact, and risk prioritization.",
    )

    datasets = get_explorer_dataset_rows(db_path=db_path)
    if not datasets:
        render_empty_state(
            "No Datasets Available for Analytics",
            "Upload and assess datasets (or initialize the isolated SnackSphere Demo Workspace) to unlock historical trends, anomaly detection, and risk prioritization.",
        )
        return

    # Executive Top Summary KPIs across Stage 7 engines
    risk_rows = get_risk_prioritization(actor_user_id=uid, db_path=db_path)
    mig_an = get_migration_analytics(actor_user_id=uid, db_path=db_path)
    trends = get_quality_trends(actor_user_id=uid, db_path=db_path)
    rel_imp = get_relationship_impact(actor_user_id=uid, db_path=db_path)

    crit_high_risk = sum(1 for r in risk_rows if r["risk_category"] in ("Critical", "High"))
    top_risk = risk_rows[0] if risk_rows else None

    k1, k2, k3, k4, k5 = st.columns(5)
    with k1:
        render_kpi_card(
            "High / Critical Risk",
            str(crit_high_risk),
            f"Of {len(risk_rows)} active dataset(s)",
            "danger" if crit_high_risk > 0 else "success",
        )
    with k2:
        render_kpi_card(
            "Highest Risk Dataset",
            f"{top_risk['risk_score']:.1f}" if top_risk else "-",
            top_risk["logical_name"] if top_risk else "None",
            "danger" if top_risk and top_risk["risk_category"] in ("Critical", "High") else "neutral",
        )
    with k3:
        render_kpi_card(
            "Version Comparisons",
            str(len(trends["comparisons"])),
            f"{trends['improved_transitions']} improved / {trends['regressed_transitions']} regressed",
            "success" if trends["improved_transitions"] > trends["regressed_transitions"] else "neutral",
        )
    with k4:
        render_kpi_card(
            "Migration Blockers",
            str(len(mig_an["bottlenecks"])),
            f"{mig_an['recommendations_summary']['by_status'].get('Open', 0)} open recommendations",
            "warning" if mig_an["bottlenecks"] else "success",
        )
    with k5:
        render_kpi_card(
            "Active Orphan Rows",
            str(rel_imp["total_active_orphans"]),
            f"Across {rel_imp['broken_confirmed_count']} broken confirmed link(s)",
            "danger" if rel_imp["total_active_orphans"] > 0 else "success",
        )

    st.write("")

    tab_risk, tab_trends, tab_mig, tab_anom, tab_dup, tab_rel = st.tabs(
        [
            "Risk & Portfolio Compare",
            "Quality Trends",
            "Migration Bottlenecks",
            "Anomaly Insights",
            "Duplicate Analysis",
            "Relationship Impact",
        ]
    )

    # -------------------------------------------------------------------------
    # TAB 1: RISK PRIORITIZATION & COMPARATIVE PORTFOLIO
    # -------------------------------------------------------------------------
    with tab_risk:
        st.caption(f"Documented Risk Formula: {RISK_FORMULA_DOC}")
        comp_data = get_comparative_analytics(actor_user_id=uid, db_path=db_path)

        c1, c2 = st.columns(2)
        with c1:
            st.plotly_chart(build_risk_prioritization_chart(risk_rows), width="stretch", key="aa_risk_chart")
        with c2:
            st.plotly_chart(
                build_comparative_grouped_chart(comp_data["dataset_comparison"]),
                width="stretch",
                key="aa_comp_chart",
            )

        st.subheader("Prioritized Dataset Risk Queue")
        risk_df = pd.DataFrame(
            [
                {
                    "Code": r["dataset_code"],
                    "Dataset": f"{r['logical_name']} (v{r['version_number']})",
                    "Risk Score": r["risk_score"],
                    "Risk Category": r["risk_category"],
                    "Assessment Coverage": r["assessment_coverage"],
                    "Contributing Factors": "; ".join(r["contributing_factors"]) or "None",
                    "Recommended Next Action": r["recommended_next_action"],
                }
                for r in risk_rows
            ]
        )
        render_data_table(risk_df, key="aa_risk_tbl")

        st.subheader("Cross-Dataset Dimension & Governance Matrix")
        mat_df = pd.DataFrame(
            [
                {
                    "Dataset": f"{m['dataset_code']} {m['dataset_name']} ({m['version']})",
                    "Classification": m["classification"],
                    "Quality %": m["quality_score"] if m["quality_score"] is not None else "Not Assessed",
                    "Comp %": m["completeness_score"] if m["completeness_score"] is not None else "-",
                    "Uniq %": m["uniqueness_score"] if m["uniqueness_score"] is not None else "-",
                    "Valid %": m["validity_score"] if m["validity_score"] is not None else "-",
                    "Cons %": m["consistency_score"] if m["consistency_score"] is not None else "-",
                    "RI %": m["referential_score"] if m["referential_score"] is not None else "Not Assessed",
                    "Metadata %": m["metadata_completeness_pct"],
                    "Readiness": m["readiness_outcome"],
                    "Relationships": m["relationship_health"],
                }
                for m in comp_data["dataset_comparison"]
            ]
        )
        render_data_table(mat_df, key="aa_matrix_tbl")

    # -------------------------------------------------------------------------
    # TAB 2: DATA QUALITY TREND ANALYTICS
    # -------------------------------------------------------------------------
    with tab_trends:
        if not trends["timelines"]:
            render_empty_state(
                "No Quality Assessments Found",
                "Run Data Quality assessments across datasets to populate version trends.",
            )
        else:
            t_map = {int(lid): t for lid, t in trends["timelines"].items()}
            sel_lid = st.selectbox(
                "Select Logical Dataset Timeline",
                options=list(t_map.keys()),
                format_func=lambda lid: f"{t_map[lid]['dataset_code']} - {t_map[lid]['logical_name']} ({len(t_map[lid]['points'])} assessment(s))",
                key="aa_trend_lid",
            )
            chosen_tl = t_map[int(sel_lid)]
            st.plotly_chart(
                build_quality_trend_chart(chosen_tl["points"], f"Quality Progression: {chosen_tl['logical_name']}"),
                width="stretch",
                key="aa_trend_chart",
            )

            lid_comps = [c for c in trends["comparisons"] if int(c["logical_dataset_id"]) == int(sel_lid)]
            if not lid_comps:
                render_empty_state(
                    "Insufficient Historical Assessments for Delta Comparison",
                    "At least two quality assessments (across versions or repeated evaluations) are required to compare improvements or regressions. Historical scores are never fabricated.",
                )
            else:
                st.subheader("Version-Over-Version & Rule Impact Breakdown")
                comp_df = pd.DataFrame(
                    [
                        {
                            "From": f"v{c['previous_version']} (#{c['previous_assessment_id']})",
                            "To": f"v{c['current_version']} (#{c['current_assessment_id']})",
                            "Prev Score": c["previous_score"],
                            "Curr Score": c["current_score"],
                            "Delta": c["overall_delta"],
                            "Direction": c["direction"],
                            "Issues Delta": c["issues_delta"],
                            "Contributing Rules": len(c["contributing_rules"]),
                        }
                        for c in lid_comps
                    ]
                )
                render_data_table(comp_df, key="aa_trend_comp_tbl")

                latest_c = lid_comps[-1]
                if latest_c["contributing_rules"]:
                    st.markdown(
                        f"**Contributing Rules (v{latest_c['previous_version']} -> v{latest_c['current_version']})**"
                    )
                    render_data_table(
                        pd.DataFrame(
                            [
                                {
                                    "Rule ID": cr["rule_id"],
                                    "Rule Name": cr["rule_name"],
                                    "Dimension": cr["dimension"],
                                    "Status Change": f"{cr['previous_status']} -> {cr['current_status']}",
                                    "Affected Rows Delta": cr["rows_delta"],
                                    "Impact": cr["impact"],
                                }
                                for cr in latest_c["contributing_rules"]
                            ]
                        ),
                        key="aa_trend_rules_tbl",
                    )

    # -------------------------------------------------------------------------
    # TAB 3: MIGRATION ANALYTICS & BOTTLENECKS
    # -------------------------------------------------------------------------
    with tab_mig:
        b1, b2 = st.columns([1.2, 1.0])
        with b1:
            if mig_an["bottlenecks"]:
                st.plotly_chart(build_bottleneck_bar_chart(mig_an["bottlenecks"]), width="stretch", key="aa_mig_bneck_chart")
            else:
                show_notification("success", "No systemic migration blockers active across assessed datasets.")
        with b2:
            st.markdown("**Outstanding Recommendation Backlog**")
            rec_s = mig_an["recommendations_summary"]
            r_df = pd.DataFrame(
                [
                    {"Status": k, "Count": v}
                    for k, v in rec_s["by_status"].items()
                ]
            )
            render_data_table(r_df, key="aa_mig_rec_status_tbl")
            if rec_s["open_by_priority"]:
                render_data_table(
                    pd.DataFrame([{"Priority": k, "Open/In-Progress Count": v} for k, v in rec_s["open_by_priority"].items()]),
                    key="aa_mig_rec_prio_tbl",
                )

        st.subheader("Why Datasets Are Not Ready (Readiness Bottleneck Explanations)")
        exp_df = pd.DataFrame(
            [
                {
                    "Code": e["dataset_code"],
                    "Dataset": f"{e['logical_name']} (v{e['version_number']})",
                    "Outcome": e["readiness_outcome"],
                    "Score": f"{e['readiness_score']:.1f}%" if e["readiness_score"] is not None else "Not Assessed",
                    "Blockers": e["blocker_count"],
                    "Warnings": e["warning_count"],
                    "Explanation": e["why_not_ready"],
                }
                for e in mig_an["dataset_explanations"]
            ]
        )
        render_data_table(exp_df, key="aa_mig_exp_tbl")

    # -------------------------------------------------------------------------
    # TAB 4: DATA ANOMALY INSIGHTS
    # -------------------------------------------------------------------------
    with tab_anom:
        ds_anom = dataset_selector_bar(datasets, key_prefix="aa_anom")
        if ds_anom is not None:
            anom = get_dataset_anomaly_insights(int(ds_anom["dataset_id"]), actor_user_id=uid, db_path=db_path)
            c_cnts = anom["category_counts"]
            ak1, ak2, ak3 = st.columns(3)
            with ak1:
                render_kpi_card("Confirmed Rule Violations", str(c_cnts["Confirmed Rule Violation"]), "From Stage 4 rule findings", "danger" if c_cnts["Confirmed Rule Violation"] > 0 else "success")
            with ak2:
                render_kpi_card("Statistical Anomalies", str(c_cnts["Statistical Anomaly"]), "Outliers, rare categories, drift", "warning" if c_cnts["Statistical Anomaly"] > 0 else "success")
            with ak3:
                render_kpi_card("Informational Observations", str(c_cnts["Informational Observation"]), "Schema & cardinality changes", "neutral")

            st.write("")
            if not anom["insights"]:
                show_notification("success", "No confirmed violations, statistical anomalies, or cross-version shifts detected.")
            else:
                anom_df = pd.DataFrame(
                    [
                        {
                            "Insight Category": i["insight_category"],
                            "Column": i["column_name"],
                            "Anomaly Type": i["anomaly_type"],
                            "Severity": i["severity"],
                            "Explanation": i["explanation"],
                            "Evidence": json.dumps(i["evidence"]),
                        }
                        for i in anom["insights"]
                    ]
                )
                render_data_table(anom_df, key="aa_anom_tbl")

    # -------------------------------------------------------------------------
    # TAB 5: ADVANCED DUPLICATE ANALYSIS
    # -------------------------------------------------------------------------
    with tab_dup:
        st.info("Read-Only Investigation: Candidate duplicate groups are flagged for steward review only; no records are ever merged or deleted.")
        ds_dup = dataset_selector_bar(datasets, key_prefix="aa_dup")
        cutoff = st.slider("Fuzzy Similarity Cutoff", min_value=0.70, max_value=0.98, value=0.85, step=0.01, key="aa_dup_cutoff")
        if ds_dup is not None:
            dup_res = get_duplicate_analysis(
                int(ds_dup["dataset_id"]),
                similarity_cutoff=cutoff,
                actor_user_id=uid,
                db_path=db_path,
            )
            dsum = dup_res["summary"]
            dk1, dk2, dk3, dk4 = st.columns(4)
            dk1.metric("Exact Duplicate Groups", dsum["exact_groups"])
            dk2.metric("Business/Composite Key Groups", dsum["key_groups"])
            dk3.metric("Fuzzy Candidate Groups", dsum["fuzzy_groups"])
            dk4.metric("Fuzzy Candidate Pairs", dsum["fuzzy_pairs"])

            if dup_res["exact_duplicate_groups"]:
                st.markdown("**Exact Full-Row Duplicate Groups**")
                render_data_table(
                    pd.DataFrame(
                        [
                            {
                                "Group": g["group_id"],
                                "Records": g["record_count"],
                                "Row Numbers": ", ".join(str(r) for r in g["row_numbers"]),
                                "Evidence": g["evidence"],
                            }
                            for g in dup_res["exact_duplicate_groups"]
                        ]
                    ),
                    key="aa_dup_exact_tbl",
                )
            if dup_res["key_duplicate_groups"]:
                st.markdown("**Business / Composite-Key Duplicate Groups**")
                render_data_table(
                    pd.DataFrame(
                        [
                            {
                                "Group": g["group_id"],
                                "Key Value": g["key_value"],
                                "Records": g["record_count"],
                                "Row Numbers": ", ".join(str(r) for r in g["row_numbers"]),
                                "Conflicts": ", ".join(g["conflicting_columns"]) or "None",
                                "Evidence": g["evidence"],
                            }
                            for g in dup_res["key_duplicate_groups"]
                        ]
                    ),
                    key="aa_dup_key_tbl",
                )
            if dup_res["fuzzy_candidate_groups"]:
                st.markdown("**Fuzzy Entity Candidate Groups**")
                render_data_table(
                    pd.DataFrame(
                        [
                            {
                                "Group": g["group_id"],
                                "Column": g["column_name"],
                                "Row Numbers": ", ".join(str(r) for r in g["row_numbers"]),
                                "Candidate Values": " | ".join(g["values"]),
                                "Max Similarity": g["max_similarity"],
                                "Evidence": g["evidence"],
                            }
                            for g in dup_res["fuzzy_candidate_groups"]
                        ]
                    ),
                    key="aa_dup_fuzzy_tbl",
                )
            if dsum["exact_groups"] == 0 and dsum["key_groups"] == 0 and dsum["fuzzy_groups"] == 0:
                show_notification("success", "No exact, key, or fuzzy duplicate groups identified at this threshold.")

    # -------------------------------------------------------------------------
    # TAB 6: RELATIONSHIP IMPACT ANALYTICS
    # -------------------------------------------------------------------------
    with tab_rel:
        rk1, rk2, rk3, rk4 = st.columns(4)
        with rk1:
            render_kpi_card("Active Confirmed Links", str(rel_imp["active_confirmed_count"]), "Used in Referential Integrity", "neutral")
        with rk2:
            render_kpi_card("Broken Confirmed Links", str(rel_imp["broken_confirmed_count"]), "Causing migration impact", "danger" if rel_imp["broken_confirmed_count"] > 0 else "success")
        with rk3:
            render_kpi_card("Pending (Excluded)", str(rel_imp["pending_excluded_count"]), "Do NOT penalize RI scores", "warning" if rel_imp["pending_excluded_count"] > 0 else "success")
        with rk4:
            render_kpi_card("Rejected / Inactive (Excluded)", str(rel_imp["rejected_inactive_excluded_count"]), "Do NOT penalize RI scores", "muted")

        if rel_imp["orphan_distribution"]:
            st.subheader("Broken Relationship Orphan Impact (Discovery Confidence & RI Shown Separately)")
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Relationship": o["link"],
                            "Discovery Confidence %": o["discovery_confidence_score"],
                            "Referential Integrity %": o["referential_integrity_pct"],
                            "Orphan Count": o["orphan_count"],
                            "Missing Parent Keys": o["missing_parent_keys"],
                            "Dup Parent Keys": o["duplicate_parent_keys"],
                            "Null FKs": o["null_fk_count"],
                        }
                        for o in rel_imp["orphan_distribution"]
                    ]
                ),
                key="aa_rel_orphans_tbl",
            )
        else:
            st.markdown(status_badge_html("Confirmed Valid"), unsafe_allow_html=True)
            st.caption("No active confirmed relationships currently contain orphan records.")

        p_col, c_col = st.columns(2)
        with p_col:
            st.markdown("**Parent Dataset Downstream Exposure**")
            if rel_imp["parent_impact"]:
                render_data_table(pd.DataFrame(rel_imp["parent_impact"]), key="aa_rel_parent_tbl")
            else:
                st.caption("No confirmed parent dependencies.")
        with c_col:
            st.markdown("**Child Dataset Referential Vulnerability**")
            if rel_imp["child_impact"]:
                render_data_table(pd.DataFrame(rel_imp["child_impact"]), key="aa_rel_child_tbl")
            else:
                st.caption("No confirmed child dependencies.")

        if rel_imp["connected_risk_clusters"]:
            st.markdown("**Connected Dependency Blast-Radius Clusters**")
            render_data_table(
                pd.DataFrame(
                    [
                        {
                            "Connected Datasets": ", ".join(cl["cluster_datasets"]),
                            "Dataset Count": cl["dataset_count"],
                            "Broken Links in Cluster": cl["broken_links_in_cluster"],
                            "Total Orphans": cl["total_orphans_in_cluster"],
                            "Cluster Risk": cl["cluster_risk_level"],
                        }
                        for cl in rel_imp["connected_risk_clusters"]
                    ]
                ),
                key="aa_rel_clusters_tbl",
            )
