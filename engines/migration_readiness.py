"""Database-independent Migration Readiness & Recommendation Engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

ASSESSMENT_VERSION = "5.0.0"

READINESS_OUTCOMES: tuple[str, ...] = (
    "Ready for Migration",
    "Ready with Conditions",
    "Needs Remediation",
    "Not Ready",
    "Cannot Assess",
)


@dataclass(frozen=True)
class MigrationReadinessInput:
    """All governance, quality, metadata, and relationship inputs for readiness evaluation."""

    dataset_id: int
    dataset_name: str
    dataset_version: int
    row_count: int
    target_system: str
    business_key_columns: list[str]
    quality_assessment: dict[str, Any] | None
    metadata: dict[str, Any] | None
    metadata_completeness: dict[str, Any]
    classification: dict[str, Any] | None
    relationships: list[dict[str, Any]]
    columns_meta: list[dict[str, Any]]


@dataclass(frozen=True)
class MigrationRecommendationItem:
    """Explainable remediation or governance recommendation."""

    category: str
    priority: str  # Critical | High | Medium | Low
    description: str
    reason: str
    evidence: dict[str, Any]
    suggested_action: str


@dataclass(frozen=True)
class MigrationReadinessResult:
    """Complete migration readiness outcome separate from Stage 4 data quality scores."""

    dataset_id: int
    dataset_version: int
    target_system: str
    overall_readiness_score: float | None
    readiness_outcome: str
    blocking_issues: list[str]
    warnings: list[str]
    required_actions: list[str]
    evidence: dict[str, Any]
    recommendations: list[MigrationRecommendationItem]
    assessment_version: str = ASSESSMENT_VERSION


def evaluate_migration_readiness(inp: MigrationReadinessInput) -> MigrationReadinessResult:
    """Assess dataset readiness for target-system migration without altering Stage 4 quality scores."""
    meta = inp.metadata or {}
    comp_rep = inp.metadata_completeness
    qa = inp.quality_assessment
    cls = inp.classification
    rels = inp.relationships

    blocking: list[str] = []
    warnings: list[str] = []
    actions: list[str] = []
    recs: list[MigrationRecommendationItem] = []

    # 1. Empty dataset or missing Stage 4 quality assessment -> Cannot Assess
    if inp.row_count == 0 or qa is None or qa.get("overall_quality_score") is None:
        reason = (
            "Dataset contains 0 records."
            if inp.row_count == 0
            else "Stage 4 Data Quality assessment has not been executed for this dataset version."
        )
        recs.append(
            MigrationRecommendationItem(
                category="Assessment Prerequisite",
                priority="Critical",
                description="Execute Data Quality Assessment before migration evaluation.",
                reason=reason,
                evidence={"row_count": inp.row_count, "has_quality_assessment": qa is not None},
                suggested_action=(
                    "Upload non-empty records for this dataset."
                    if inp.row_count == 0
                    else "Run Stage 4 quality assessment on this dataset version."
                ),
            )
        )
        return MigrationReadinessResult(
            dataset_id=inp.dataset_id,
            dataset_version=inp.dataset_version,
            target_system=inp.target_system,
            overall_readiness_score=None,
            readiness_outcome="Cannot Assess",
            blocking_issues=[reason],
            warnings=[],
            required_actions=[recs[0].suggested_action],
            evidence={"reason": reason, "row_count": inp.row_count},
            recommendations=recs,
        )

    qa_score = float(qa["overall_quality_score"])
    qa_ev = qa.get("evidence") or {}
    critical_cnt = int(qa.get("critical_issues_count", 0))
    high_cnt = int(qa_ev.get("high_issues_count", 0))
    med_cnt = int(qa_ev.get("medium_issues_count", 0))
    req_comp_score = float(qa.get("completeness_score") or 0.0)
    ri_score = qa.get("referential_score")

    meta_score = float(comp_rep.get("completeness_score", 0.0))
    missing_mand_meta = list(comp_rep.get("missing_mandatory_fields", []))
    meta_status = str(meta.get("approval_status", "Draft"))
    lifecycle_status = str(meta.get("dataset_status", "Active"))
    owner = str(meta.get("business_owner", "Unassigned")).strip()
    target_sys = (inp.target_system or meta.get("target_system") or "").strip()

    # Classification check
    cls_status = str((cls or {}).get("review_status", "Not Classified"))
    cls_cat = (cls or {}).get("final_category") or (cls or {}).get("recommended_category")

    # Relationship statuses (for this dataset as child or parent)
    child_rels = [r for r in rels if int(r["child_dataset_id"]) == inp.dataset_id]
    confirmed_valid = [r for r in child_rels if r["validation_status"] == "Confirmed Valid"]
    broken_confirmed = [r for r in child_rels if r["validation_status"] == "Broken / Orphans Found"]
    pending_rels = [r for r in child_rels if r["validation_status"] == "Pending Confirmation"]

    # --- Evaluate Blockers & Warnings ---
    if lifecycle_status in ("Deprecated", "Archived"):
        msg = f"Dataset lifecycle status is '{lifecycle_status}' and is not eligible for active ERP migration."
        blocking.append(msg)
        actions.append("Confirm whether dataset should be decommissioned instead of migrated.")
        recs.append(
            MigrationRecommendationItem(
                category="Lifecycle Governance",
                priority="Critical",
                description=f"Dataset is marked '{lifecycle_status}'.",
                reason=msg,
                evidence={"dataset_status": lifecycle_status},
                suggested_action="Verify with Business Owner before migrating archived/deprecated data.",
            )
        )

    if critical_cnt > 0:
        msg = f"{critical_cnt} Critical data quality issue(s) detected (e.g., duplicate keys, orphan FKs, or inverted dates)."
        blocking.append(msg)
        actions.append("Resolve all Critical data quality issues in a remediated dataset version.")
        recs.append(
            MigrationRecommendationItem(
                category="Data Quality",
                priority="Critical",
                description="Resolve Critical data quality blockers.",
                reason=msg,
                evidence={"critical_issues_count": critical_cnt, "overall_quality_score": qa_score},
                suggested_action="Inspect Critical issues in Issue Explorer, fix source records, and upload v+1.",
            )
        )

    if high_cnt > 0:
        msg = f"{high_cnt} High-severity data quality issue(s) detected (e.g., invalid IDs, emails, dates, or ranges)."
        blocking.append(msg)
        actions.append("Remediate High-severity validity or completeness issues.")
        recs.append(
            MigrationRecommendationItem(
                category="Data Quality",
                priority="High",
                description="Remediate High-severity data quality issues.",
                reason=msg,
                evidence={"high_issues_count": high_cnt},
                suggested_action="Correct failing field values and re-run quality assessment on a new version.",
            )
        )

    if qa_score < 60.0:
        blocking.append(f"Overall data quality score ({qa_score:.2f}%) is below 60.0% minimum threshold.")

    if req_comp_score < 95.0:
        warnings.append(f"Required-field completeness is {req_comp_score:.2f}% (< 95.0%).")

    if broken_confirmed:
        total_orphans = sum(int(r.get("orphan_count", 0)) for r in broken_confirmed)
        msg = f"{len(broken_confirmed)} confirmed relationship(s) have broken foreign-key references ({total_orphans} orphan row(s))."
        blocking.append(msg)
        actions.append("Resolve orphan foreign keys or load missing parent master records.")
        recs.append(
            MigrationRecommendationItem(
                category="Referential Integrity",
                priority="Critical",
                description="Resolve broken confirmed foreign-key relationships.",
                reason=msg,
                evidence={"broken_relationship_count": len(broken_confirmed), "orphan_count": total_orphans, "referential_score": ri_score},
                suggested_action="Inspect orphan keys via Relationship Validation and reconcile with parent datasets.",
            )
        )

    if pending_rels:
        msg = f"{len(pending_rels)} candidate relationship(s) remain 'Pending Confirmation'."
        warnings.append(msg)
        actions.append("Review and confirm or reject pending dataset relationships.")
        recs.append(
            MigrationRecommendationItem(
                category="Relationship Governance",
                priority="Medium",
                description="Confirm or reject pending candidate relationships.",
                reason=msg,
                evidence={"pending_relationship_count": len(pending_rels)},
                suggested_action="Have a Data Steward confirm valid links or reject false positives.",
            )
        )
    elif not child_rels and ri_score is None:
        warnings.append("Referential Integrity is 'Not Assessed' (no confirmed child relationships configured).")

    if not owner or owner.lower() == "unassigned":
        msg = "Business Owner is unassigned."
        blocking.append(msg)
        actions.append("Assign an accountable Business Owner in the Metadata Catalogue.")
        recs.append(
            MigrationRecommendationItem(
                category="Ownership & Stewardship",
                priority="High",
                description="Assign a Business Owner.",
                reason=msg,
                evidence={"business_owner": owner},
                suggested_action="Update Metadata Catalogue with an accountable Business Owner.",
            )
        )

    if missing_mand_meta:
        msg = f"Missing mandatory metadata field(s): {', '.join(missing_mand_meta)}."
        blocking.append(msg)
        actions.append("Complete all mandatory metadata fields.")
        recs.append(
            MigrationRecommendationItem(
                category="Metadata Completeness",
                priority="High",
                description="Complete missing mandatory business metadata.",
                reason=msg,
                evidence={"missing_mandatory_fields": missing_mand_meta, "metadata_completeness_score": meta_score},
                suggested_action=f"Populate {', '.join(missing_mand_meta)} in the Metadata Catalogue.",
            )
        )

    if meta_status != "Approved":
        msg = f"Metadata governance status is '{meta_status}' (must be 'Approved')."
        blocking.append(msg)
        actions.append("Submit metadata for review and obtain Data Steward/Admin approval.")
        recs.append(
            MigrationRecommendationItem(
                category="Metadata Governance",
                priority="Medium",
                description="Obtain Metadata Catalogue governance approval.",
                reason=msg,
                evidence={"approval_status": meta_status},
                suggested_action="Submit metadata for review and approve via Data Steward or Admin.",
            )
        )

    if cls is None or cls_status not in ("Confirmed", "Overridden"):
        msg = f"Dataset classification status is '{cls_status}' (not yet confirmed)."
        warnings.append(msg)
        actions.append("Confirm dataset classification category.")
        recs.append(
            MigrationRecommendationItem(
                category="Classification Governance",
                priority="Medium",
                description="Confirm dataset business classification.",
                reason=msg,
                evidence={"classification_status": cls_status},
                suggested_action="Review AI classification recommendation and confirm or override.",
            )
        )

    # Target-system compatibility check
    target_compat_ok = True
    if not target_sys or target_sys.lower() in ("unassigned", "none", "unknown"):
        target_compat_ok = False
        msg = "Target migration system is unspecified."
        blocking.append(msg)
        actions.append("Specify target ERP/platform and verify key field mappings.")
        recs.append(
            MigrationRecommendationItem(
                category="Target Compatibility",
                priority="Critical",
                description="Specify target migration system.",
                reason=msg,
                evidence={"target_system": target_sys or "Unspecified"},
                suggested_action="Assign the target ERP/platform in the Metadata Catalogue.",
            )
        )
    elif not inp.business_key_columns and cls_cat in ("Master Data", "Transactional Data", "Reference Data", "Relational / Mapping Data"):
        target_compat_ok = False
        msg = f"No business key configured for '{cls_cat}' target load into '{target_sys}'."
        blocking.append(msg)
        actions.append("Configure primary or composite business key columns before target load.")
        recs.append(
            MigrationRecommendationItem(
                category="Target Compatibility",
                priority="High",
                description="Validate target-system key field compatibility.",
                reason=msg,
                evidence={"target_system": target_sys, "business_key_columns": inp.business_key_columns},
                suggested_action="Designate unique business key columns in the Data Dictionary.",
            )
        )

    if med_cnt > 0:
        warnings.append(f"{med_cnt} Medium-severity data quality advisory issue(s) open.")

    # --- Compute Composite Migration Readiness Score (0..100) ---
    if broken_confirmed:
        ri_readiness = float(ri_score) if ri_score is not None else 50.0
    elif confirmed_valid and not pending_rels:
        ri_readiness = 100.0
    elif pending_rels:
        ri_readiness = 70.0
    else:
        ri_readiness = 80.0  # Not Assessed (not treated as broken!)

    gov_pts = 0.0
    if meta_status == "Approved":
        gov_pts += 50.0
    elif meta_status == "Pending Review":
        gov_pts += 20.0
    if cls_status in ("Confirmed", "Overridden"):
        gov_pts += 30.0
    elif cls is not None:
        gov_pts += 10.0
    if owner and owner.lower() != "unassigned":
        gov_pts += 20.0

    readiness_score = round(
        0.55 * qa_score + 0.20 * meta_score + 0.15 * ri_readiness + 0.10 * gov_pts,
        2,
    )

    # --- Determine Migration Readiness Outcome ---
    severe_ri = any((r.get("match_rate_pct") or 100.0) < 80.0 for r in broken_confirmed)
    if (
        qa_score < 60.0
        or critical_cnt >= 3
        or severe_ri
        or lifecycle_status in ("Deprecated", "Archived")
        or not target_compat_ok
    ):
        outcome = "Not Ready"
    elif blocking or qa_score < 85.0:
        outcome = "Needs Remediation"
    elif warnings:
        outcome = "Ready with Conditions"
    else:
        outcome = "Ready for Migration"

    return MigrationReadinessResult(
        dataset_id=inp.dataset_id,
        dataset_version=inp.dataset_version,
        target_system=target_sys or "Unspecified",
        overall_readiness_score=readiness_score,
        readiness_outcome=outcome,
        blocking_issues=blocking,
        warnings=warnings,
        required_actions=list(dict.fromkeys(actions)),
        evidence={
            "data_quality_score": qa_score,
            "critical_issues_count": critical_cnt,
            "high_issues_count": high_cnt,
            "medium_issues_count": med_cnt,
            "required_field_completeness": req_comp_score,
            "referential_integrity_score": ri_score if ri_score is not None else "Not Assessed",
            "metadata_completeness_score": meta_score,
            "missing_mandatory_fields": missing_mand_meta,
            "metadata_approval_status": meta_status,
            "business_owner": owner or "Unassigned",
            "classification_status": cls_status,
            "classification_category": cls_cat,
            "confirmed_relationships": len(confirmed_valid),
            "broken_confirmed_relationships": len(broken_confirmed),
            "pending_relationships": len(pending_rels),
            "lifecycle_status": lifecycle_status,
            "target_system": target_sys or "Unspecified",
            "business_key_columns": inp.business_key_columns,
            "target_compatible": target_compat_ok,
            "blocker_count": len(blocking),
            "warning_count": len(warnings),
            "score_components": {
                "quality_component_55pct": round(0.55 * qa_score, 2),
                "metadata_component_20pct": round(0.20 * meta_score, 2),
                "relationship_component_15pct": round(0.15 * ri_readiness, 2),
                "governance_component_10pct": round(0.10 * gov_pts, 2),
            },
        },
        recommendations=recs,
    )
