"""Isolated SnackSphere Foods demo workspace service (strictly separated from production DB)."""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.config import (
    DATA_DIR,
    DB_PATH,
    DEFAULT_MANDATORY_METADATA_FIELDS,
    DEFAULT_SCORING_THRESHOLDS,
    DEFAULT_SCORING_WEIGHTS,
    SAMPLE_DATASETS_DIR,
    SCHEMA_PATH,
)
from core.exceptions import AuthorizationError
from core.security import has_permission
from db.connection import get_connection, transaction
from db.migrations import apply_migrations
from engines.quality import DEFAULT_QUALITY_RULES
from services.classification_service import classify_and_save_dataset, confirm_classification
from services.dataset_service import ingest_and_profile_file
from services.metadata_service import approve_metadata, propose_or_update_metadata
from services.migration_service import assess_migration_readiness
from services.quality_service import run_quality_assessment
from services.relationship_service import confirm_relationship, discover_and_stage_relationships

DEMO_WORKSPACE_DIR: Path = DATA_DIR / "demo_workspace"
DEMO_DB_PATH: Path = DEMO_WORKSPACE_DIR / "databridge_demo.db"
DEMO_UPLOADS_DIR: Path = DEMO_WORKSPACE_DIR / "raw_uploads"

DEMO_DATASET_SPECS: tuple[tuple[str, str, str | None, bool], ...] = (
    ("suppliers.csv", "Suppliers", None, False),
    ("suppliers_v2.csv", "Suppliers", None, True),
    ("products.xlsx", "Products", "Products_Master", False),
    ("ingredients.csv", "Ingredients", None, False),
    ("manufacturing_plants.csv", "Manufacturing Plants", None, False),
    ("product_categories.csv", "Product Categories", None, False),
    ("supplier_ingredient_mapping.csv", "Supplier-Ingredient Mapping", None, False),
    ("product_ingredient_mapping.xlsx", "Product-Ingredient Mapping", "BOM_Mappings", False),
    ("customers.csv", "Customers", None, False),
    ("sales_transactions.csv", "Sales Transactions", None, False),
    ("production_batches.xlsx", "Production Batches", "Batches", False),
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_demo_workspace_status(demo_db_path: Path = DEMO_DB_PATH) -> dict[str, Any]:
    """Return whether the isolated SnackSphere demo database is initialized and populated."""
    if not demo_db_path.exists():
        return {"exists": False, "dataset_count": 0, "db_path": str(demo_db_path)}
    conn = get_connection(demo_db_path)
    try:
        cnt = int(conn.execute("SELECT COUNT(*) FROM datasets WHERE is_current = 1").fetchone()[0])
    except Exception:
        cnt = 0
    finally:
        conn.close()
    return {"exists": True, "dataset_count": cnt, "db_path": str(demo_db_path)}


def initialize_demo_workspace(
    *,
    actor_user_id: int,
    source_db_path: Path = DB_PATH,
    demo_db_path: Path = DEMO_DB_PATH,
    demo_uploads_dir: Path = DEMO_UPLOADS_DIR,
) -> dict[str, Any]:
    """Explicitly build an isolated SnackSphere Foods demo workspace without touching production data.

    Existing user accounts (including their existing salted PBKDF2 password hashes) are copied
    into the isolated demo DB so the signed-in user works seamlessly in the demo workspace without
    any hardcoded credentials or env-var dependency.
    """
    src_conn = get_connection(source_db_path)
    try:
        actor = src_conn.execute("SELECT * FROM users WHERE user_id = ?", (actor_user_id,)).fetchone()
        if actor is None or int(actor["is_active"]) != 1:
            raise AuthorizationError("Active authenticated user account is required.")
        if not has_permission(actor["role"], "upload"):
            raise AuthorizationError(f"Role '{actor['role']}' is not authorized to initialize the demo workspace.")
        user_rows = [dict(r) for r in src_conn.execute("SELECT * FROM users ORDER BY user_id ASC").fetchall()]
        steward_row = next((u for u in user_rows if u["role"] in ("Data Steward", "Admin")), dict(actor))
    finally:
        src_conn.close()

    if demo_db_path.exists():
        demo_db_path.unlink()
    if demo_uploads_dir.exists():
        shutil.rmtree(demo_uploads_dir, ignore_errors=True)

    demo_db_path.parent.mkdir(parents=True, exist_ok=True)
    demo_uploads_dir.mkdir(parents=True, exist_ok=True)

    import json

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    now = _utc_now_iso()
    with transaction(demo_db_path) as conn:
        conn.executescript(schema_sql)
        apply_migrations(conn)
        conn.execute("PRAGMA foreign_keys = ON;")

        for key, val in (
            ("weights", json.dumps(DEFAULT_SCORING_WEIGHTS)),
            ("thresholds", json.dumps(DEFAULT_SCORING_THRESHOLDS)),
            ("metadata_required_fields", json.dumps(list(DEFAULT_MANDATORY_METADATA_FIELDS))),
        ):
            conn.execute(
                "INSERT OR IGNORE INTO scoring_config (config_key, config_value_json, updated_by, updated_at) VALUES (?, ?, NULL, ?)",
                (key, val, now),
            )
        for rule in DEFAULT_QUALITY_RULES:
            conn.execute(
                """
                INSERT OR IGNORE INTO quality_rules (
                    rule_id, rule_name, dimension, description, rule_type,
                    default_severity, is_enabled, config_json, updated_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    rule.rule_id,
                    rule.rule_name,
                    rule.dimension,
                    rule.description,
                    rule.rule_type,
                    rule.default_severity,
                    1 if rule.is_enabled else 0,
                    json.dumps(rule.config),
                    now,
                ),
            )
        for u in user_rows:
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, role, department, password_hash, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    u["user_id"],
                    u["username"],
                    u["full_name"],
                    u["role"],
                    u["department"],
                    u["password_hash"],
                    u["is_active"],
                    u["created_at"],
                ),
            )

    ingested_ids: dict[str, int] = {}
    for fname, lname, sheet, is_v2 in DEMO_DATASET_SPECS:
        res = ingest_and_profile_file(
            SAMPLE_DATASETS_DIR / fname,
            logical_name=lname,
            sheet_name=sheet,
            confirm_new_version=is_v2,
            is_demo_data=True,
            uploaded_by=int(actor["user_id"]),
            db_path=demo_db_path,
            uploads_dir=demo_uploads_dir,
        )
        ingested_ids[fname] = res.dataset_id
        classify_and_save_dataset(res.dataset_id, actor_user_id=int(actor["user_id"]), db_path=demo_db_path)

    # Discover candidate relationships; confirm subset cleanly for realistic Steward demo workflow
    candidates = discover_and_stage_relationships(actor_user_id=int(actor["user_id"]), db_path=demo_db_path)
    steward_id = int(steward_row["user_id"])
    for rel in candidates[:-2]:
        confirm_relationship(
            int(rel["relationship_id"]),
            reviewer_id=steward_id,
            reason="[DEMO DATA] Confirmed SnackSphere enterprise key link",
            db_path=demo_db_path,
        )

    # Govern Suppliers v2 metadata as a healthy showcase example while leaving others realistic
    sup_v2_id = ingested_ids["suppliers_v2.csv"]
    propose_or_update_metadata(
        sup_v2_id,
        actor_user_id=int(actor["user_id"]),
        updates={
            "description": "[DEMO DATA] Remediated SnackSphere global supplier master (v2).",
            "technical_description": "Deduplicated supplier entities with standardized ISO countries.",
            "business_domain": "Procurement",
            "subdomain": "Direct Materials",
            "business_owner": "Elena Vance",
            "technical_owner": "MDM Platform Engineering",
            "data_steward": "Marcus Chen",
            "source_system": "SnackSphere Procurement CSV",
            "target_system": "SnackSphere S/4HANA ERP",
            "sensitivity": "Internal",
            "dataset_status": "Active",
        },
        submit_for_review=True,
        db_path=demo_db_path,
    )
    approve_metadata(sup_v2_id, reviewer_id=steward_id, db_path=demo_db_path)
    confirm_classification(sup_v2_id, reviewer_id=steward_id, db_path=demo_db_path)

    for did in ingested_ids.values():
        run_quality_assessment(did, actor_user_id=int(actor["user_id"]), db_path=demo_db_path)
        assess_migration_readiness(did, actor_user_id=int(actor["user_id"]), db_path=demo_db_path)

    return {
        "demo_db_path": str(demo_db_path),
        "datasets_loaded": len(ingested_ids),
        "relationships_discovered": len(candidates),
    }
