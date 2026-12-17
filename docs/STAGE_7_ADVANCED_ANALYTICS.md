# Stage 7 Documentation: Advanced Analytics & Intelligent Data Insights

**Project:** DataBridge — Enterprise Data Quality, Discovery & Migration Readiness Platform  
**Demo Organization:** SnackSphere Foods (fictional demonstration dataset; not affiliated with Mondelez International)

---

## 1. Architecture Overview

Stage 7 introduces a dedicated, strictly read-only analytical tier sitting on top of Stages 2–6 without altering existing quality formulas, schema migrations, governance states, or source datasets:

```
engines/analytics.py               # Pure DB-independent Stage 7 analytics engine
services/analytics_service.py      # RBAC-aware orchestration reading SQLite & immutable files
db/repositories.py                 # Chronological assessment & version queries (parameterized)
app/components/charts.py           # Risk bar, quality trend line, bottleneck & comparative charts
app/pages_impl/advanced_analytics.py # Streamlit page "11. Advanced Analytics"
```

Zero database schema changes were required because Stages 0–5 already persist versioned `datasets`, `dataset_columns`, `quality_assessments`, `quality_dimension_results`, `quality_rule_results`, `data_quality_issues`, `relationships`, `metadata`, `classifications`, `migration_readiness_assessments`, and `migration_recommendations`.

---

## 2. Analytical Modules & Mathematical Formulas

### A. Data Quality Trend Analytics (`compute_quality_trends`)
- Groups all persisted `quality_assessments` by `logical_dataset_id`, ordered by `(version_number, assessment_id)`.
- Compares consecutive runs `(prev, curr)` without ever interpolating or fabricating missing assessments:
  - `overall_delta = curr_overall - prev_overall` (only when both are non-null)
  - Direction: `Improved` (`>= +0.05`), `Regressed` (`<= -0.05`), `Unchanged` (`|delta| < 0.05`), or `Not Comparable`.
- Computes per-dimension deltas across all 5 dimensions (skipping `Not Assessed` pairs cleanly) and diffs `quality_rule_results` (`rule_id`, status transitions, `rows_delta`, and preserved evidence snapshots).

### B. Migration Analytics (`compute_migration_analytics`)
- Aggregates `readiness_outcome` counts across active datasets, normalizes and counts systemic blockers (`Missing Business Owner`, `Missing Mandatory Metadata`, `Broken Confirmed Relationships`, `Critical Data Quality Issues`, `Target Compatibility`, etc.), builds dataset-specific `"Why Not Ready"` explanations, and groups open/governed recommendations by status and priority.

### C. Explainable Data Anomaly Insights (`detect_data_anomalies`)
Strictly distinguishes three categories:
1. **Confirmed Rule Violation:** Derived exclusively from Stage 4 `data_quality_issues`.
2. **Statistical Anomaly:**
   - *Unusual Numeric Distribution:* Modified Z-Score (`0.6745 * |x - median| / MAD > 3.5`) or Extreme IQR (`< Q1 - 3*IQR` or `> Q3 + 3*IQR`) on non-ID/non-key numeric columns with `n >= 8`.
   - *Unexpected Rare Category Value:* Discrete categorical columns (`2 <= nunique <= 15`, `n >= 20`) where dominant categories account for `>= 85%` of records and rare values appear `< 2.5%` (`<= 2` rows).
   - *Unusual Date Distribution:* Dates parsed before `1980` or beyond `current_year + 2`.
   - *Cross-Version Surges:* Missing-value jumps `>= +5.0 pp`, exact duplicate rate jumps `>= +5.0 pp`, or business-ID duplicate surges across versions.
3. **Informational Observation:** Column `detected_dtype` shifts across versions, unique-value count shifts `>= 30%`, added/removed columns, and empty-dataset notifications (`0` rows).

### D. Advanced Duplicate Analysis (`analyze_duplicates`)
Read-only grouping without ever merging or deleting records:
1. **Exact Full-Row Duplicate Groups:** Rows with identical values across all columns (`1`-based row numbers).
2. **Business / Composite-Key Duplicate Groups:** Groups rows sharing identical normalized single or composite key tuples and reports `conflicting_columns`.
3. **Fuzzy Entity Candidate Groups:** Reuses Stage 4 `_is_plausible_entity_duplicate` and `_numeric_tokens` with TF-IDF 3–4 character n-grams (`similarity_cutoff`, configurable `0.70–0.98`) and clusters matched pairs via Union-Find connected components alongside shared context evidence (e.g., matching country/category).

### E. Relationship Impact Analytics (`compute_relationship_impact`)
- Evaluates active `Confirmed Valid` and `Broken / Orphans Found` relationships exclusively (`Pending Confirmation`, `Rejected`, and `Inactive` remain isolated and excluded from RI penalties).
- Ranks parent downstream exposure, child foreign-key vulnerability, orphan distributions (keeping `discovery_confidence_score` separate from `referential_integrity_pct`), and connected blast-radius clusters.

### F. Dataset Risk Prioritization (`compute_dataset_risk_prioritization`)
Documented 0–100 Risk Score:
$$\text{Risk Score} = R_{\text{quality}} + R_{\text{blockers}} + R_{\text{RI}} + R_{\text{metadata}} + R_{\text{governance}}$$

1. **Quality Deficit ($R_{\text{quality}}$, 0–35 pts):** `0.35 * (100 - quality_score)` when assessed, or explicit **`17.5` uncertainty points** when `quality_score is None` (never silently treated as 0% quality or zero risk).
2. **Critical Issues & Migration Blockers ($R_{\text{blockers}}$, 0–25 pts):** `min(15, critical_issues * 5) + min(10, blockers * 2.5)`.
3. **Broken Confirmed Relationships ($R_{\text{RI}}$, 0–15 pts):** `min(15, broken_confirmed_links * 7.5 + (5 if orphan_rows > 0 else 0))`.
4. **Metadata & Ownership Gap ($R_{\text{metadata}}$, 0–15 pts):** `0.10 * (100 - metadata_completeness_pct) + (5 if business_owner == 'Unassigned' else 0)`.
5. **Pending Governance ($R_{\text{governance}}$, 0–10 pts):** Unconfirmed classification (`+3`), unapproved metadata (`+3`), pending relationships (`+2`), open recommendations (`min(2, count * 0.5)`).

Categories: `Critical` (`>= 60` or `>= 3` critical issues or `>= 2` broken confirmed links), `High` (`>= 35` or `>= 1` critical issue or `>= 1` broken link), `Medium` (`>= 15`), `Low` (`< 15`).

### G. Comparative Analytics (`compute_comparative_analytics`)
- Cross-dataset dimension/quality/metadata/readiness/relationship/risk matrix and cross-version comparison views.

---

## 3. Data Integrity, RBAC & Limitations

- All Stage 7 APIs enforce active authenticated user checks (`export` permission or higher) via `_verify_reader`.
- Original uploads, database records, and governance decisions remain immutable.
- **Limitations:** Statistical anomaly thresholds (MAD `> 3.5`, rare category `< 2.5%`, missing surge `+5.0 pp`) are fixed deterministic heuristics rather than per-column ML baselines; cross-version drift insights appear only when at least two versions (`v_prev`, `v_curr`) exist for a logical dataset.
