"""Report generation and export service (CSV, XLSX, PDF) backed by persisted DataBridge records."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from fpdf import FPDF

from core.config import get_db_path
from core.exceptions import AuthorizationError, NotFoundError, ValidationError
from core.security import has_permission
from db import repositories as repo
from db.connection import get_connection, transaction
from services.classification_service import get_dataset_classification, list_classifications
from services.dashboard_service import get_explorer_dataset_rows
from services.metadata_service import search_catalogue
from services.migration_service import get_latest_readiness, get_recommendations
from services.quality_service import get_issues, get_latest_assessment
from services.relationship_service import list_relationships

REPORT_TYPES: dict[str, str] = {
    "profile": "Data Profiling & Dictionary Report",
    "quality": "Data Quality Assessment & Issues Report",
    "classification": "Data Classification Report",
    "metadata": "Metadata Catalogue Report",
    "relationships": "Relationship Validation Report",
    "migration_readiness": "Migration Readiness & Recommendations Report",
}

REPORT_FORMATS: tuple[str, ...] = ("csv", "xlsx", "pdf")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _latin1_safe(text: Any) -> str:
    """Sanitize Unicode punctuation so core PDF Helvetica font never throws encoding errors."""
    raw = str(text if text is not None else "")
    replacements = {
        "\u2192": "->",
        "\u2013": "-",
        "\u2014": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "*",
    }
    for src, dst in replacements.items():
        raw = raw.replace(src, dst)
    return raw.encode("latin-1", errors="replace").decode("latin-1")


def _build_report_tables(
    report_type: str,
    *,
    dataset_id: int | None,
    db_path: Path,
) -> tuple[str, dict[str, Any], dict[str, pd.DataFrame]]:
    """Collect persisted backend records cleanly without fabricating metrics."""
    if report_type not in REPORT_TYPES:
        raise ValidationError(f"Unsupported report type '{report_type}'.")

    title = REPORT_TYPES[report_type]
    conn = get_connection(db_path)
    try:
        target_ds = repo.get_dataset_by_id(conn, dataset_id) if dataset_id is not None else None
        if dataset_id is not None and target_ds is None:
            raise NotFoundError(f"Dataset ID {dataset_id} not found.")
    finally:
        conn.close()

    ds_label = (
        f"{target_ds['logical_name']} ({target_ds['dataset_code']} v{target_ds['version_number']})"
        if target_ds
        else "All Active Datasets"
    )
    meta_summary: dict[str, Any] = {
        "Report Title": title,
        "Scope": ds_label,
        "Generated At (UTC)": _utc_now_iso(),
    }
    sheets: dict[str, pd.DataFrame] = {}

    if report_type == "profile":
        if target_ds is not None:
            conn = get_connection(db_path)
            try:
                cols = repo.get_dataset_columns(conn, int(target_ds["dataset_id"]))
            finally:
                conn.close()
            df_cols = pd.DataFrame(
                [
                    {
                        "Column": c["column_name"],
                        "Detected Type": c["detected_dtype"],
                        "Semantic Type": c["semantic_type"],
                        "Total": c["total_count"],
                        "Missing": c["missing_count"],
                        "Missing %": c["missing_pct"],
                        "Unique": c["unique_count"],
                        "Business Key": bool(c["is_business_key"]),
                        "Required": bool(c["is_required"]),
                        "Example Format": c.get("example_format") or "",
                        "Business Description": c.get("business_description") or "",
                    }
                    for c in cols
                ]
            )
            meta_summary["Row Count"] = target_ds["row_count"]
            meta_summary["Column Count"] = target_ds["column_count"]
            sheets["Column_Profile"] = df_cols
        else:
            explorer = get_explorer_dataset_rows(db_path=db_path)
            sheets["Datasets_Summary"] = pd.DataFrame(
                [
                    {
                        "Code": r["dataset_code"],
                        "Dataset": r["logical_name"],
                        "Version": r["version_number"],
                        "Rows": r["row_count"],
                        "Columns": r["column_count"],
                        "Extension": r["file_extension"],
                        "Sheet": r.get("sheet_name") or "",
                        "Business Keys": ", ".join(r["business_keys"]),
                    }
                    for r in explorer
                ]
            )

    elif report_type == "quality":
        if target_ds is not None:
            qa = get_latest_assessment(int(target_ds["dataset_id"]), db_path=db_path)
            issues = get_issues(dataset_id=int(target_ds["dataset_id"]), db_path=db_path)
            if qa:
                meta_summary["Overall Quality Score"] = (
                    f"{qa['overall_quality_score']:.2f}%"
                    if qa.get("overall_quality_score") is not None
                    else "Cannot Assess - No Records"
                )
                meta_summary["Readiness Tier"] = qa.get("readiness_tier")
                sheets["Dimensions"] = pd.DataFrame(
                    [
                        {
                            "Dimension": d.get("dimension_name") or d.get("dimension"),
                            "Status": d.get("status") or d.get("assessment_status"),
                            "Score %": d["score"] if d["score"] is not None else "Not Assessed",
                            "Weight Used": d["effective_weight"],
                            "Total Evaluated": d["total_evaluated"],
                            "Passing": d["passing_count"],
                            "Failing": d["failing_count"],
                        }
                        for d in qa.get("dimensions", [])
                    ]
                )
            else:
                meta_summary["Overall Quality Score"] = "Not Assessed"
                sheets["Dimensions"] = pd.DataFrame(columns=["Dimension", "Status", "Score %"])
            sheets["Quality_Issues"] = pd.DataFrame(
                [
                    {
                        "Issue ID": iss["issue_id"],
                        "Dimension": iss["dimension"],
                        "Column": iss["column_name"] or "",
                        "Rule ID": iss["rule_id"],
                        "Severity": iss["severity"],
                        "Affected Rows": iss["affected_count"],
                        "Review Status": iss["review_status"],
                        "Explanation": iss["explanation"],
                    }
                    for iss in issues
                ]
            )
        else:
            explorer = get_explorer_dataset_rows(db_path=db_path)
            sheets["Quality_Overview"] = pd.DataFrame(
                [
                    {
                        "Code": r["dataset_code"],
                        "Dataset": r["logical_name"],
                        "Version": r["version_number"],
                        "Quality Score": r["quality_score"] if r["quality_score"] is not None else "Not Assessed",
                        "Quality Tier": r["quality_tier"],
                        "Critical Issues": r["critical_issues_count"],
                        "Total Issues": r["total_issues_count"],
                    }
                    for r in explorer
                ]
            )
            all_issues = get_issues(db_path=db_path)
            sheets["All_Quality_Issues"] = pd.DataFrame(
                [
                    {
                        "Issue ID": iss["issue_id"],
                        "Dataset": iss["dataset_name"],
                        "Dimension": iss["dimension"],
                        "Column": iss["column_name"] or "",
                        "Severity": iss["severity"],
                        "Affected Rows": iss["affected_count"],
                        "Review Status": iss["review_status"],
                        "Explanation": iss["explanation"],
                    }
                    for iss in all_issues
                ]
            )

    elif report_type == "classification":
        if target_ds is not None:
            cls = get_dataset_classification(int(target_ds["dataset_id"]), db_path=db_path)
            rows = [cls] if cls else []
        else:
            rows = list_classifications(db_path=db_path)
        sheets["Classifications"] = pd.DataFrame(
            [
                {
                    "Dataset": c.get("logical_name", ds_label),
                    "Recommended Category": c.get("recommended_category"),
                    "Confidence %": c.get("confidence_score"),
                    "Review Status": c.get("review_status"),
                    "Final Category": c.get("final_category") or "Pending",
                    "Explanation": c.get("explanation") or "",
                }
                for c in rows
            ]
        )

    elif report_type == "metadata":
        items = search_catalogue(current_only=(dataset_id is None), db_path=db_path)
        if dataset_id is not None:
            items = [m for m in items if int(m["dataset_id"]) == int(dataset_id)]
        sheets["Metadata_Catalogue"] = pd.DataFrame(
            [
                {
                    "Dataset": m.get("logical_name", ""),
                    "Version": m.get("version_number", ""),
                    "Domain": m.get("business_domain", ""),
                    "Owner": m.get("business_owner", ""),
                    "Steward": m.get("data_steward", ""),
                    "Source": m.get("source_system", ""),
                    "Target": m.get("target_system", ""),
                    "Sensitivity": m.get("sensitivity", ""),
                    "Lifecycle": m.get("dataset_status", ""),
                    "Approval": m.get("approval_status", ""),
                    "Completeness %": m.get("completeness_report", {}).get("completeness_score"),
                }
                for m in items
            ]
        )

    elif report_type == "relationships":
        rels = list_relationships(dataset_id=dataset_id, db_path=db_path)
        sheets["Relationships"] = pd.DataFrame(
            [
                {
                    "Parent Dataset": r["parent_dataset_name"],
                    "Parent Column": r["parent_column"],
                    "Child Dataset": r["child_dataset_name"],
                    "Child Column": r["child_column"],
                    "Type": r["relationship_type"],
                    "Status": r["validation_status"],
                    "Discovery Confidence %": r["discovery_confidence_score"],
                    "Referential Integrity %": (
                        r["referential_integrity_pct"]
                        if r["referential_integrity_pct"] is not None
                        else "Not Assessed"
                    ),
                    "Orphan Count": r["orphan_count"],
                    "Duplicate Parent Keys": r["duplicate_parent_keys"],
                    "Null FK Count": r["null_fk_count"],
                }
                for r in rels
            ]
        )

    elif report_type == "migration_readiness":
        if target_ds is not None:
            mr = get_latest_readiness(int(target_ds["dataset_id"]), db_path=db_path)
            recs = get_recommendations(dataset_id=int(target_ds["dataset_id"]), db_path=db_path)
            if mr:
                meta_summary["Readiness Outcome"] = mr["readiness_outcome"]
                meta_summary["Readiness Score"] = (
                    f"{mr['overall_readiness_score']:.2f}%"
                    if mr.get("overall_readiness_score") is not None
                    else "Cannot Assess"
                )
                sheets["Readiness_Summary"] = pd.DataFrame(
                    [
                        {
                            "Dataset": ds_label,
                            "Target System": mr["target_system"],
                            "Outcome": mr["readiness_outcome"],
                            "Score": mr["overall_readiness_score"],
                            "Blockers": " | ".join(mr["blocking_issues"]),
                            "Warnings": " | ".join(mr["warnings"]),
                        }
                    ]
                )
            else:
                meta_summary["Readiness Outcome"] = "Not Assessed"
                sheets["Readiness_Summary"] = pd.DataFrame(columns=["Dataset", "Outcome"])
            sheets["Recommendations"] = pd.DataFrame(
                [
                    {
                        "Priority": rec["priority"],
                        "Category": rec["category"],
                        "Description": rec["description"],
                        "Reason": rec["reason"],
                        "Suggested Action": rec["suggested_action"],
                        "Status": rec["status"],
                    }
                    for rec in recs
                ]
            )
        else:
            explorer = get_explorer_dataset_rows(db_path=db_path)
            sheets["Readiness_Overview"] = pd.DataFrame(
                [
                    {
                        "Code": r["dataset_code"],
                        "Dataset": r["logical_name"],
                        "Version": r["version_number"],
                        "Quality Score": r["quality_score"] if r["quality_score"] is not None else "Not Assessed",
                        "Readiness Score": r["readiness_score"] if r["readiness_score"] is not None else "Cannot Assess",
                        "Readiness Outcome": r["readiness_outcome"],
                    }
                    for r in explorer
                ]
            )
            recs = get_recommendations(db_path=db_path)
            sheets["All_Recommendations"] = pd.DataFrame(
                [
                    {
                        "Dataset": rec["dataset_name"],
                        "Priority": rec["priority"],
                        "Category": rec["category"],
                        "Description": rec["description"],
                        "Status": rec["status"],
                    }
                    for rec in recs
                ]
            )

    return title, meta_summary, sheets


def _render_pdf_bytes(
    title: str,
    meta_summary: dict[str, Any],
    sheets: dict[str, pd.DataFrame],
) -> bytes:
    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()

    pdf.set_font("Helvetica", style="B", size=14)
    pdf.cell(0, 9, _latin1_safe(f"DataBridge - {title}"), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=9)
    for k, v in meta_summary.items():
        pdf.cell(0, 5.5, _latin1_safe(f"{k}: {v}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    for sheet_name, df in sheets.items():
        pdf.set_font("Helvetica", style="B", size=11)
        pdf.cell(0, 7, _latin1_safe(sheet_name.replace("_", " ")), new_x="LMARGIN", new_y="NEXT")

        if df.empty:
            pdf.set_font("Helvetica", style="I", size=9)
            pdf.cell(0, 6, "No records available for this section.", new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)
            continue

        cols = list(df.columns)[:8]
        col_w = 270.0 / max(1, len(cols))

        pdf.set_font("Helvetica", style="B", size=8)
        for col in cols:
            pdf.cell(col_w, 6, _latin1_safe(str(col)[:24]), border=1)
        pdf.ln()

        pdf.set_font("Helvetica", size=7.5)
        for _, row in df.head(40).iterrows():
            for col in cols:
                val = _latin1_safe(str(row[col]))
                if len(val) > 28:
                    val = val[:25] + "..."
                pdf.cell(col_w, 5.5, val, border=1)
            pdf.ln()
        if len(df) > 40:
            pdf.set_font("Helvetica", style="I", size=8)
            pdf.cell(0, 5, f"... {len(df) - 40} additional row(s) available in CSV/XLSX export.", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

    return bytes(pdf.output())


def generate_report_payload(
    *,
    report_type: str,
    file_format: str,
    actor_user_id: int,
    dataset_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Generate downloadable CSV, XLSX, or PDF report bytes and log export action."""
    fmt = file_format.lower().strip()
    if fmt not in REPORT_FORMATS:
        raise ValidationError(f"Unsupported export format '{file_format}'. Allowed: {', '.join(REPORT_FORMATS)}.")

    target_db = db_path or get_db_path()
    conn = get_connection(target_db)
    try:
        actor = repo.get_user_by_id(conn, actor_user_id)
        if actor is None or int(actor["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        if not has_permission(actor["role"], "export"):
            raise AuthorizationError(f"Role '{actor['role']}' is not authorized to export reports.")
    finally:
        conn.close()

    title, meta_summary, sheets = _build_report_tables(report_type, dataset_id=dataset_id, db_path=target_db)

    if fmt == "csv":
        # Export primary table cleanly (or combine non-empty tables with section markers)
        non_empty = [(name, df) for name, df in sheets.items() if not df.empty]
        if non_empty:
            content_bytes = non_empty[0][1].to_csv(index=False).encode("utf-8-sig")
        else:
            first_df = next(iter(sheets.values()), pd.DataFrame())
            content_bytes = first_df.to_csv(index=False).encode("utf-8-sig")
        mime_type = "text/csv"
    elif fmt == "xlsx":
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            pd.DataFrame(list(meta_summary.items()), columns=["Property", "Value"]).to_excel(
                writer, sheet_name="Summary", index=False
            )
            for sname, sdf in sheets.items():
                sdf.to_excel(writer, sheet_name=sname[:31], index=False)
        content_bytes = buf.getvalue()
        mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        content_bytes = _render_pdf_bytes(title, meta_summary, sheets)
        mime_type = "application/pdf"

    now = _utc_now_iso()
    with transaction(target_db) as write_conn:
        repo.insert_audit_log(
            write_conn,
            user_id=actor["user_id"],
            action_type="EXPORT_REPORT",
            entity_type="report",
            entity_id=f"{report_type}:{dataset_id or 'all'}",
            summary=f"Exported {report_type} report as {fmt.upper()} ({meta_summary['Scope']})",
            created_at=now,
        )

    filename_slug = f"databridge_{report_type}_{dataset_id or 'portfolio'}.{fmt}"
    return {
        "title": title,
        "filename": filename_slug,
        "mime_type": mime_type,
        "bytes": content_bytes,
        "meta_summary": meta_summary,
        "preview_tables": sheets,
    }
