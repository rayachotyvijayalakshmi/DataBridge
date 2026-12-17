# DataBridge Stage 4 – Data Quality Engine & Issue Management Backend

## 1. Architecture Overview
Stage 4 separates domain quality computation, orchestration, and SQLite persistence across four clean layers:

- **Engine (`engines/quality.py`)**: Pure, database-free evaluation of 5 data quality dimensions (`Completeness`, `Uniqueness`, `Validity`, `Consistency`, `Referential Integrity`) over Pandas DataFrames and metadata inputs. Never modifies source files.
- **Service (`services/quality_service.py`)**: Enforces RBAC permissions, loads scoring config & confirmed relationships, executes read-only evaluations, persists snapshots/issues, and manages issue review history and audit logs inside atomic SQLite transactions.
- **Repository (`db/repositories.py`)**: Parameterized SQLite queries for `quality_rules`, `quality_assessments`, `quality_dimension_results`, `quality_rule_results`, `data_quality_issues`, and `issue_review_history`.
- **Migrations (`db/migrations.py`)**: Idempotent in-place migration upgrading `data_quality_issues` and creating Stage 4 tables without data loss.

---

## 2. Five Quality Dimensions
1. **Completeness**: Detects `NULL`, `NaN`, empty strings `""`, and whitespace-only strings (`COMP_EMPTY_COL`, `COMP_REQ_NULL`, `COMP_OPT_NULL`). Missing values are penalized **only** in Completeness.
2. **Uniqueness**: Detects exact full-row duplicates (`UNIQ_EXACT_ROW`), duplicate single business keys (`UNIQ_DUP_ID`), duplicate composite business keys (`UNIQ_COMPOSITE_DUP`, e.g., `["supplier_id", "ingredient_id"]`), and near-duplicate entity names (`UNIQ_FUZZY_ENTITY` via TF-IDF char n-gram cosine similarity + `SequenceMatcher`, skipping distinct numbered entities).
3. **Validity**: Evaluates non-null cells only against email format (`VAL_EMAIL_FMT`), calendar date parsing (`VAL_DATE_PARSE`), logical date chronology (`VAL_DATE_ORDER`), numeric bounds (`VAL_NUM_RANGE`), structural ID patterns (`VAL_ID_PATTERN`), and explicitly configured allowed categorical sets (`VAL_ALLOWED_VALUES`).
4. **Consistency**: Evaluates non-null cells only for canonical country naming (`CONS_COUNTRY_VARIANT`), canonical units of measure (`CONS_UNIT_VARIANT`), uniform date representation (`CONS_DATE_FORMAT`), capitalization/extra-whitespace collisions (`CONS_CASE_WHITESPACE`), and configured cross-column rules (`CONS_CROSS_COLUMN`).
5. **Referential Integrity**: Evaluates `REF_ORPHAN_FK` **strictly** against active confirmed relationships (`validation_status IN ('Confirmed Valid', 'Broken / Orphans Found')`). Pending or rejected relationships are ignored, and relationships are never guessed by column name.

---

## 3. Configurable Rule System
Rules are stored in `quality_rules` and seeded from `DEFAULT_QUALITY_RULES` (`19` rules across `default`, `metadata_driven`, and `custom` rule types). Each rule specifies `rule_id`, `rule_name`, `dimension`, `description`, `default_severity` (`Critical`, `High`, `Medium`, `Low`, `Informational`), `is_enabled`, and `config_json`.

---

## 4. Scoring Formulas & Edge-Case Guards

### Dimension Formulas
- **Completeness ($S_C$)**:
  $$S_C = \frac{\text{Present Required Cells}}{\text{Total Required Cells}} \times 100$$
- **Uniqueness ($S_U$)**: Evaluated on non-null business-key rows (`N_key`, or all rows if no business key is defined) using the **set union** of failing rows across enabled Uniqueness rules:
  $$S_U = \frac{N_{\text{key}} - |\mathcal{F}_U|}{N_{\text{key}}} \times 100$$
- **Validity ($S_V$)** & **Consistency ($S_S$)**: Evaluated across `N` rows using the **set union** of distinct failing row indices (`|union of failing rows|` prevents double-counting when one row violates multiple rules in the same dimension):
  $$S_d = \frac{N - |\mathcal{F}_d|}{N} \times 100$$
- **Referential Integrity ($S_R$)**:
  $$S_R = \frac{\text{Valid Non-Null FK References}}{\text{Total Non-Null FK References}} \times 100$$
  Returns **`NULL` (`Not Assessed`)** whenever there are **0 active confirmed relationships** OR **0 non-null foreign-key values** (preventing division by zero and never treating unassessed relationships as `0%`).

### Weight Renormalization & Empty Dataset Rule
- **Empty Dataset (`row_count == 0`)**: All 5 dimension scores and `overall_quality_score` are `NULL`, and `readiness_tier = 'Cannot Assess - No Records'`.
- **Dynamic Weight Renormalization**: Let $A$ be the set of assessed dimensions (`score is not None`). Effective weights are $\tilde{W}_d = W_d / \sum_{k \in A} W_k$, and:
  $$S_{\text{overall}} = \sum_{d \in A} \tilde{W}_d \cdot S_d$$
- **Tiers & Severity Gates**:
  - `Cannot Assess - No Records`: `row_count == 0` (all scores `NULL`).
  - `Not Ready`: $S_{\text{overall}} < 60.0\%$ **or** `critical_issues_count >= 3`.
  - `Needs Remediation`: $60.0\% \le S_{\text{overall}} < 85.0\%$ **or** `critical_issues_count > 0` **or** `high_issues_count > 0`.
  - `Ready`: $S_{\text{overall}} \ge 85.0\%$ **and** `0` Critical issues **and** `0` High issues.
  - Whenever a score meets a threshold but is gated by `Critical` or `High` defects, `evidence_json` records `tier_rationale` and `gate_reasons` so score and tier never contradict silently.

---

## 5. Severity & Issue Review Workflow
- **Severities**: `Critical`, `High`, `Medium`, `Low`, `Informational`.
- **Review Statuses**: `Open`, `Under Review`, `Resolved`, `Accepted Risk`.
- **Measured Quality vs. Governance Status**: Marking an issue `Resolved` or `Accepted Risk` records reviewer identity, notes, timestamp, `issue_review_history`, and `audit_logs`, and **never alters or inflates** the dataset's measured quality score. Quality scores improve only when a remediated file is uploaded as a new immutable version (`v+1`) and assessed fresh.

---

## 6. RBAC Permissions
| Role | Run Assessments | View Issues | Update Issue Status / Notes | Configure Quality Rules |
|---|---|---|---|---|
| **Admin** | Yes | Yes | Yes | Yes |
| **Data Steward** | Yes | Yes | Yes | No |
| **MDM Analyst** | Yes | Yes | No | No |
| **Viewer** | No | Yes | No | No |

---

## 7. Database Changes
- Migrated `data_quality_issues` (`rule_name`, `evidence_json`, `Informational` severity, `Under Review` / `Accepted Risk` statuses).
- Added `quality_rules`, `quality_assessments`, `quality_dimension_results`, `quality_rule_results`, and `issue_review_history` with cascading foreign keys and indexes.

---

## 8. Known Limitations
1. Domain-specific numeric bounds (`DEFAULT_NUMERIC_DOMAIN_SPECS`) are inspectable and configurable via `VAL_NUM_RANGE` (`use_default_domain_ranges` and `numeric_ranges`); arbitrary unknown numeric columns default to numeric type parsing only unless configured.
2. Fuzzy duplicate detection strips trailing legal suffixes, rejects distinct numbered entities and distinct short core tokens (e.g., `Oats` vs `Nuts`), skips columns exceeding `1,500` non-null rows, and never deletes or modifies records automatically.
3. Optional-column missing values generate `Low`/`Medium` issues for visibility while required-field completeness drives $S_C$.
