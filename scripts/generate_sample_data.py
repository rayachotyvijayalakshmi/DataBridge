"""Generate deterministic synthetic SnackSphere Foods datasets (DEMO DATA) and expected_issues.json.

All records are 100% fictional and created solely for demonstration and automated QA.
SnackSphere Foods is a fictional food manufacturer; no real customer or employee data is used.
"""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd

from core.config import DATA_DIR, SAMPLE_DATASETS_DIR

SEED = 2026
EXPECTED_ISSUES_PATH: Path = DATA_DIR / "expected_issues.json"

CANONICAL_COUNTRIES: tuple[str, ...] = (
    "Switzerland",
    "Germany",
    "Netherlands",
    "United Kingdom",
    "United States",
    "Brazil",
    "Ghana",
    "Belgium",
    "France",
    "Canada",
)

SUPPLIER_PREFIXES: tuple[str, ...] = (
    "Alpine",
    "Nordic",
    "Rhein",
    "Belgian",
    "Andean",
    "Golden",
    "Celtic",
    "Atlantic",
    "Velvet",
    "Cascade",
    "Solstice",
    "Emerald",
    "Harvest",
    "Prairie",
    "Summit",
    "Veridian",
    "Crown",
    "Horizon",
    "Maple",
    "Pacific",
    "Boreal",
    "Suncrest",
    "Meadow",
    "Artisan",
    "Silver",
    "Sierra",
    "Fjord",
    "Delta",
    "Amber",
    "Crest",
    "Beacon",
    "Orchard",
    "Timber",
    "Granite",
    "Vanguard",
)

SUPPLIER_COMMODITIES: tuple[str, ...] = (
    "Cocoa Mills",
    "Oat Milling",
    "Dairy Extracts",
    "Hazelnut Roasters",
    "Cane Sugar",
    "Packaging Films",
    "Vanilla Aromas",
    "Sea Salt Works",
    "Sunflower Oils",
    "Berry Concentrates",
    "Almond Farms",
    "Malt Syrups",
    "Carton Print",
    "Spice Blends",
    "Starch Refining",
    "Soy Lecithin",
    "Honey Apiaries",
    "Citrus Zest",
    "Foil Laminates",
    "Grain Brokers",
    "Caramel Works",
    "Pectin Labs",
    "Yogurt Cultures",
    "Pretzel Flours",
    "Coconut Oils",
    "Crisp Cereals",
    "Peanut Processors",
    "Fibre Extracts",
    "Tin Packaging",
    "Mint Distillers",
    "Sesame Seeds",
    "Rice Puffs",
    "Ginger Roots",
    "Cinnamon Traders",
    "Maple Refineries",
)


def _write_xlsx_sheets(path: Path, sheets: dict[str, pd.DataFrame]) -> None:
    """Write one or more DataFrames to an XLSX workbook cleanly."""
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            df.to_excel(writer, sheet_name=sheet_name, index=False)


def _build_suppliers_v2(rng: random.Random) -> pd.DataFrame:
    """Build clean remediated v2 supplier dataset (35 unique valid records)."""
    rows: list[dict[str, Any]] = []
    base_date = date(2020, 1, 15)
    statuses = ["Active", "Active", "Active", "Approved", "Under Review"]
    for i in range(1, 36):
        name = f"{SUPPLIER_PREFIXES[i - 1]} {SUPPLIER_COMMODITIES[i - 1]} Co"
        slug = name.lower().replace(" ", ".")
        rows.append(
            {
                "supplier_id": f"SUP-{i:04d}",
                "supplier_name": name,
                "country": CANONICAL_COUNTRIES[(i - 1) % len(CANONICAL_COUNTRIES)],
                "contact_email": f"ops.{slug}@vendor-demo.example",
                "onboarding_date": (base_date + timedelta(days=i * 37)).isoformat(),
                "status": statuses[i % len(statuses)],
            }
        )
    # Keep distinct clean legal names for v2
    rows[20]["supplier_name"] = "Boreal Caramel Works SA"
    rows[21]["supplier_name"] = "Suncrest Pectin Labs GmbH"
    return pd.DataFrame(rows)


def _build_suppliers_v1(v2_df: pd.DataFrame) -> pd.DataFrame:
    """Create flawed v1 suppliers.csv from v2 baseline with deterministic defects."""
    df = v2_df.copy()

    # Make rows (0, 20) and rows (1, 21) fuzzy-similar entity names
    df.loc[0, "supplier_name"] = "Alpine Cocoa Mills Ltd"
    df.loc[20, "supplier_name"] = "Alpine Cocoa Mills Limited"
    df.loc[1, "supplier_name"] = "Nordic Oat Milling Co"
    df.loc[21, "supplier_name"] = "Nordic Oat Milling Corp"

    # Duplicate supplier_id values (rows 33 & 34 duplicate SUP-0005 and SUP-0012)
    df.loc[33, "supplier_id"] = "SUP-0005"
    df.loc[34, "supplier_id"] = "SUP-0012"

    # Missing country (3 rows: indices 6, 14, 25)
    df.loc[[6, 14, 25], "country"] = ""

    # Invalid contact_email (2 rows: indices 8, 19)
    df.loc[8, "contact_email"] = "not-an-email"
    df.loc[19, "contact_email"] = "sales@invalid_domain"

    # Inconsistent country variants (4 rows: indices 3, 9, 15, 22)
    df.loc[3, "country"] = "USA"
    df.loc[9, "country"] = "U.S.A."
    df.loc[15, "country"] = "UK"
    df.loc[22, "country"] = "DE"

    return df


def _build_product_categories() -> pd.DataFrame:
    """Create product_categories.csv (10 rows, Reference Data)."""
    categories = [
        ("CAT-001", "Dark Chocolate Bars", "Confectionery", "TX-CHOC-01"),
        ("CAT-002", "Milk Chocolate Bites", "Confectionery", "TX-CHOC-02"),
        ("CAT-003", "Oat & Honey Biscuits", "Bakery Snacks", "TX-BAKE-01"),
        ("CAT-004", "Savory Baked Crisps", "Savory Snacks", "TX-SAVR-01"),
        ("CAT-005", "Protein Nut Bars", "Nutrition Bars", "TX-NUTR-01"),
        ("CAT-006", "Wafer Rolls", "confectionery", "TX-CHOC-03"),  # Intentional casing variant
        ("CAT-007", "Pretzel Twists", "Savory Snacks", "TX-SAVR-02"),
        ("CAT-008", "Fruit & Yogurt Chews", "Confectionery", "TX-CONF-04"),
        ("CAT-009", "Wholegrain Crackers", "Bakery Snacks", "TX-BAKE-02"),
        ("CAT-010", "Seasonal Gift Assortments", "Gifting", "TX-GIFT-01"),
    ]
    rows = [
        {
            "category_id": cid,
            "category_name": cname,
            "parent_segment": seg,
            "tax_code": tax,
            "brand_group": "SnackSphere",  # Constant column for profiler detection
        }
        for cid, cname, seg, tax in categories
    ]
    return pd.DataFrame(rows)


def _build_products(rng: random.Random) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Create products.xlsx (45 rows, Master Data + Notes sheet)."""
    adjectives = [
        "Alpine", "Velvet", "Crispy", "Golden", "Artisan",
        "Toasted", "Honey", "Spiced", "Smooth", "Crunchy",
        "Maple", "Roasted", "Berry", "Caramel", "Classic",
    ]
    bases = [
        "Cocoa Square", "Oat Thins", "Pretzel Bites", "Nut Clusters", "Wafer Crisp",
        "Granola Bite", "Yogurt Drizzle", "Bran Cracker", "Almond Snap", "Fudge Bar",
        "Hazelnut Chew", "Cereal Bar", "Salt Twists", "Malt Biscuit", "Berry Chew",
    ]
    rows: list[dict[str, Any]] = []
    base_date = date(2021, 3, 1)
    for i in range(1, 46):
        adj = adjectives[(i - 1) % len(adjectives)]
        base = bases[((i - 1) * 3 + (i - 1) // len(adjectives)) % len(bases)]
        weight = round(35.0 + ((i * 17) % 220), 1)
        price = round(1.50 + ((i * 13) % 120) / 10.0, 2)
        rows.append(
            {
                "product_id": f"PRD-{i:04d}",
                "product_name": f"{adj} {base} {int(weight)}g",
                "category_id": f"CAT-{((i - 1) % 10) + 1:03d}",
                "unit_weight_g": weight,
                "unit_price_usd": price,
                "launch_date": (base_date + timedelta(days=i * 21)).isoformat(),
                "is_active": "Yes" if i % 7 != 0 else "No",
            }
        )

    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[5, "product_name"] = "Choco Crunch Bar 100g"
    df.loc[18, "product_name"] = "choco  crunch bar 100g"
    df.loc[7, "product_name"] = "Sea Salt Oat Crisps 75g"
    df.loc[29, "product_name"] = "sea salt oat crisps  75g"

    df.loc[43, "product_id"] = "BAD-99"
    df.loc[44, "product_id"] = "PROD_45"

    df.loc[12, "unit_weight_g"] = -45.0
    df.loc[[10, 24, 36], "unit_price_usd"] = None
    df.loc[31, "category_id"] = "CAT-999"  # Orphan category_id

    notes_df = pd.DataFrame(
        [
            {
                "Note_ID": "NOTE-01",
                "Author_Dept": "Product MDM",
                "Comment": "[DEMO DATA] Synthetic SnackSphere Foods product catalog for migration assessment.",
            },
            {
                "Note_ID": "NOTE-02",
                "Author_Dept": "Data Governance",
                "Comment": "Includes legacy product IDs and unstandardized naming for DataBridge QA.",
            },
        ]
    )
    return df, notes_df


def _build_ingredients() -> pd.DataFrame:
    """Create ingredients.csv (50 rows, Master Data)."""
    ing_names = [
        "Roasted Cocoa Mass", "Raw Cane Sugar", "Whole Milk Powder", "Rolled Oats",
        "Roasted Hazelnut Paste", "Sunflower Lecithin", "Sea Salt Fine", "Bourbon Vanilla Extract",
        "Wheat Flour Type 550", "Clarified Butter Oil", "Roasted Almond Meal", "Glucose Malt Syrup",
        "Cocoa Butter Deodorized", "Skim Milk Solids", "Soy Protein Isolate", "Freeze-Dried Strawberry",
        "Caramelized Whey", "Corn Starch Native", "Cold-Pressed Sunflower Oil", "Honey Blossom Pure",
        "Peanut Flour Defatted", "Rice Crisp Extrudate", "Apple Pectin Powder", "Citrus Fiber",
        "Cinnamon Ground Ceylon", "Ginger Root Powder", "Toasted Sesame Paste", "Coconut Cream Dried",
        "Barley Malt Extract", "Yogurt Culture Dried", "Peppermint Natural Oil", "Rye Wholemeal Flour",
        "Chia Seeds Whole", "Pumpkin Seed Kernel", "Cranberry Infused Dried", "Blueberry Puree Solid",
        "Espresso Extract Powder", "Brown Rice Syrup", "Tapioca Starch", "Pea Protein Concentrate",
        "Flaxseed Milled", "Buckwheat Groats", "Orange Peel Granules", "Cardamom Ground",
        "Nutmeg Powder", "Sorghum Flour", "Date Paste Organic", "Chicory Root Fiber",
        "Potassium Carbonate", "Natural Tocopherols",
    ]
    allergens = [
        "No Allergen", "No Allergen", "Milk", "Gluten", "Tree Nuts",
        "No Allergen", "No Allergen", "No Allergen", "Gluten", "Milk",
        "Tree Nuts", "Gluten", "No Allergen", "Milk", "Soy",
        "No Allergen", "Milk", "No Allergen", "No Allergen", "No Allergen",
        "Peanuts", "No Allergen", "No Allergen", "No Allergen", "No Allergen",
        "No Allergen", "Sesame", "No Allergen", "Gluten", "Milk",
        "No Allergen", "Gluten", "No Allergen", "No Allergen", "No Allergen",
        "No Allergen", "No Allergen", "No Allergen", "No Allergen", "No Allergen",
        "No Allergen", "No Allergen", "No Allergen", "No Allergen", "No Allergen",
        "No Allergen", "No Allergen", "No Allergen", "No Allergen", "No Allergen",
    ]
    rows: list[dict[str, Any]] = []
    for i in range(1, 51):
        rows.append(
            {
                "ingredient_id": f"ING-{i:04d}",
                "ingredient_name": ing_names[i - 1],
                "allergen_flag": allergens[i - 1],
                "storage_temp_c": round(4.0 + (i % 18), 1),
                "shelf_life_days": 180 + (i % 12) * 30,
                "unit_of_measure": "kg",
                "legacy_notes": None,  # 100% empty column
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[[4, 13, 22, 31, 40], "allergen_flag"] = ""
    df.loc[[7, 18, 28], "unit_of_measure"] = "KG"
    df.loc[[11, 35], "unit_of_measure"] = "Kilograms"
    df.loc[25, "shelf_life_days"] = -10
    return df


def _build_manufacturing_plants() -> pd.DataFrame:
    """Create manufacturing_plants.csv (12 rows, Master Data)."""
    plants = [
        ("PLT-001", "Zurich Cocoa Refinery", "Switzerland", "Zurich", 1400.0, "FSSC-22000"),
        ("PLT-002", "Munich Bakery Complex", "Germany", "Munich", 2100.0, "FSSC-22000"),
        ("PLT-003", "Rotterdam Biscuit Plant", "Netherlands", "Rotterdam", 1850.0, "BRC-AA"),
        ("PLT-004", "Birmingham Crisp Works", "United Kingdom", "Birmingham", 1600.0, "BRC-AA"),
        ("PLT-005", "Columbus Snack Hub", "Germany", "Cologne", 1950.0, "FSSC-22000"),
        ("PLT-006", "Chicago Bar Facility", "United States", "Chicago", 2600.0, "SQF-Level3"),
        ("PLT-007", "Antwerp Praline Plant", "Belgium", "Antwerp", 1250.0, "FSSC-22000"),
        ("PLT-008", "Lyon Wafer Mill", "United States", "Atlanta", 1700.0, "SQF-Level3"),
        ("PLT-009", "Toronto Grain Plant", "Canada", "Toronto", 1500.0, "FSSC-22000"),
        ("PLT-010", "Sao Paulo Confectionery", "Brazil", "Campinas", 2200.0, "FSSC-22000"),
        ("PLT-011", "Lille Pastry Works", "France", "Lille", 1300.0, "BRC-AA"),
        ("PLT-012", "Placeholder Row", "Netherlands", "Rotterdam", 1850.0, "BRC-AA"),
    ]
    df = pd.DataFrame(
        [
            {
                "plant_id": pid,
                "plant_name": pname,
                "country": country,
                "city": city,
                "capacity_tons_month": cap,
                "certification_status": cert,
            }
            for pid, pname, country, city, cap, cert in plants
        ]
    )
    # Row 11 is an exact full-row duplicate of row 2 (PLT-003)
    df.iloc[11] = df.iloc[2]

    # Country inconsistencies (rows 4 and 7)
    df.loc[4, "country"] = "DE"
    df.loc[7, "country"] = "USA"

    # Missing capacity (row 8)
    df.loc[8, "capacity_tons_month"] = None
    return df


def _build_supplier_ingredient_mapping(rng: random.Random) -> pd.DataFrame:
    """Create supplier_ingredient_mapping.csv (75 rows, Mapping Data, Composite Key)."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    s_idx = 1
    i_idx = 1
    while len(pairs) < 75:
        sup = f"SUP-{((s_idx - 1) % 33) + 1:04d}"
        ing = f"ING-{((i_idx - 1) % 50) + 1:04d}"
        if (sup, ing) not in seen:
            seen.add((sup, ing))
            pairs.append((sup, ing))
        s_idx += 1
        i_idx += 3

    base_date = date(2024, 1, 10)
    rows: list[dict[str, Any]] = []
    for idx, (sup, ing) in enumerate(pairs, start=1):
        rows.append(
            {
                "mapping_id": f"MAP-{idx:04d}",
                "supplier_id": sup,
                "ingredient_id": ing,
                "lead_time_days": 5 + (idx % 25),
                "preferred_flag": "Yes" if idx % 3 == 0 else "No",
                "effective_date": (base_date + timedelta(days=idx * 4)).isoformat(),
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[68, "supplier_id"] = "SUP-9991"  # Orphan supplier_id
    df.loc[69, "supplier_id"] = "SUP-9992"  # Orphan supplier_id
    df.loc[70, "ingredient_id"] = "ING-8888"  # Orphan ingredient_id
    # Composite key duplicate: row 71 repeats (supplier_id, ingredient_id) of row 5
    df.loc[71, "supplier_id"] = df.loc[5, "supplier_id"]
    df.loc[71, "ingredient_id"] = df.loc[5, "ingredient_id"]
    # Invalid dates
    df.loc[14, "effective_date"] = "2025-14-99"
    df.loc[42, "effective_date"] = "TBD"
    return df


def _build_product_ingredient_mapping() -> pd.DataFrame:
    """Create product_ingredient_mapping.xlsx (110 rows, Mapping Data, Composite Key)."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    p_idx = 1
    i_idx = 1
    while len(pairs) < 110:
        prd = f"PRD-{((p_idx - 1) % 43) + 1:04d}"
        ing = f"ING-{((i_idx - 1) % 50) + 1:04d}"
        if (prd, ing) not in seen:
            seen.add((prd, ing))
            pairs.append((prd, ing))
        p_idx += 1
        i_idx += 7

    rows: list[dict[str, Any]] = []
    for idx, (prd, ing) in enumerate(pairs, start=1):
        rows.append(
            {
                "bom_id": f"BOM-{idx:04d}",
                "product_id": prd,
                "ingredient_id": ing,
                "percentage_share": round(5.0 + (idx % 40) * 1.5, 2),
                "is_critical_allergen": "Yes" if idx % 6 == 0 else "No",
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[105, "product_id"] = "PRD-7777"  # Orphan product_id
    df.loc[106, "product_id"] = "PRD-7778"  # Orphan product_id
    df.loc[107, "product_id"] = "BAD-99"    # Matches invalid ID format in products.xlsx
    df.loc[[12, 34, 56, 78], "percentage_share"] = None
    df.loc[90, "percentage_share"] = 125.0
    df.loc[91, "percentage_share"] = -5.0
    # Composite key duplicate: row 108 repeats (product_id, ingredient_id) of row 10
    df.loc[108, "product_id"] = df.loc[10, "product_id"]
    df.loc[108, "ingredient_id"] = df.loc[10, "ingredient_id"]
    return df


def _build_customers() -> pd.DataFrame:
    """Create customers.csv (60 rows, Master Data)."""
    channels = ["Hypermarket", "Convenience", "Wholesale", "E-Commerce", "Foodservice"]
    rows: list[dict[str, Any]] = []
    for i in range(1, 61):
        acct = f"MetroRetail Partner {i:02d} Corp"
        rows.append(
            {
                "customer_id": f"CUST-{i:04d}",
                "account_name": acct,
                "channel": channels[(i - 1) % len(channels)],
                "country": CANONICAL_COUNTRIES[(i - 1) % len(CANONICAL_COUNTRIES)],
                "billing_email": f"ap.account{i:02d}@retail-demo.example",
                "credit_limit_usd": round(15000.0 + i * 1250.0, 2),
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[58, "customer_id"] = "CUST-0004"
    df.loc[59, "customer_id"] = "CUST-0011"
    df.loc[[3, 15, 27, 39, 45, 51], "billing_email"] = ""
    df.loc[8, "billing_email"] = "billing_at_mart.com"
    df.loc[20, "billing_email"] = "ap@"
    df.loc[33, "billing_email"] = "invalid email@demo.example"
    df.loc[12, "credit_limit_usd"] = -5000.0
    df.loc[44, "credit_limit_usd"] = -120.5
    df.loc[6, "country"] = "U.S.A."
    df.loc[18, "country"] = "UK"
    df.loc[29, "country"] = "USA"
    return df


def _build_sales_transactions(rng: random.Random) -> pd.DataFrame:
    """Create sales_transactions.csv (250 rows, Transactional Data)."""
    base_date = date(2025, 6, 1)
    rows: list[dict[str, Any]] = []
    for i in range(1, 251):
        qty = 10 + (i * 7) % 190
        unit_price = 3.25 + (i % 9) * 0.75
        rows.append(
            {
                "transaction_id": f"TXN-{i:05d}",
                "transaction_date": (base_date + timedelta(days=i % 240)).isoformat(),
                "customer_id": f"CUST-{((i - 1) % 58) + 1:04d}",
                "product_id": f"PRD-{((i - 1) % 43) + 1:04d}",
                "quantity": qty,
                "total_amount_usd": round(qty * unit_price, 2),
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    df.loc[248, "transaction_id"] = "TXN-00010"
    df.loc[249, "transaction_id"] = "TXN-00025"

    df.loc[19, "transaction_date"] = "N/A_DATE"
    df.loc[87, "transaction_date"] = "2026-02-30"
    df.loc[154, "transaction_date"] = "PENDING"

    # Mixed non-ISO DD/MM/YYYY format on 4 rows
    df.loc[[30, 60, 90, 120], "transaction_date"] = "15/03/2026"

    # Orphan customer_ids (4 rows)
    df.loc[201, "customer_id"] = "CUST-9991"
    df.loc[202, "customer_id"] = "CUST-9992"
    df.loc[203, "customer_id"] = "CUST-9993"
    df.loc[204, "customer_id"] = "CUST-9994"

    # Orphan product_ids (5 rows)
    df.loc[210, "product_id"] = "PRD-8881"
    df.loc[211, "product_id"] = "PRD-8882"
    df.loc[212, "product_id"] = "PRD-8883"
    df.loc[213, "product_id"] = "PRD-8884"
    df.loc[214, "product_id"] = "PRD-8885"

    # Non-positive quantity (3 rows)
    df.loc[45, "quantity"] = -12
    df.loc[112, "quantity"] = -4
    df.loc[188, "quantity"] = 0
    return df


def _build_production_batches() -> pd.DataFrame:
    """Create production_batches.xlsx (120 rows, Transactional Data)."""
    base_date = date(2025, 9, 1)
    qa_states = ["Passed", "Passed", "Passed", "Released", "Hold"]
    rows: list[dict[str, Any]] = []
    for i in range(1, 121):
        prod_d = base_date + timedelta(days=i % 150)
        exp_d = prod_d + timedelta(days=270)
        rows.append(
            {
                "batch_id": f"BATCH-{i:04d}",
                "plant_id": f"PLT-{((i - 1) % 11) + 1:03d}",
                "product_id": f"PRD-{((i - 1) % 43) + 1:04d}",
                "production_date": prod_d.isoformat(),
                "expiry_date": exp_d.isoformat(),
                "batch_qty_kg": round(450.0 + (i % 15) * 85.0, 1),
                "qa_status": qa_states[i % len(qa_states)],
            }
        )
    df = pd.DataFrame(rows)

    # Intentional defects
    for idx in (14, 52, 98):
        df.loc[idx, "expiry_date"] = "2025-01-15"  # Earlier than production_date

    df.loc[[115, 116], "plant_id"] = "PLT-99"  # Orphan plant_id
    df.loc[[8, 23, 41, 67, 84, 102], "qa_status"] = ""
    df.loc[30, "batch_qty_kg"] = -250.0
    df.loc[75, "batch_qty_kg"] = 0.0
    return df


def _build_expected_issues_manifest() -> dict[str, Any]:
    """Build deterministic expected_issues.json matching all injected defects."""
    return {
        "schema_version": "1.0",
        "demo_company": "SnackSphere Foods (Fictional DEMO DATA)",
        "seed": SEED,
        "datasets": {
            "suppliers.csv": {
                "logical_name": "Suppliers",
                "expected_category": "Master Data",
                "row_count": 35,
                "column_count": 6,
                "business_key_columns": ["supplier_id"],
                "expected_issues": [
                    {"rule_code": "UNIQ_DUP_ID", "dimension": "Uniqueness", "column": "supplier_id", "affected_row_count": 4, "row_indices": [4, 11, 33, 34], "severity": "Critical"},
                    {"rule_code": "UNIQ_FUZZY_ENTITY", "dimension": "Uniqueness", "column": "supplier_name", "affected_row_count": 4, "row_indices": [0, 1, 20, 21], "severity": "Medium"},
                    {"rule_code": "COMP_REQ_NULL", "dimension": "Completeness", "column": "country", "affected_row_count": 3, "row_indices": [6, 14, 25], "severity": "High"},
                    {"rule_code": "VAL_EMAIL_FMT", "dimension": "Validity", "column": "contact_email", "affected_row_count": 2, "row_indices": [8, 19], "severity": "High"},
                    {"rule_code": "CONS_COUNTRY_VARIANT", "dimension": "Consistency", "column": "country", "affected_row_count": 4, "row_indices": [3, 9, 15, 22], "severity": "Medium"},
                ],
            },
            "suppliers_v2.csv": {
                "logical_name": "Suppliers",
                "version": 2,
                "expected_category": "Master Data",
                "row_count": 35,
                "column_count": 6,
                "business_key_columns": ["supplier_id"],
                "expected_issues": [],
            },
            "products.xlsx": {
                "logical_name": "Products",
                "sheet_name": "Products_Master",
                "expected_sheets": ["Products_Master", "Notes"],
                "expected_category": "Master Data",
                "row_count": 45,
                "column_count": 7,
                "business_key_columns": ["product_id"],
                "expected_issues": [
                    {"rule_code": "VAL_ID_PATTERN", "dimension": "Validity", "column": "product_id", "affected_row_count": 2, "row_indices": [43, 44], "severity": "High"},
                    {"rule_code": "CONS_CASE_WHITESPACE", "dimension": "Consistency", "column": "product_name", "affected_row_count": 4, "row_indices": [5, 7, 18, 29], "severity": "Medium"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "unit_weight_g", "affected_row_count": 1, "row_indices": [12], "severity": "High"},
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "unit_price_usd", "affected_row_count": 3, "row_indices": [10, 24, 36], "severity": "Medium"},
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "category_id", "parent_dataset": "product_categories.csv", "parent_column": "category_id", "affected_row_count": 1, "row_indices": [31], "severity": "Critical"},
                ],
            },
            "ingredients.csv": {
                "logical_name": "Ingredients",
                "expected_category": "Master Data",
                "row_count": 50,
                "column_count": 7,
                "business_key_columns": ["ingredient_id"],
                "expected_issues": [
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "allergen_flag", "affected_row_count": 5, "row_indices": [4, 13, 22, 31, 40], "severity": "High"},
                    {"rule_code": "COMP_EMPTY_COL", "dimension": "Completeness", "column": "legacy_notes", "affected_row_count": 50, "row_indices": list(range(50)), "severity": "Medium"},
                    {"rule_code": "CONS_UNIT_VARIANT", "dimension": "Consistency", "column": "unit_of_measure", "affected_row_count": 5, "row_indices": [7, 11, 18, 28, 35], "severity": "Medium"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "shelf_life_days", "affected_row_count": 1, "row_indices": [25], "severity": "High"},
                ],
            },
            "manufacturing_plants.csv": {
                "logical_name": "Manufacturing Plants",
                "expected_category": "Master Data",
                "row_count": 12,
                "column_count": 6,
                "business_key_columns": ["plant_id"],
                "expected_issues": [
                    {"rule_code": "UNIQ_EXACT_ROW", "dimension": "Uniqueness", "column": None, "affected_row_count": 2, "row_indices": [2, 11], "severity": "High"},
                    {"rule_code": "UNIQ_DUP_ID", "dimension": "Uniqueness", "column": "plant_id", "affected_row_count": 2, "row_indices": [2, 11], "severity": "Critical"},
                    {"rule_code": "CONS_COUNTRY_VARIANT", "dimension": "Consistency", "column": "country", "affected_row_count": 2, "row_indices": [4, 7], "severity": "Medium"},
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "capacity_tons_month", "affected_row_count": 1, "row_indices": [8], "severity": "Medium"},
                ],
            },
            "product_categories.csv": {
                "logical_name": "Product Categories",
                "expected_category": "Reference Data",
                "row_count": 10,
                "column_count": 5,
                "business_key_columns": ["category_id"],
                "constant_columns": ["brand_group"],
                "expected_issues": [
                    {"rule_code": "CONS_CASE_WHITESPACE", "dimension": "Consistency", "column": "parent_segment", "affected_row_count": 1, "row_indices": [5], "severity": "Medium"},
                ],
            },
            "supplier_ingredient_mapping.csv": {
                "logical_name": "Supplier-Ingredient Mapping",
                "expected_category": "Mapping Data",
                "row_count": 75,
                "column_count": 6,
                "business_key_columns": ["supplier_id", "ingredient_id"],
                "expected_issues": [
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "supplier_id", "parent_dataset": "suppliers.csv", "parent_column": "supplier_id", "affected_row_count": 2, "row_indices": [68, 69], "severity": "Critical"},
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "ingredient_id", "parent_dataset": "ingredients.csv", "parent_column": "ingredient_id", "affected_row_count": 1, "row_indices": [70], "severity": "Critical"},
                    {"rule_code": "UNIQ_COMPOSITE_DUP", "dimension": "Uniqueness", "column": "supplier_id,ingredient_id", "affected_row_count": 2, "row_indices": [5, 71], "severity": "Critical"},
                    {"rule_code": "VAL_DATE_PARSE", "dimension": "Validity", "column": "effective_date", "affected_row_count": 2, "row_indices": [14, 42], "severity": "High"},
                ],
            },
            "product_ingredient_mapping.xlsx": {
                "logical_name": "Product-Ingredient Mapping",
                "sheet_name": "BOM_Mappings",
                "expected_sheets": ["BOM_Mappings"],
                "expected_category": "Mapping Data",
                "row_count": 110,
                "column_count": 5,
                "business_key_columns": ["product_id", "ingredient_id"],
                "expected_issues": [
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "product_id", "parent_dataset": "products.xlsx", "parent_column": "product_id", "affected_row_count": 2, "row_indices": [105, 106], "severity": "Critical"},
                    {"rule_code": "VAL_ID_PATTERN", "dimension": "Validity", "column": "product_id", "affected_row_count": 1, "row_indices": [107], "severity": "High"},
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "percentage_share", "affected_row_count": 4, "row_indices": [12, 34, 56, 78], "severity": "High"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "percentage_share", "affected_row_count": 2, "row_indices": [90, 91], "severity": "High"},
                    {"rule_code": "UNIQ_COMPOSITE_DUP", "dimension": "Uniqueness", "column": "product_id,ingredient_id", "affected_row_count": 2, "row_indices": [10, 108], "severity": "Critical"},
                ],
            },
            "customers.csv": {
                "logical_name": "Customers",
                "expected_category": "Master Data",
                "row_count": 60,
                "column_count": 6,
                "business_key_columns": ["customer_id"],
                "expected_issues": [
                    {"rule_code": "UNIQ_DUP_ID", "dimension": "Uniqueness", "column": "customer_id", "affected_row_count": 4, "row_indices": [3, 10, 58, 59], "severity": "Critical"},
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "billing_email", "affected_row_count": 6, "row_indices": [3, 15, 27, 39, 45, 51], "severity": "High"},
                    {"rule_code": "VAL_EMAIL_FMT", "dimension": "Validity", "column": "billing_email", "affected_row_count": 3, "row_indices": [8, 20, 33], "severity": "High"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "credit_limit_usd", "affected_row_count": 2, "row_indices": [12, 44], "severity": "High"},
                    {"rule_code": "CONS_COUNTRY_VARIANT", "dimension": "Consistency", "column": "country", "affected_row_count": 3, "row_indices": [6, 18, 29], "severity": "Medium"},
                ],
            },
            "sales_transactions.csv": {
                "logical_name": "Sales Transactions",
                "expected_category": "Transactional Data",
                "row_count": 250,
                "column_count": 6,
                "business_key_columns": ["transaction_id"],
                "expected_issues": [
                    {"rule_code": "UNIQ_DUP_ID", "dimension": "Uniqueness", "column": "transaction_id", "affected_row_count": 4, "row_indices": [9, 24, 248, 249], "severity": "Critical"},
                    {"rule_code": "VAL_DATE_PARSE", "dimension": "Validity", "column": "transaction_date", "affected_row_count": 3, "row_indices": [19, 87, 154], "severity": "High"},
                    {"rule_code": "CONS_DATE_FORMAT", "dimension": "Consistency", "column": "transaction_date", "affected_row_count": 4, "row_indices": [30, 60, 90, 120], "severity": "Low"},
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "customer_id", "parent_dataset": "customers.csv", "parent_column": "customer_id", "affected_row_count": 4, "row_indices": [201, 202, 203, 204], "severity": "Critical"},
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "product_id", "parent_dataset": "products.xlsx", "parent_column": "product_id", "affected_row_count": 5, "row_indices": [210, 211, 212, 213, 214], "severity": "Critical"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "quantity", "affected_row_count": 3, "row_indices": [45, 112, 188], "severity": "High"},
                ],
            },
            "production_batches.xlsx": {
                "logical_name": "Production Batches",
                "sheet_name": "Batches",
                "expected_sheets": ["Batches"],
                "expected_category": "Transactional Data",
                "row_count": 120,
                "column_count": 7,
                "business_key_columns": ["batch_id"],
                "expected_issues": [
                    {"rule_code": "VAL_DATE_ORDER", "dimension": "Validity", "column": "expiry_date", "affected_row_count": 3, "row_indices": [14, 52, 98], "severity": "Critical"},
                    {"rule_code": "REF_ORPHAN_FK", "dimension": "Referential Integrity", "column": "plant_id", "parent_dataset": "manufacturing_plants.csv", "parent_column": "plant_id", "affected_row_count": 2, "row_indices": [115, 116], "severity": "Critical"},
                    {"rule_code": "COMP_NULL", "dimension": "Completeness", "column": "qa_status", "affected_row_count": 6, "row_indices": [8, 23, 41, 67, 84, 102], "severity": "High"},
                    {"rule_code": "VAL_NUM_RANGE", "dimension": "Validity", "column": "batch_qty_kg", "affected_row_count": 2, "row_indices": [30, 75], "severity": "High"},
                ],
            },
        },
    }


def generate_all_sample_data(
    output_dir: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[list[Path], Path]:
    """Generate all 10 SnackSphere Foods datasets, suppliers_v2.csv, and expected_issues.json."""
    target_dir = output_dir or SAMPLE_DATASETS_DIR
    target_manifest = manifest_path or EXPECTED_ISSUES_PATH
    target_dir.mkdir(parents=True, exist_ok=True)
    target_manifest.parent.mkdir(parents=True, exist_ok=True)

    rng = random.Random(SEED)

    suppliers_v2_df = _build_suppliers_v2(rng)
    suppliers_v1_df = _build_suppliers_v1(suppliers_v2_df)
    categories_df = _build_product_categories()
    products_df, products_notes_df = _build_products(rng)
    ingredients_df = _build_ingredients()
    plants_df = _build_manufacturing_plants()
    sup_ing_df = _build_supplier_ingredient_mapping(rng)
    prod_ing_df = _build_product_ingredient_mapping()
    customers_df = _build_customers()
    sales_df = _build_sales_transactions(rng)
    batches_df = _build_production_batches()

    created_files: list[Path] = []

    csv_outputs = {
        "suppliers.csv": suppliers_v1_df,
        "suppliers_v2.csv": suppliers_v2_df,
        "product_categories.csv": categories_df,
        "ingredients.csv": ingredients_df,
        "manufacturing_plants.csv": plants_df,
        "supplier_ingredient_mapping.csv": sup_ing_df,
        "customers.csv": customers_df,
        "sales_transactions.csv": sales_df,
    }
    for fname, df in csv_outputs.items():
        fpath = target_dir / fname
        df.to_csv(fpath, index=False)
        created_files.append(fpath)

    xlsx_outputs = {
        "products.xlsx": {"Products_Master": products_df, "Notes": products_notes_df},
        "product_ingredient_mapping.xlsx": {"BOM_Mappings": prod_ing_df},
        "production_batches.xlsx": {"Batches": batches_df},
    }
    for fname, sheets in xlsx_outputs.items():
        fpath = target_dir / fname
        _write_xlsx_sheets(fpath, sheets)
        created_files.append(fpath)

    manifest = _build_expected_issues_manifest()
    target_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return created_files, target_manifest


if __name__ == "__main__":
    files, manifest_file = generate_all_sample_data()
    print(f"Generated {len(files)} synthetic SnackSphere Foods datasets in: {SAMPLE_DATASETS_DIR}")
    print(f"Generated expected issues manifest at: {manifest_file}")
