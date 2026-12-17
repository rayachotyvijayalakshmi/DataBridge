# DataBridge Stage 5 – Metadata Catalogue, Relationship Validation & Migration Readiness

## 1. Architecture Overview
Stage 5 builds enterprise governance and migration readiness on top of Stages 0–4 without mutating source files or altering Stage 4 quality formulas:
- **Metadata Catalogue Engine & Service**: `engines/metadata_catalogue.py`, `services/metadata_service.py`
- **Relationship Discovery & Validation Engine & Service**: `engines/relationship_validation.py`, `services/relationship_service.py`
- **Migration Readiness & Recommendation Engine & Service**: `engines/migration_readiness.py`, `services/migration_service.py`
- **Persistence & Migrations**: `db/repositories.py`, `db/schema.sql`, `db/migrations.py`

---

## 2. Dataset & Column Metadata
- **Dataset-level metadata (`metadata`)**: business & technical descriptions, business domain & subdomain, business owner, technical owner, data steward, department, source & target systems, refresh frequency, sensitivity, retention policy, lifecycle status, classification category (joined), dataset version, created/updated timestamps, and migration notes.
- **Column-level metadata (`dataset_columns`)**: extends the Stage 2 Data Dictionary with `business_name`, `technical_description`, `is_primary_key`, `is_foreign_key`, `is_business_key`, `is_unique_constraint`, `allowed_values`, `default_value`, `column_sensitivity`, `example_format`, and `validation_notes`.
- **Version Inheritance**: Uploading `v+1` copies dataset and column metadata as editable defaults (`Draft`), separates `inherited_fields` from `edited_fields`, preserves prior versions untouched, and records `metadata_history`.

---

## 3. Metadata Governance Workflow & Completeness Formula
- **Statuses**: `Draft` $\rightarrow$ `Pending Review` $\rightarrow$ `Approved` / `Changes Requested` / `Rejected`.
- **Configurable Mandatory Fields**: Stored in `scoring_config` (`metadata_required_fields`, defaulting to `description`, `business_domain`, `business_owner`, `data_steward`, `source_system`, `target_system`, `sensitivity`, `dataset_status`). Unassigned placeholders (`""`, `"Unassigned"`, `"none"`, `"tbd"`) count as unpopulated.
- **Metadata Completeness Score**:
  $$S_{\text{meta}} = \left(0.80 \cdot \frac{\text{Populated Mandatory}}{\text{Total Mandatory}} + 0.20 \cdot \frac{\text{Populated Optional}}{\text{Total Optional}}\right) \times 100$$
- Mandatory fields must be populated before submission or approval (`Admin` / `Data Steward`). Rejection requires a reason.

---

## 4. Relationship Discovery & Confidence Methodology
- **Multi-Signal Discovery**: Evaluates compatible key-like columns across distinct logical datasets using actual **value overlap**, **parent uniqueness**, **column-name similarity**, **type compatibility**, and **business-key metadata**. Discovers links even when column names differ (e.g., `vendor_code` $\rightarrow$ `sup_ref`) while rejecting low-overlap or boolean/status false positives.
- **Evidence-Strength Confidence (0–100)**:
  `overlap_pts (35) + parent_uniqueness_pts (25) + name_similarity_pts (20) + type_compat_pts (10) + business_key_pts (10) - penalties`.
  *(Explicitly an evidence-strength indicator, not a statistical probability.)*
- **Strict Non-Auto-Confirmation**: Every discovered or proposed link starts as `Pending Confirmation`.

---

## 5. Relationship Validation & Governance Workflow
- **Validation Metrics**: Computes `parent_uniqueness_pct`, `child_fk_completeness_pct`, `matched_count`, `orphan_count`, `missing_parent_keys`, `duplicate_parent_keys`, `null_fk_count` (reported separately from orphans), `referential_integrity_pct`, and `type_compatible` from actual values.
- **Distinction of States**:
  - *Suggested (`Pending Confirmation`)*: Candidate link awaiting steward decision; **ignored by Stage 4 RI**.
  - *Validated*: Live orphan/uniqueness metrics computed.
  - *Confirmed (`Confirmed Valid` / `Broken / Orphans Found`)*: Approved active link used by Stage 4 Referential Integrity.
  - *Rejected / Inactive*: Excluded from Stage 4 RI while retaining `relationship_history`.

---

## 6. Migration Readiness & Recommendations
*(Separate from Stage 4 Data Quality Score—never alters Stage 4 scores.)*
- **Readiness Score (0–100)**:
  $$S_{\text{migration}} = 0.55 \cdot S_{\text{quality}} + 0.20 \cdot S_{\text{meta}} + 0.15 \cdot S_{\text{rel}} + 0.10 \cdot S_{\text{gov}}$$
- **Outcomes**: `Ready for Migration`, `Ready with Conditions`, `Needs Remediation`, `Not Ready`, `Cannot Assess` (0-row datasets or missing Stage 4 assessment).
- **Recommendations**: Generates prioritized (`Critical`/`High`/`Medium`/`Low`) actions (`Open`, `In Progress`, `Completed`, `Accepted Risk`) with evidence.

---

## 7. RBAC Matrix
| Action | Admin | Data Steward | MDM Analyst | Viewer |
|---|---|---|---|---|
| Propose/Edit Metadata & Columns | Yes | Yes | Yes | No |
| Approve/Reject Metadata | Yes | Yes | No | No |
| Discover/Propose/Revalidate Relationships | Yes | Yes | Yes | No |
| Confirm/Reject/Deactivate Relationships | Yes | Yes | No | No |
| Run Migration Readiness Assessment | Yes | Yes | Yes | No |
| Accept Risk on Recommendations | Yes | Yes | No | No |

---

## 8. Database Changes & Known Limitations
- Extended `dataset_columns`, `metadata`, and `relationships`; added `metadata_history`, `relationship_history`, `migration_readiness_assessments`, and `migration_recommendations`.
- **Limitations**: Relationship discovery evaluates single-column FK links (composite FK discovery is manual via `propose_relationship`), and target-system compatibility checks key presence and lifecycle readiness rather than live ERP schema introspection.
