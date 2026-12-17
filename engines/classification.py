"""Explainable multi-signal rule-based dataset classification engine for DataBridge."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from core.config import DATA_CATEGORIES

ENGINE_VERSION = "3.1.0"

SIGNAL_FAMILIES: tuple[str, ...] = (
    "dataset_name",
    "column_name",
    "semantic_type",
    "business_key",
    "structural",
    "relationship",
)

MASTER_NAME_TOKENS = {
    "supplier", "suppliers", "vendor", "vendors", "product", "products",
    "ingredient", "ingredients", "customer", "customers", "client", "clients",
    "plant", "plants", "facility", "facilities", "site", "sites", "material", "materials",
    "item", "items", "account", "accounts", "employee", "employees",
}
TRANSACTIONAL_NAME_TOKENS = {
    "transaction", "transactions", "sales", "order", "orders", "invoice", "invoices",
    "shipment", "shipments", "batch", "batches", "production", "event", "events",
    "movement", "movements", "purchase", "purchases", "delivery", "deliveries", "consumption",
}
REFERENCE_NAME_TOKENS = {
    "category", "categories", "lookup", "lookups", "code", "codes", "currency", "currencies",
    "country", "countries", "uom", "unit", "units", "tax", "region", "regions",
    "standard", "standards", "reference", "taxonomy", "classification",
}
MAPPING_NAME_TOKENS = {
    "mapping", "mappings", "map", "xref", "bridge", "bom", "association",
    "link", "links", "allocation", "allocations", "crosswalk", "relationship",
}
HISTORICAL_NAME_TOKENS = {
    "history", "historical", "archive", "archived", "archival", "legacy",
    "snapshot", "snapshots", "audit", "backup", "retired", "closed", "retention",
}
CONFIG_NAME_TOKENS = {
    "config", "configuration", "configurations", "setting", "settings",
    "parameter", "parameters", "param", "params", "threshold", "thresholds",
    "rule", "rules", "policy", "policies", "schedule", "tolerance", "tolerances",
    "spec", "specs", "limit", "limits", "operational",
}

EVENT_ID_HINTS = ("transaction_id", "order_id", "batch_id", "invoice_id", "shipment_id", "event_id", "log_id")
SURROGATE_MAP_ID_HINTS = ("mapping_id", "bom_id", "link_id", "xref_id", "map_id")
ARCHIVE_COL_HINTS = (
    "archived_at", "archive_date", "snapshot_date", "valid_until", "retired_date",
    "historical_flag", "fiscal_year", "legacy_id", "retention_year",
)
CONFIG_COL_HINTS = (
    "param_key", "param_name", "param_value", "setting_key", "setting_name", "setting_value",
    "config_key", "config_value", "threshold", "min_temp", "max_temp", "tolerance",
    "is_enabled", "enabled_flag", "environment", "rule_name", "rule_value",
)
LINK_ATTR_HINTS = (
    "lead_time", "preferred_flag", "percentage_share", "share_pct",
    "effective_date", "priority", "weight_ratio", "allocation",
)
ENTITY_ATTR_HINTS = (
    "email", "country", "city", "address", "status", "certification",
    "allergen", "credit_limit", "capacity", "phone", "onboarding",
)

# Breadth multiplier reflects independent signal families (max 6 when relationship data exists)
_BREADTH_WEIGHTS: dict[int, float] = {
    0: 0.00,
    1: 0.18,
    2: 0.36,
    3: 0.54,
    4: 0.68,
    5: 0.78,
    6: 1.00,
}


@dataclass(frozen=True)
class ClassificationInput:
    """Pure domain input for classification without database coupling."""

    dataset_name: str
    original_filename: str
    row_count: int
    column_count: int
    columns: list[dict[str, Any]]
    business_key_columns: list[str]
    metadata: dict[str, Any] = field(default_factory=dict)
    relationship_summary: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ClassificationRecommendation:
    """Explainable classification result across all six DataBridge categories."""

    recommended_category: str
    confidence_score: float
    is_ambiguous: bool
    category_scores: dict[str, float]
    positive_evidence: list[str]
    contradictory_evidence: list[str]
    alternatives: list[dict[str, Any]]
    explanation: str
    engine_version: str
    signal_breakdown: dict[str, dict[str, Any]]
    confidence_breakdown: dict[str, Any] = field(default_factory=dict)


def _tokenize(text: str) -> set[str]:
    return {tok for tok in re.split(r"[^a-z0-9]+", text.lower()) if tok}


def _extract_year(date_str: str | None) -> int | None:
    if not date_str:
        return None
    m = re.match(r"^(\d{4})-\d{2}-\d{2}$", str(date_str).strip())
    return int(m.group(1)) if m else None


def classify_dataset(data: ClassificationInput) -> ClassificationRecommendation:
    """Classify a dataset into one of six governance categories using calibrated multi-signal evidence."""
    cols = data.columns
    col_names = [str(c.get("column_name", "")) for c in cols]
    col_lowers = [c.lower() for c in col_names]

    name_tokens = _tokenize(data.dataset_name) | _tokenize(data.original_filename.rsplit(".", 1)[0])
    desc_tokens = _tokenize(str((data.metadata or {}).get("description", "")))
    all_text_tokens = name_tokens | desc_tokens

    semantic_types = [str(c.get("semantic_type", "")) for c in cols]
    detected_dtypes = [str(c.get("detected_dtype", "")) for c in cols]
    bkeys = list(data.business_key_columns or [])

    row_count = max(0, int(data.row_count))
    col_count = max(0, int(data.column_count))
    meta = data.metadata or {}
    rel = data.relationship_summary or {}
    incoming_rels = int(rel.get("incoming_count", 0))
    outgoing_rels = int(rel.get("outgoing_count", 0))

    col_by_name = {str(c.get("column_name", "")): c for c in cols}
    primary_key_uniqueness = 0.0
    if len(bkeys) == 1 and bkeys[0] in col_by_name:
        kc = col_by_name[bkeys[0]]
        nn = int(kc.get("non_null_count", 0))
        uniq = int(kc.get("unique_count", 0))
        primary_key_uniqueness = (uniq / nn) if nn > 0 else 0.0

    id_columns = [
        c for c in cols
        if c.get("detected_dtype") == "ID" or str(c.get("column_name", "")).lower().endswith("_id")
    ]
    repeated_fk_cols = [
        c for c in id_columns
        if str(c.get("column_name", "")) not in bkeys
        and int(c.get("non_null_count", 0)) > 0
        and (int(c.get("unique_count", 0)) / max(1, int(c.get("non_null_count", 1)))) < 0.75
    ]

    entity_id_cols = [
        c for c in col_lowers
        if c.endswith("_id") and c not in SURROGATE_MAP_ID_HINTS and c not in EVENT_ID_HINTS
    ]

    has_email = "Email Address" in semantic_types or any("email" in c for c in col_lowers)
    has_country = "Geographic Country" in semantic_types or any("country" in c for c in col_lowers)
    has_entity_name = "Entity Name" in semantic_types
    has_date = "Calendar Date" in semantic_types or "Date" in detected_dtypes
    has_measure_or_money = any(s in ("Measure / Quantity", "Monetary Amount") for s in semantic_types)
    has_quantity_or_amount = any(
        any(tok in c for tok in ("quantity", "qty", "total_amount", "amount", "batch_qty", "revenue", "units"))
        for c in col_lowers
    )
    has_event_id = any(c in EVENT_ID_HINTS for c in col_lowers)
    has_surrogate_map_id = any(c in SURROGATE_MAP_ID_HINTS for c in col_lowers)
    has_constant_col = any(bool(c.get("is_constant_column")) for c in cols)

    date_max_years = [
        yr for c in cols
        if c.get("detected_dtype") == "Date"
        for yr in [_extract_year(c.get("max_value"))]
        if yr is not None
    ]
    latest_date_year = max(date_max_years) if date_max_years else None

    # Signal tuples: (points, family, explanation_text)
    pos: dict[str, list[tuple[float, str, str]]] = {cat: [] for cat in DATA_CATEGORIES}
    neg: dict[str, list[tuple[float, str]]] = {cat: [] for cat in DATA_CATEGORIES}

    master_hits = sorted(name_tokens & MASTER_NAME_TOKENS)
    txn_hits = sorted(name_tokens & TRANSACTIONAL_NAME_TOKENS)
    ref_hits = sorted(name_tokens & REFERENCE_NAME_TOKENS)
    map_hits = sorted(name_tokens & MAPPING_NAME_TOKENS)
    hist_hits = sorted(all_text_tokens & HISTORICAL_NAME_TOKENS)
    cfg_hits = sorted(all_text_tokens & CONFIG_NAME_TOKENS)

    # --- 1. MASTER DATA ---
    if master_hits:
        pos["Master Data"].append((20.0, "dataset_name", f"Dataset name contains core business entity term(s): {', '.join(master_hits)}."))
    if len(bkeys) == 1 and primary_key_uniqueness >= 0.75 and not has_event_id:
        pos["Master Data"].append((18.0, "business_key", f"Single entity identifier '{bkeys[0]}' exhibits {primary_key_uniqueness * 100:.0f}% uniqueness."))
    entity_attr_hits = [h for h in ENTITY_ATTR_HINTS if any(h in c for c in col_lowers)]
    if entity_attr_hits or any(c.endswith("_name") or c == "account_name" for c in col_lowers):
        col_desc = ", ".join((["*_name"] if any(c.endswith("_name") or c == "account_name" for c in col_lowers) else []) + entity_attr_hits[:3])
        pts = min(18.0, 6.0 * (len(entity_attr_hits) + (1 if any(c.endswith("_name") or c == "account_name" for c in col_lowers) else 0)))
        pos["Master Data"].append((pts, "column_name", f"Column names match master entity attributes ({col_desc})."))
    master_semantics = [s for s in ("Entity Name", "Email Address", "Geographic Country", "Geographic Location") if s in semantic_types]
    if master_semantics:
        pos["Master Data"].append((min(16.0, 6.0 * len(master_semantics)), "semantic_type", f"Detected entity semantic types: {', '.join(master_semantics)}."))
    if row_count >= 12 and not has_quantity_or_amount and len(bkeys) == 1 and not has_event_id:
        pos["Master Data"].append((12.0, "structural", f"Structural profile ({row_count} rows, single unique key) aligns with an entity registry."))
    if incoming_rels > 0:
        pos["Master Data"].append((14.0, "relationship", f"Referenced as a parent entity by {incoming_rels} downstream relationship(s)."))

    if len(bkeys) >= 2:
        neg["Master Data"].append((25.0, f"Composite key structure {bkeys} suggests a mapping/junction table rather than a standalone entity."))
    if has_event_id or (has_quantity_or_amount and (has_date or len(repeated_fk_cols) >= 2)):
        neg["Master Data"].append((26.0, "Contains transactional event identifiers, dates, or quantity metrics."))
    if any(h in c for c in col_lowers for h in CONFIG_COL_HINTS):
        neg["Master Data"].append((24.0, "Schema resembles configuration/parameter key-value records."))
    if hist_hits:
        neg["Master Data"].append((18.0, "Dataset naming/metadata indicates historical or archival snapshots."))

    # --- 2. TRANSACTIONAL DATA ---
    if txn_hits:
        pos["Transactional Data"].append((20.0, "dataset_name", f"Dataset name references operational activity: {', '.join(txn_hits)}."))
    if has_event_id:
        matched_eid = [c for c in col_names if c.lower() in EVENT_ID_HINTS]
        pos["Transactional Data"].append((16.0, "business_key", f"Business key uses operational event identifier(s): {', '.join(matched_eid)}."))
    txn_col_hits = [c for c in col_names if any(tok in c.lower() for tok in ("quantity", "qty", "total_amount", "amount", "batch_qty", "revenue", "production_date", "transaction_date"))]
    if txn_col_hits:
        pos["Transactional Data"].append((16.0, "column_name", f"Column names indicate event measures/dates ({', '.join(txn_col_hits[:4])})."))
    txn_sem_hits = [s for s in ("Calendar Date", "Measure / Quantity", "Monetary Amount") if s in semantic_types]
    if txn_sem_hits and (has_quantity_or_amount or has_event_id):
        pos["Transactional Data"].append((min(16.0, 6.0 * len(txn_sem_hits)), "semantic_type", f"Detected operational semantic types: {', '.join(txn_sem_hits)}."))
    if len(repeated_fk_cols) >= 2 or (row_count >= 80 and has_date and has_measure_or_money):
        fk_names = [str(c.get("column_name")) for c in repeated_fk_cols]
        msg = (
            f"Structural profile shows {row_count} activity rows referencing repeated foreign keys ({', '.join(fk_names)})."
            if fk_names
            else f"Structural profile ({row_count} rows with dates and measures) aligns with recurring events."
        )
        pos["Transactional Data"].append((16.0, "structural", msg))
    if outgoing_rels >= 2 and (has_event_id or has_quantity_or_amount):
        pos["Transactional Data"].append((14.0, "relationship", f"Links outward to {outgoing_rels} parent master entities per operational record."))

    if (has_email or has_country) and not has_quantity_or_amount and not has_event_id:
        neg["Transactional Data"].append((20.0, "Contains contact/geographic entity profile fields without transactional quantities."))
    if len(bkeys) >= 2 and not has_event_id and not has_quantity_or_amount:
        neg["Transactional Data"].append((20.0, "Composite key structure lacks event activity identifiers."))
    if hist_hits:
        neg["Transactional Data"].append((20.0, "Dataset naming indicates archival/historical storage rather than active operations."))
    if (master_hits or ref_hits) and not txn_hits:
        neg["Transactional Data"].append((12.0, "Dataset name signals a master/reference entity while columns represent transactions."))

    # --- 3. REFERENCE DATA ---
    if ref_hits:
        pos["Reference Data"].append((22.0, "dataset_name", f"Dataset name contains standard lookup/reference terms: {', '.join(ref_hits)}."))
    if len(bkeys) == 1 and primary_key_uniqueness >= 0.90 and not has_event_id and not has_quantity_or_amount:
        pos["Reference Data"].append((14.0, "business_key", f"Single lookup key '{bkeys[0]}' is {primary_key_uniqueness * 100:.0f}% unique."))
    ref_col_hits = [c for c in col_names if any(k in c.lower() for k in ("tax_code", "iso_code", "parent_segment", "category_name", "code_desc", "currency_code", "brand_group"))]
    if ref_col_hits:
        pos["Reference Data"].append((18.0, "column_name", f"Contains standardized classification/code attributes ({', '.join(ref_col_hits)})."))
    if "Category / Attribute" in semantic_types and len(id_columns) >= 1 and not has_email and not has_quantity_or_amount:
        pos["Reference Data"].append((12.0, "semantic_type", "Semantic profile reflects controlled categorical attributes."))
    if 1 <= row_count <= 50 and col_count <= 6 and len(id_columns) >= 1 and not has_email and not has_date and not has_quantity_or_amount:
        extra = " with constant grouping column" if has_constant_col else ""
        pos["Reference Data"].append((18.0, "structural", f"Compact lookup size ({row_count} rows, {col_count} columns){extra} without event metrics."))
    if incoming_rels > 0 and row_count <= 50 and not has_email:
        pos["Reference Data"].append((14.0, "relationship", f"Referenced as a lookup parent by {incoming_rels} dataset(s)."))

    if has_email or any("credit_limit" in c or "capacity" in c for c in col_lowers):
        neg["Reference Data"].append((24.0, "Contains commercial/operational entity attributes beyond reference lookups."))
    if has_quantity_or_amount or has_event_id:
        neg["Reference Data"].append((25.0, "Contains transactional event keys or volume metrics."))
    if len(bkeys) >= 2:
        neg["Reference Data"].append((24.0, "Composite multi-entity keys indicate a mapping table rather than reference codes."))

    # --- 4. RELATIONAL / MAPPING DATA ---
    if map_hits:
        pos["Relational / Mapping Data"].append((22.0, "dataset_name", f"Dataset name indicates entity cross-referencing: {', '.join(map_hits)}."))
    if len(bkeys) >= 2:
        pos["Relational / Mapping Data"].append((24.0, "business_key", f"Composite business key {bkeys} uniquely links multiple entities."))
    elif len(entity_id_cols) >= 2 and has_surrogate_map_id:
        pos["Relational / Mapping Data"].append((18.0, "business_key", f"Pairs surrogate link key with multiple entity IDs ({', '.join(entity_id_cols)})."))
    link_hits = [h for h in LINK_ATTR_HINTS if any(h in c for c in col_lowers)]
    map_col_hits = ([c for c in col_names if c.lower() in SURROGATE_MAP_ID_HINTS] + link_hits)
    if map_col_hits:
        pos["Relational / Mapping Data"].append((18.0, "column_name", f"Contains mapping identifiers and link attributes ({', '.join(map_col_hits[:4])})."))
    if len(entity_id_cols) >= 2 and any(s in ("Boolean Flag", "Measure / Quantity", "Calendar Date") for s in semantic_types):
        pos["Relational / Mapping Data"].append((12.0, "semantic_type", "Semantic profile combines multiple Business Identifiers with link relationship qualifiers."))
    if len(entity_id_cols) >= 2 and not has_event_id and not ("sales" in name_tokens):
        pos["Relational / Mapping Data"].append((12.0, "structural", f"Structural layout bridges {len(entity_id_cols)} entity key columns without event transaction fields."))
    if outgoing_rels >= 2 and not has_event_id:
        pos["Relational / Mapping Data"].append((14.0, "relationship", f"Explicitly bridges {outgoing_rels} parent datasets via mapped foreign keys."))

    if len(bkeys) <= 1 and len(entity_id_cols) <= 1 and not map_hits:
        neg["Relational / Mapping Data"].append((25.0, "Lacks multi-entity foreign-key pairs required for relational mapping data."))
    if has_event_id or ("sales" in name_tokens):
        neg["Relational / Mapping Data"].append((22.0, "Event/sales structure aligns with Transactional Data rather than static mapping."))

    # --- 5. HISTORICAL / ARCHIVAL DATA ---
    if hist_hits or re.search(r"\b(201\d|2020|2021|2022|2023)\b", f"{data.dataset_name} {data.original_filename}"):
        label = ", ".join(hist_hits) if hist_hits else "past period marker"
        pos["Historical / Archival Data"].append((24.0, "dataset_name", f"Naming/description indicates archival or historical records ({label})."))
    arch_cols = [c for c in col_names if any(h in c.lower() for h in ARCHIVE_COL_HINTS)]
    if arch_cols:
        pos["Historical / Archival Data"].append((22.0, "column_name", f"Contains archival/snapshot tracking columns ({', '.join(arch_cols)})."))
    if any(h in c for c in col_lowers for h in ("archived_at", "archive_date", "snapshot_date", "valid_until", "retired_date")) and has_date:
        pos["Historical / Archival Data"].append((12.0, "semantic_type", "Includes Calendar Date columns tracking archival or snapshot cutoffs."))
    if "legacy_id" in col_lowers or (len(bkeys) == 1 and any("legacy" in k.lower() or "archive" in k.lower() for k in bkeys)):
        pos["Historical / Archival Data"].append((12.0, "business_key", "Identifier structure reflects legacy/archival record keys."))
    if (latest_date_year is not None and latest_date_year <= 2023) or meta.get("refresh_frequency") == "Legacy/Static" or meta.get("dataset_status") in ("Archived", "Deprecated"):
        pos["Historical / Archival Data"].append((18.0, "structural", "Date ceiling or lifecycle metadata indicates static/archived historical retention."))

    if latest_date_year is not None and latest_date_year >= 2025:
        neg["Historical / Archival Data"].append((18.0, f"Active recent dates ({latest_date_year}) contradict archival/legacy status."))
    if has_event_id and not arch_cols:
        neg["Historical / Archival Data"].append((14.0, "Contains active operational event IDs without archival snapshot columns."))

    # --- 6. CONFIGURATION / OPERATIONAL DATA ---
    if cfg_hits:
        pos["Configuration / Operational Data"].append((24.0, "dataset_name", f"Naming/description indicates system or operational parameters: {', '.join(cfg_hits)}."))
    cfg_cols = [c for c in col_names if any(h in c.lower() for h in CONFIG_COL_HINTS)]
    if cfg_cols:
        pos["Configuration / Operational Data"].append((22.0, "column_name", f"Contains configuration/threshold schema columns ({', '.join(cfg_cols)})."))
    if any(c in col_lowers for c in ("param_key", "setting_key", "config_key", "rule_name")) or (len(bkeys) == 1 and any("param" in k.lower() or "config" in k.lower() or "setting" in k.lower() for k in bkeys)):
        pos["Configuration / Operational Data"].append((14.0, "business_key", "Key column identifies named operational settings or rules."))
    if ("Boolean Flag" in semantic_types or "Measure / Quantity" in semantic_types) and cfg_cols:
        pos["Configuration / Operational Data"].append((12.0, "semantic_type", "Semantic types combine numeric thresholds or Boolean activation flags."))
    has_min_max_pair = any(c.startswith("min_") for c in col_lowers) and any(c.startswith("max_") for c in col_lowers)
    has_kv_pair = any("key" in c or "param" in c or "setting" in c for c in col_lowers) and any("val" in c or "value" in c for c in col_lowers)
    if (has_min_max_pair or has_kv_pair) and row_count <= 200 and not has_email and not has_event_id:
        pos["Configuration / Operational Data"].append((16.0, "structural", "Uses compact key-value or min/max operational threshold structure."))

    if has_email or has_quantity_or_amount or has_event_id:
        neg["Configuration / Operational Data"].append((24.0, "Contains business contact or transaction volume columns rather than operational rules."))

    # --- Aggregate category scores onto 0..100 ---
    category_scores: dict[str, float] = {}
    signal_breakdown: dict[str, dict[str, Any]] = {}
    for cat in DATA_CATEGORIES:
        pos_total = sum(p for p, _, _ in pos[cat])
        neg_total = sum(p for p, _ in neg[cat])
        net = max(0.0, pos_total - neg_total)
        normalized = round(min(100.0, (net / 85.0) * 100.0), 2)
        families = sorted({fam for _, fam, _ in pos[cat]})
        family_points = {
            fam: round(sum(p for p, f, _ in pos[cat] if f == fam), 2)
            for fam in families
        }
        category_scores[cat] = normalized
        signal_breakdown[cat] = {
            "positive_points": round(pos_total, 2),
            "contradiction_points": round(neg_total, 2),
            "normalized_score": normalized,
            "supporting_families": families,
            "family_points": family_points,
            "positive_signals": [msg for _, _, msg in pos[cat]],
            "contradictory_signals": [msg for _, msg in neg[cat]],
        }

    ranked = sorted(category_scores.items(), key=lambda kv: (-kv[1], kv[0]))
    top_cat, top_score = ranked[0]
    second_cat, second_score = ranked[1]
    margin = top_score - second_score

    # --- Calibrated Evidence-Quality Confidence ---
    top_meta = signal_breakdown[top_cat]
    top_pos_pts = float(top_meta["positive_points"])
    top_neg_pts = float(top_meta["contradiction_points"])
    supporting_families: list[str] = list(top_meta["supporting_families"])
    family_pts: dict[str, float] = dict(top_meta["family_points"])

    name_pts = family_pts.get("dataset_name", 0.0)
    schema_pts = sum(pts for fam, pts in family_pts.items() if fam != "dataset_name")
    non_name_families = [fam for fam in supporting_families if fam != "dataset_name"]
    non_name_share = (schema_pts / top_pos_pts) if top_pos_pts > 0 else 0.0

    breadth = _BREADTH_WEIGHTS.get(len(supporting_families), 1.0)
    strength = min(1.0, top_score / 100.0)
    grounding = min(1.0, non_name_share / 0.80) if top_pos_pts > 0 else 0.0
    separation = min(1.0, margin / 40.0)

    if top_score < 15.0:
        raw_conf = max(12.0, min(35.0, top_score * 1.6 + margin * 0.3))
        is_ambiguous = True
    else:
        quality_index = (
            0.28 * strength
            + 0.38 * breadth
            + 0.22 * grounding
            + 0.12 * separation
        )
        raw_conf = quality_index * 100.0

        # Penalize contradictions directly
        if top_neg_pts > 0:
            raw_conf -= min(28.0, top_neg_pts * 0.70)

        # Penalize sparse records or minimal schema metadata
        if row_count == 0:
            raw_conf -= 12.0
        if col_count <= 2:
            raw_conf -= 12.0

        # Limit confidence when classification relies primarily on dataset naming
        if len(non_name_families) == 0:
            raw_conf = min(raw_conf, 38.0)
        elif len(non_name_families) == 1:
            raw_conf = min(raw_conf, 56.0)
        elif non_name_share < 0.40:
            raw_conf = min(raw_conf, 60.0)

        # Limit confidence when meaningful contradictions exist
        if top_neg_pts >= 20.0:
            raw_conf = min(raw_conf, 54.0)
        elif top_neg_pts >= 10.0:
            raw_conf = min(raw_conf, 74.0)

        confidence = round(max(10.0, min(96.0, raw_conf)), 2)
        is_ambiguous = (
            confidence < 55.0
            or top_score < 25.0
            or (margin < 10.0 and top_neg_pts > 0)
            or len(non_name_families) == 0
        )
    if top_score < 15.0:
        confidence = round(max(10.0, min(35.0, raw_conf)), 2)

    confidence_breakdown = {
        "supporting_families": supporting_families,
        "supporting_family_count": len(supporting_families),
        "non_name_family_count": len(non_name_families),
        "non_name_evidence_share": round(non_name_share, 3),
        "strength_factor": round(strength, 3),
        "breadth_factor": round(breadth, 3),
        "grounding_factor": round(grounding, 3),
        "separation_factor": round(separation, 3),
        "contradiction_points": round(top_neg_pts, 2),
        "score_margin": round(margin, 2),
    }

    pos_evidence = list(top_meta["positive_signals"])
    neg_evidence = list(top_meta["contradictory_signals"])
    if row_count == 0:
        neg_evidence.append("Dataset contains 0 data records; classification relies strictly on schema headers and metadata.")
    if len(non_name_families) == 0 and name_pts > 0:
        neg_evidence.append("Classification relies solely on dataset name without corroborating schema/semantic signals.")
    if is_ambiguous and not pos_evidence:
        pos_evidence.append("Limited domain signals detected; generic column naming prevents high-confidence classification.")

    alternatives: list[dict[str, Any]] = []
    for alt_cat, alt_score in ranked[1:]:
        alt_pos_pts = float(signal_breakdown[alt_cat]["positive_points"])
        if (alt_score >= 15.0 and ((top_score - alt_score) <= 35.0 or is_ambiguous)) or (
            is_ambiguous and alt_pos_pts >= 20.0
        ):
            alt_reasons = signal_breakdown[alt_cat]["positive_signals"]
            alternatives.append(
                {
                    "category": alt_cat,
                    "score": alt_score,
                    "reason": alt_reasons[0] if alt_reasons else f"Partial structural match ({alt_score:.1f}/100).",
                }
            )
        if len(alternatives) >= 2:
            break

    explanation = _build_business_explanation(
        dataset_name=data.dataset_name,
        category=top_cat,
        confidence=confidence,
        is_ambiguous=is_ambiguous,
        supporting_families=supporting_families,
        pos_evidence=pos_evidence,
        neg_evidence=neg_evidence,
        alternatives=alternatives,
    )

    return ClassificationRecommendation(
        recommended_category=top_cat,
        confidence_score=confidence,
        is_ambiguous=is_ambiguous,
        category_scores=category_scores,
        positive_evidence=pos_evidence,
        contradictory_evidence=neg_evidence,
        alternatives=alternatives,
        explanation=explanation,
        engine_version=ENGINE_VERSION,
        signal_breakdown=signal_breakdown,
        confidence_breakdown=confidence_breakdown,
    )


def _build_business_explanation(
    *,
    dataset_name: str,
    category: str,
    confidence: float,
    is_ambiguous: bool,
    supporting_families: list[str],
    pos_evidence: list[str],
    neg_evidence: list[str],
    alternatives: list[dict[str, Any]],
) -> str:
    """Create a plain-English business explanation suitable for non-technical stewards."""
    category_purpose = {
        "Master Data": "core business entities shared across enterprise processes",
        "Transactional Data": "operational business events, movements, or activity records over time",
        "Reference Data": "standardized lookup codes and controlled values used across systems",
        "Relational / Mapping Data": "cross-reference links connecting two or more business entities",
        "Historical / Archival Data": "older snapshot or retained records preserved for audit and historical reporting",
        "Configuration / Operational Data": "system parameters, operational rules, or threshold settings",
    }
    lead = pos_evidence[0] if pos_evidence else "Structural signals are limited."
    family_count = len(supporting_families)
    if is_ambiguous:
        alt_names = ", ".join(a["category"] for a in alternatives) or "Human Steward Review Required"
        conflict_note = f" Conflicting cue: {neg_evidence[0]}" if neg_evidence else ""
        return (
            f"'{dataset_name}' shows limited or conflicting evidence ({family_count} supporting signal group(s), "
            f"confidence {confidence:.1f}%). {lead}{conflict_note} Human steward review is required before confirming "
            f"'{category}' (alternatives: {alt_names})."
        )
    return (
        f"'{dataset_name}' is recommended as {category} (confidence {confidence:.1f}%, corroborated by "
        f"{family_count} independent signal groups) because its schema and profiling profile match "
        f"{category_purpose.get(category, 'this domain')}. Key signal: {lead}"
    )
