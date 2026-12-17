"""Parameterized SQLite repository functions for DataBridge."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from core.config import DEFAULT_MANDATORY_METADATA_FIELDS, DEFAULT_SCORING_THRESHOLDS, DEFAULT_SCORING_WEIGHTS
from engines.metadata_catalogue import TRACKED_DATASET_METADATA_FIELDS, calculate_metadata_completeness, is_field_populated
from engines.migration_readiness import MigrationReadinessResult
from engines.profiler import ColumnProfile
from engines.quality import DEFAULT_QUALITY_RULES, QualityAssessmentResult


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    """Convert a sqlite3.Row to a plain dictionary."""
    return dict(row) if row is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Convert a list of sqlite3.Row objects to plain dictionaries."""
    return [dict(r) for r in rows]


def get_user_by_username(conn: sqlite3.Connection, username: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return row_to_dict(row)


def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return row_to_dict(row)


def list_users_public(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return active/inactive user roster without exposing password hashes."""
    rows = conn.execute(
        """
        SELECT user_id, username, full_name, role, department, is_active, created_at
        FROM users
        ORDER BY user_id ASC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def get_logical_dataset_by_name(conn: sqlite3.Connection, logical_name: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM logical_datasets WHERE LOWER(logical_name) = LOWER(?)",
        (logical_name.strip(),),
    ).fetchone()
    return row_to_dict(row)


def get_logical_dataset_by_id(conn: sqlite3.Connection, logical_dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM logical_datasets WHERE logical_dataset_id = ?",
        (logical_dataset_id,),
    ).fetchone()
    return row_to_dict(row)


def next_dataset_code(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(logical_dataset_id), 0) AS max_id FROM logical_datasets").fetchone()
    next_num = int(row["max_id"]) + 1
    return f"DS-{next_num:04d}"


def create_logical_dataset(
    conn: sqlite3.Connection,
    logical_name: str,
    created_at: str,
) -> dict[str, Any]:
    code = next_dataset_code(conn)
    cur = conn.execute(
        """
        INSERT INTO logical_datasets (dataset_code, logical_name, current_version_id, created_at)
        VALUES (?, ?, NULL, ?)
        """,
        (code, logical_name.strip(), created_at),
    )
    return {
        "logical_dataset_id": int(cur.lastrowid),
        "dataset_code": code,
        "logical_name": logical_name.strip(),
    }


def mark_prior_versions_non_current(conn: sqlite3.Connection, logical_dataset_id: int) -> None:
    conn.execute(
        "UPDATE datasets SET is_current = 0 WHERE logical_dataset_id = ?",
        (logical_dataset_id,),
    )


def update_current_version_pointer(
    conn: sqlite3.Connection,
    logical_dataset_id: int,
    dataset_id: int,
) -> None:
    conn.execute(
        "UPDATE logical_datasets SET current_version_id = ? WHERE logical_dataset_id = ?",
        (dataset_id, logical_dataset_id),
    )


def insert_dataset_version(
    conn: sqlite3.Connection,
    *,
    logical_dataset_id: int,
    version_number: int,
    parent_version_id: int | None,
    original_filename: str,
    stored_filepath: str,
    file_extension: str,
    sheet_name: str | None,
    file_size_bytes: int,
    file_hash_sha256: str,
    row_count: int,
    column_count: int,
    business_key_columns: list[str],
    is_demo_data: bool,
    uploaded_by: int | None,
    uploaded_at: str,
    last_profiled_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO datasets (
            logical_dataset_id, version_number, parent_version_id, original_filename,
            stored_filepath, file_extension, sheet_name, file_size_bytes,
            file_hash_sha256, row_count, column_count, business_key_columns_json,
            is_current, is_demo_data, uploaded_by, uploaded_at, last_profiled_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
        """,
        (
            logical_dataset_id,
            version_number,
            parent_version_id,
            original_filename,
            stored_filepath,
            file_extension,
            sheet_name,
            file_size_bytes,
            file_hash_sha256,
            row_count,
            column_count,
            json.dumps(business_key_columns),
            1 if is_demo_data else 0,
            uploaded_by,
            uploaded_at,
            last_profiled_at,
        ),
    )
    return int(cur.lastrowid)


def get_dataset_by_id(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT d.*, ld.dataset_code, ld.logical_name
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        WHERE d.dataset_id = ?
        """,
        (dataset_id,),
    ).fetchone()
    return row_to_dict(row)


def list_current_datasets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT d.*, ld.dataset_code, ld.logical_name,
               m.business_owner, m.department, m.approval_status, m.dataset_status, m.sensitivity
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN metadata m ON m.dataset_id = d.dataset_id
        WHERE d.is_current = 1
        ORDER BY ld.dataset_code ASC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def list_versions_for_logical_dataset(
    conn: sqlite3.Connection,
    logical_dataset_id: int,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT d.*, ld.dataset_code, ld.logical_name
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        WHERE d.logical_dataset_id = ?
        ORDER BY d.version_number DESC
        """,
        (logical_dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def insert_dataset_columns(
    conn: sqlite3.Connection,
    dataset_id: int,
    columns: list[ColumnProfile],
) -> None:
    for col in columns:
        conn.execute(
            """
            INSERT INTO dataset_columns (
                dataset_id, column_order, column_name, detected_dtype, semantic_type,
                total_count, non_null_count, missing_count, missing_pct,
                unique_count, duplicate_freq, min_value, max_value,
                is_empty_column, is_constant_column, is_potential_id,
                is_business_key, key_order, is_required,
                example_format, business_description
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dataset_id,
                col.column_order,
                col.column_name,
                col.detected_dtype,
                col.semantic_type,
                col.total_count,
                col.non_null_count,
                col.missing_count,
                col.missing_pct,
                col.unique_count,
                col.duplicate_freq,
                col.min_value,
                col.max_value,
                1 if col.is_empty_column else 0,
                1 if col.is_constant_column else 0,
                1 if col.is_potential_id else 0,
                1 if col.is_business_key else 0,
                col.key_order,
                1 if col.is_required else 0,
                col.example_format,
                col.business_description,
            ),
        )


def get_dataset_columns(conn: sqlite3.Connection, dataset_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM dataset_columns
        WHERE dataset_id = ?
        ORDER BY column_order ASC
        """,
        (dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def update_column_dictionary_entry(
    conn: sqlite3.Connection,
    column_id: int,
    business_description: str,
    is_required: bool,
    updated_by: int | None,
    updated_at: str,
) -> dict[str, Any] | None:
    conn.execute(
        """
        UPDATE dataset_columns
        SET business_description = ?,
            is_required = ?,
            description_updated_by = ?,
            description_updated_at = ?
        WHERE column_id = ?
        """,
        (business_description.strip(), 1 if is_required else 0, updated_by, updated_at, column_id),
    )
    row = conn.execute("SELECT * FROM dataset_columns WHERE column_id = ?", (column_id,)).fetchone()
    return row_to_dict(row)


def update_dataset_business_keys(
    conn: sqlite3.Connection,
    dataset_id: int,
    key_columns: list[str],
) -> None:
    conn.execute(
        "UPDATE datasets SET business_key_columns_json = ? WHERE dataset_id = ?",
        (json.dumps(key_columns), dataset_id),
    )
    conn.execute(
        "UPDATE dataset_columns SET is_business_key = 0, key_order = NULL WHERE dataset_id = ?",
        (dataset_id,),
    )
    for order_idx, col_name in enumerate(key_columns, start=1):
        conn.execute(
            """
            UPDATE dataset_columns
            SET is_business_key = 1, key_order = ?, is_required = 1
            WHERE dataset_id = ? AND column_name = ?
            """,
            (order_idx, dataset_id, col_name),
        )


def get_metadata(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM metadata WHERE dataset_id = ?", (dataset_id,)).fetchone()
    return row_to_dict(row)


def get_metadata_required_fields(conn: sqlite3.Connection) -> list[str]:
    row = conn.execute(
        "SELECT config_value_json FROM scoring_config WHERE config_key = 'metadata_required_fields'"
    ).fetchone()
    if row is None:
        return list(DEFAULT_MANDATORY_METADATA_FIELDS)
    return list(json.loads(row["config_value_json"]))


def insert_metadata_history(
    conn: sqlite3.Connection,
    *,
    metadata_id: int,
    dataset_id: int,
    event_type: str,
    approval_status: str,
    changed_fields: list[str],
    snapshot: dict[str, Any],
    actor_user_id: int | None,
    reason: str | None,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO metadata_history (
            metadata_id, dataset_id, event_type, approval_status,
            changed_fields_json, snapshot_json, actor_user_id, reason, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            metadata_id,
            dataset_id,
            event_type,
            approval_status,
            json.dumps(changed_fields),
            json.dumps(snapshot),
            actor_user_id,
            reason,
            created_at,
        ),
    )


def insert_or_inherit_metadata(
    conn: sqlite3.Connection,
    *,
    dataset_id: int,
    parent_version_id: int | None,
    is_demo_data: bool,
    updated_by: int | None,
    updated_at: str,
) -> None:
    parent_meta = get_metadata(conn, parent_version_id) if parent_version_id is not None else None
    req_fields = get_metadata_required_fields(conn)
    if parent_meta is not None:
        payload = {
            "description": parent_meta["description"],
            "technical_description": parent_meta.get("technical_description", ""),
            "business_domain": parent_meta.get("business_domain", "Unassigned"),
            "subdomain": parent_meta.get("subdomain", ""),
            "business_owner": parent_meta["business_owner"],
            "technical_owner": parent_meta.get("technical_owner", "Unassigned"),
            "data_steward": parent_meta.get("data_steward", "Unassigned"),
            "department": parent_meta["department"],
            "source_system": parent_meta["source_system"],
            "target_system": parent_meta.get("target_system", "Target ERP"),
            "refresh_frequency": parent_meta["refresh_frequency"],
            "sensitivity": parent_meta["sensitivity"],
            "retention_policy": parent_meta.get("retention_policy", ""),
            "dataset_status": parent_meta["dataset_status"],
            "migration_notes": parent_meta.get("migration_notes", ""),
        }
        inherited_fields = [
            f for f in TRACKED_DATASET_METADATA_FIELDS if is_field_populated(payload.get(f))
        ]
        event_type = "INHERITED"
    else:
        payload = {
            "description": "[DEMO DATA] Synthetic SnackSphere Foods dataset." if is_demo_data else "",
            "technical_description": "",
            "business_domain": "Food Manufacturing & Supply Chain" if is_demo_data else "Unassigned",
            "subdomain": "",
            "business_owner": "Unassigned",
            "technical_owner": "Unassigned",
            "data_steward": "Unassigned",
            "department": "Master Data Management" if is_demo_data else "Unassigned",
            "source_system": "SnackSphere Demo Generator" if is_demo_data else "Manual Upload",
            "target_system": "SnackSphere S/4HANA ERP" if is_demo_data else "Target ERP",
            "refresh_frequency": "Ad-hoc",
            "sensitivity": "Internal",
            "retention_policy": "",
            "dataset_status": "Active",
            "migration_notes": "",
        }
        inherited_fields = []
        event_type = "CREATED"

    comp = calculate_metadata_completeness(payload, req_fields)
    cur = conn.execute(
        """
        INSERT INTO metadata (
            dataset_id, description, technical_description, business_domain, subdomain,
            business_owner, technical_owner, data_steward, department, source_system,
            target_system, refresh_frequency, sensitivity, retention_policy,
            approval_status, dataset_status, migration_notes, metadata_completeness_score,
            inherited_fields_json, edited_fields_json, rejection_reason,
            approved_by, approved_at, created_at, updated_by, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Draft', ?, ?, ?, ?, '[]', NULL, NULL, NULL, ?, ?, ?)
        """,
        (
            dataset_id,
            payload["description"],
            payload["technical_description"],
            payload["business_domain"],
            payload["subdomain"],
            payload["business_owner"],
            payload["technical_owner"],
            payload["data_steward"],
            payload["department"],
            payload["source_system"],
            payload["target_system"],
            payload["refresh_frequency"],
            payload["sensitivity"],
            payload["retention_policy"],
            payload["dataset_status"],
            payload["migration_notes"],
            comp.completeness_score,
            json.dumps(inherited_fields),
            updated_at,
            updated_by,
            updated_at,
        ),
    )
    meta_id = int(cur.lastrowid)
    insert_metadata_history(
        conn,
        metadata_id=meta_id,
        dataset_id=dataset_id,
        event_type=event_type,
        approval_status="Draft",
        changed_fields=inherited_fields,
        snapshot=payload,
        actor_user_id=updated_by,
        reason="Inherited from previous dataset version" if parent_meta is not None else "Initial dataset metadata created",
        created_at=updated_at,
    )


def insert_audit_log(
    conn: sqlite3.Connection,
    *,
    user_id: int | None,
    action_type: str,
    entity_type: str,
    entity_id: str,
    summary: str,
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (user_id, action_type, entity_type, entity_id, summary, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (user_id, action_type, entity_type, entity_id, summary, created_at),
    )


def list_audit_logs(conn: sqlite3.Connection, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT a.*, u.username
        FROM audit_logs a
        LEFT JOIN users u ON u.user_id = a.user_id
        ORDER BY a.log_id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return rows_to_dicts(rows)


def get_relationship_summary(conn: sqlite3.Connection, dataset_id: int) -> dict[str, int]:
    """Return active incoming/outgoing relationship counts for a dataset."""
    inc = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM relationships
        WHERE parent_dataset_id = ?
          AND validation_status IN ('Confirmed Valid', 'Broken / Orphans Found')
        """,
        (dataset_id,),
    ).fetchone()
    out = conn.execute(
        """
        SELECT COUNT(*) AS cnt FROM relationships
        WHERE child_dataset_id = ?
          AND validation_status IN ('Confirmed Valid', 'Broken / Orphans Found')
        """,
        (dataset_id,),
    ).fetchone()
    return {
        "incoming_count": int(inc["cnt"]) if inc else 0,
        "outgoing_count": int(out["cnt"]) if out else 0,
    }


def get_classification(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT c.*, u.username AS reviewer_username, u.full_name AS reviewer_name
        FROM classifications c
        LEFT JOIN users u ON u.user_id = c.reviewer_id
        WHERE c.dataset_id = ?
        """,
        (dataset_id,),
    ).fetchone()
    return row_to_dict(row)


def list_current_classifications(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT ld.dataset_code, ld.logical_name, d.dataset_id, d.version_number,
               c.classification_id, c.recommended_category, c.final_category,
               c.confidence_score, c.review_status, c.engine_version,
               c.reviewer_id, c.reviewed_at, c.override_reason, c.updated_at,
               u.username AS reviewer_username
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN classifications c ON c.dataset_id = d.dataset_id
        LEFT JOIN users u ON u.user_id = c.reviewer_id
        WHERE d.is_current = 1
        ORDER BY ld.dataset_code ASC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def upsert_classification_recommendation(
    conn: sqlite3.Connection,
    *,
    dataset_id: int,
    recommended_category: str,
    confidence_score: float,
    category_scores_json: str,
    evidence_json: str,
    explanation: str,
    engine_version: str,
    now: str,
) -> dict[str, Any]:
    """Insert or refresh an AI classification recommendation (always Pending Review)."""
    existing = conn.execute(
        "SELECT classification_id FROM classifications WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()

    if existing is None:
        cur = conn.execute(
            """
            INSERT INTO classifications (
                dataset_id, recommended_category, final_category, confidence_score,
                category_scores_json, evidence_json, explanation, engine_version,
                review_status, reviewer_id, reviewed_at, override_reason,
                created_at, updated_at
            )
            VALUES (?, ?, NULL, ?, ?, ?, ?, ?, 'Pending Review', NULL, NULL, NULL, ?, ?)
            """,
            (
                dataset_id,
                recommended_category,
                confidence_score,
                category_scores_json,
                evidence_json,
                explanation,
                engine_version,
                now,
                now,
            ),
        )
        classification_id = int(cur.lastrowid)
        event_type = "RECOMMENDED"
    else:
        classification_id = int(existing["classification_id"])
        conn.execute(
            """
            UPDATE classifications
            SET recommended_category = ?,
                final_category = NULL,
                confidence_score = ?,
                category_scores_json = ?,
                evidence_json = ?,
                explanation = ?,
                engine_version = ?,
                review_status = 'Pending Review',
                reviewer_id = NULL,
                reviewed_at = NULL,
                override_reason = NULL,
                updated_at = ?
            WHERE classification_id = ?
            """,
            (
                recommended_category,
                confidence_score,
                category_scores_json,
                evidence_json,
                explanation,
                engine_version,
                now,
                classification_id,
            ),
        )
        event_type = "REASSESSED"

    conn.execute(
        """
        INSERT INTO classification_history (
            classification_id, dataset_id, event_type, recommended_category,
            final_category, confidence_score, category_scores_json, evidence_json,
            explanation, engine_version, review_status, reviewer_id, override_reason, created_at
        )
        VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'Pending Review', NULL, NULL, ?)
        """,
        (
            classification_id,
            dataset_id,
            event_type,
            recommended_category,
            confidence_score,
            category_scores_json,
            evidence_json,
            explanation,
            engine_version,
            now,
        ),
    )
    return get_classification(conn, dataset_id)  # type: ignore[return-value]


def update_classification_decision(
    conn: sqlite3.Connection,
    *,
    dataset_id: int,
    review_status: str,
    final_category: str | None,
    reviewer_id: int,
    override_reason: str | None,
    now: str,
) -> dict[str, Any]:
    """Persist a human governance decision and append an immutable history entry."""
    existing = conn.execute(
        "SELECT * FROM classifications WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()
    if existing is None:
        raise ValueError(f"No classification found for dataset_id={dataset_id}")

    event_map = {
        "Confirmed": "CONFIRMED",
        "Overridden": "OVERRIDDEN",
        "Rejected": "REJECTED",
    }
    event_type = event_map[review_status]

    conn.execute(
        """
        UPDATE classifications
        SET review_status = ?,
            final_category = ?,
            reviewer_id = ?,
            reviewed_at = ?,
            override_reason = ?,
            updated_at = ?
        WHERE classification_id = ?
        """,
        (
            review_status,
            final_category,
            reviewer_id,
            now,
            override_reason,
            now,
            existing["classification_id"],
        ),
    )
    conn.execute(
        """
        INSERT INTO classification_history (
            classification_id, dataset_id, event_type, recommended_category,
            final_category, confidence_score, category_scores_json, evidence_json,
            explanation, engine_version, review_status, reviewer_id, override_reason, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            existing["classification_id"],
            dataset_id,
            event_type,
            existing["recommended_category"],
            final_category,
            existing["confidence_score"],
            existing["category_scores_json"],
            existing["evidence_json"],
            existing["explanation"],
            existing["engine_version"],
            review_status,
            reviewer_id,
            override_reason,
            now,
        ),
    )
    return get_classification(conn, dataset_id)  # type: ignore[return-value]


def get_classification_history(conn: sqlite3.Connection, dataset_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS reviewer_username
        FROM classification_history h
        LEFT JOIN users u ON u.user_id = h.reviewer_id
        WHERE h.dataset_id = ?
        ORDER BY h.history_id ASC
        """,
        (dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def get_scoring_config(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Fetch weights and thresholds from scoring_config with defaults fallback."""
    rows = conn.execute("SELECT config_key, config_value_json FROM scoring_config").fetchall()
    cfg = {
        "weights": dict(DEFAULT_SCORING_WEIGHTS),
        "thresholds": dict(DEFAULT_SCORING_THRESHOLDS),
    }
    for r in rows:
        if r["config_key"] in cfg:
            cfg[r["config_key"]] = json.loads(r["config_value_json"])
    return cfg


def update_scoring_config(
    conn: sqlite3.Connection,
    *,
    config_key: str,
    config_value: dict[str, Any],
    updated_by: int | None,
    updated_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO scoring_config (config_key, config_value_json, updated_by, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(config_key) DO UPDATE SET
            config_value_json = excluded.config_value_json,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (config_key, json.dumps(config_value), updated_by, updated_at),
    )


def ensure_default_quality_rules(conn: sqlite3.Connection, now: str) -> None:
    for rule in DEFAULT_QUALITY_RULES:
        conn.execute(
            """
            INSERT OR IGNORE INTO quality_rules (
                rule_id, rule_name, dimension, description, rule_type,
                default_severity, is_enabled, config_json, updated_by, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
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


def list_quality_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM quality_rules ORDER BY dimension, rule_id").fetchall()
    return rows_to_dicts(rows)


def get_quality_rule(conn: sqlite3.Connection, rule_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM quality_rules WHERE rule_id = ?", (rule_id,)).fetchone()
    return row_to_dict(row)


def update_quality_rule(
    conn: sqlite3.Connection,
    *,
    rule_id: str,
    is_enabled: bool,
    default_severity: str,
    config_json: str,
    updated_by: int | None,
    updated_at: str,
) -> dict[str, Any] | None:
    conn.execute(
        """
        UPDATE quality_rules
        SET is_enabled = ?,
            default_severity = ?,
            config_json = ?,
            updated_by = ?,
            updated_at = ?
        WHERE rule_id = ?
        """,
        (1 if is_enabled else 0, default_severity, config_json, updated_by, updated_at, rule_id),
    )
    return get_quality_rule(conn, rule_id)


def list_confirmed_child_relationships(
    conn: sqlite3.Connection,
    child_dataset_id: int,
) -> list[dict[str, Any]]:
    """Return ONLY active confirmed relationships (never Pending Confirmation or Rejected)."""
    rows = conn.execute(
        """
        SELECT r.*,
               pd.stored_filepath AS parent_stored_filepath,
               pd.sheet_name AS parent_sheet_name,
               pld.logical_name AS parent_dataset_name
        FROM relationships r
        JOIN datasets pd ON pd.dataset_id = r.parent_dataset_id
        JOIN logical_datasets pld ON pld.logical_dataset_id = pd.logical_dataset_id
        WHERE r.child_dataset_id = ?
          AND r.validation_status IN ('Confirmed Valid', 'Broken / Orphans Found')
        ORDER BY r.relationship_id ASC
        """,
        (child_dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def _deterministic_issue_id(dataset_id: int, rule_id: str, column_name: str | None) -> str:
    col_slug = re.sub(r"[^A-Za-z0-9]+", "_", column_name or "ROW").strip("_").upper()
    return f"ISS-DS{dataset_id:04d}-{rule_id}-{col_slug}"


def save_quality_assessment(
    conn: sqlite3.Connection,
    *,
    assessment: QualityAssessmentResult,
    assessed_by: int | None,
    assessed_at: str,
) -> int:
    """Persist quality assessment snapshot, dimension results, rule results, and detected issues."""
    cur = conn.execute(
        """
        INSERT INTO quality_assessments (
            dataset_id, completeness_score, uniqueness_score, validity_score,
            consistency_score, referential_score, overall_quality_score,
            readiness_tier, total_rows, total_issues_count, critical_issues_count,
            weights_snapshot_json, evidence_json, assessed_by, assessed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            assessment.dataset_id,
            assessment.completeness_score,
            assessment.uniqueness_score,
            assessment.validity_score,
            assessment.consistency_score,
            assessment.referential_score,
            assessment.overall_quality_score,
            assessment.readiness_tier,
            assessment.total_rows,
            assessment.total_issues_count,
            assessment.critical_issues_count,
            json.dumps(assessment.weights_snapshot),
            json.dumps(assessment.evidence),
            assessed_by,
            assessed_at,
        ),
    )
    assessment_id = int(cur.lastrowid)

    for dim_res in assessment.dimensions.values():
        conn.execute(
            """
            INSERT INTO quality_dimension_results (
                assessment_id, dataset_id, dimension, score, assessment_status,
                total_evaluated, passing_count, failing_count, issue_count,
                configured_weight, effective_weight, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                assessment_id,
                assessment.dataset_id,
                dim_res.dimension,
                dim_res.score,
                dim_res.assessment_status,
                dim_res.total_evaluated,
                dim_res.passing_count,
                dim_res.failing_count,
                dim_res.issue_count,
                dim_res.configured_weight,
                dim_res.effective_weight,
                json.dumps(dim_res.evidence),
            ),
        )

    for r_res in assessment.rule_results:
        conn.execute(
            """
            INSERT INTO quality_rule_results (
                assessment_id, dataset_id, rule_id, rule_name, dimension,
                target_columns_json, rule_type, severity, is_enabled,
                evaluation_status, affected_rows, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                assessment_id,
                assessment.dataset_id,
                r_res.rule_id,
                r_res.rule_name,
                r_res.dimension,
                json.dumps(r_res.target_columns),
                r_res.rule_type,
                r_res.severity,
                1 if r_res.is_enabled else 0,
                r_res.evaluation_status,
                r_res.affected_rows,
                json.dumps(r_res.evidence),
            ),
        )

    # Upsert detected issues by deterministic issue_id for this dataset_id;
    # clean out rules that no longer fail on re-assessment of the same dataset_id.
    active_issue_ids: list[str] = []
    for issue in assessment.issues:
        issue_id = _deterministic_issue_id(assessment.dataset_id, issue.rule_id, issue.column_name)
        active_issue_ids.append(issue_id)
        existing = conn.execute(
            "SELECT issue_id FROM data_quality_issues WHERE issue_id = ?",
            (issue_id,),
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO data_quality_issues (
                    issue_id, dataset_id, column_name, dimension, rule_code, rule_name,
                    affected_count, severity, explanation, suggested_correction,
                    evidence_json, affected_row_indices_json, affected_record_keys_json,
                    review_status, reviewed_by, reviewed_at, reviewer_notes, detected_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', NULL, NULL, NULL, ?)
                """,
                (
                    issue_id,
                    assessment.dataset_id,
                    issue.column_name,
                    issue.dimension,
                    issue.rule_id,
                    issue.rule_name,
                    issue.affected_count,
                    issue.severity,
                    issue.explanation,
                    issue.suggested_correction,
                    json.dumps(issue.evidence),
                    json.dumps(issue.affected_row_indices),
                    json.dumps(issue.affected_record_keys),
                    assessed_at,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE data_quality_issues
                SET affected_count = ?,
                    severity = ?,
                    explanation = ?,
                    suggested_correction = ?,
                    evidence_json = ?,
                    affected_row_indices_json = ?,
                    affected_record_keys_json = ?,
                    detected_at = ?
                WHERE issue_id = ?
                """,
                (
                    issue.affected_count,
                    issue.severity,
                    issue.explanation,
                    issue.suggested_correction,
                    json.dumps(issue.evidence),
                    json.dumps(issue.affected_row_indices),
                    json.dumps(issue.affected_record_keys),
                    assessed_at,
                    issue_id,
                ),
            )

    if active_issue_ids:
        placeholders = ",".join("?" for _ in active_issue_ids)
        conn.execute(
            f"DELETE FROM data_quality_issues WHERE dataset_id = ? AND issue_id NOT IN ({placeholders})",
            (assessment.dataset_id, *active_issue_ids),
        )
    else:
        conn.execute("DELETE FROM data_quality_issues WHERE dataset_id = ?", (assessment.dataset_id,))

    return assessment_id


def get_quality_assessment_by_id(conn: sqlite3.Connection, assessment_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT qa.*, u.username AS assessed_by_username
        FROM quality_assessments qa
        LEFT JOIN users u ON u.user_id = qa.assessed_by
        WHERE qa.assessment_id = ?
        """,
        (assessment_id,),
    ).fetchone()
    if row is None:
        return None
    rec = dict(row)
    rec["dimensions"] = rows_to_dicts(
        conn.execute(
            "SELECT * FROM quality_dimension_results WHERE assessment_id = ? ORDER BY dim_result_id",
            (assessment_id,),
        ).fetchall()
    )
    rec["rule_results"] = rows_to_dicts(
        conn.execute(
            "SELECT * FROM quality_rule_results WHERE assessment_id = ? ORDER BY rule_result_id",
            (assessment_id,),
        ).fetchall()
    )
    return rec


def get_latest_quality_assessment(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT assessment_id FROM quality_assessments
        WHERE dataset_id = ?
        ORDER BY assessment_id DESC
        LIMIT 1
        """,
        (dataset_id,),
    ).fetchone()
    if row is None:
        return None
    return get_quality_assessment_by_id(conn, int(row["assessment_id"]))


def list_quality_assessments(conn: sqlite3.Connection, dataset_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT qa.*, u.username AS assessed_by_username
        FROM quality_assessments qa
        LEFT JOIN users u ON u.user_id = qa.assessed_by
        WHERE qa.dataset_id = ?
        ORDER BY qa.assessment_id DESC
        """,
        (dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def list_quality_issues(
    conn: sqlite3.Connection,
    *,
    dataset_id: int | None = None,
    dimension: str | None = None,
    severity: str | None = None,
    review_status: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if dataset_id is not None:
        clauses.append("i.dataset_id = ?")
        params.append(dataset_id)
    if dimension is not None:
        clauses.append("i.dimension = ?")
        params.append(dimension)
    if severity is not None:
        clauses.append("i.severity = ?")
        params.append(severity)
    if review_status is not None:
        clauses.append("i.review_status = ?")
        params.append(review_status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT i.*,
               i.rule_code AS rule_id,
               d.version_number AS dataset_version,
               d.version_number AS version_number,
               d.stored_filepath,
               d.sheet_name,
               ld.dataset_code,
               ld.logical_name AS dataset_name,
               u.username AS reviewer_username
        FROM data_quality_issues i
        JOIN datasets d ON d.dataset_id = i.dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN users u ON u.user_id = i.reviewed_by
        {where_sql}
        ORDER BY
            CASE i.severity
                WHEN 'Critical' THEN 1
                WHEN 'High' THEN 2
                WHEN 'Medium' THEN 3
                WHEN 'Low' THEN 4
                ELSE 5
            END,
            i.affected_count DESC,
            i.issue_id ASC
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def get_quality_issue_by_id(conn: sqlite3.Connection, issue_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT i.*,
               i.rule_code AS rule_id,
               d.version_number AS dataset_version,
               d.version_number AS version_number,
               d.stored_filepath,
               d.sheet_name,
               ld.dataset_code,
               ld.logical_name AS dataset_name,
               u.username AS reviewer_username
        FROM data_quality_issues i
        JOIN datasets d ON d.dataset_id = i.dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN users u ON u.user_id = i.reviewed_by
        WHERE i.issue_id = ?
        """,
        (issue_id,),
    ).fetchone()
    return row_to_dict(row)


def update_issue_review(
    conn: sqlite3.Connection,
    *,
    issue_id: str,
    new_status: str,
    reviewer_id: int,
    reviewer_notes: str | None,
    reviewed_at: str,
) -> dict[str, Any]:
    existing = conn.execute(
        "SELECT issue_id, dataset_id, review_status FROM data_quality_issues WHERE issue_id = ?",
        (issue_id,),
    ).fetchone()
    if existing is None:
        raise ValueError(f"Issue '{issue_id}' not found.")

    prev_status = existing["review_status"]
    conn.execute(
        """
        UPDATE data_quality_issues
        SET review_status = ?,
            reviewed_by = ?,
            reviewed_at = ?,
            reviewer_notes = ?
        WHERE issue_id = ?
        """,
        (new_status, reviewer_id, reviewed_at, reviewer_notes, issue_id),
    )
    conn.execute(
        """
        INSERT INTO issue_review_history (
            issue_id, dataset_id, previous_status, new_status,
            reviewer_id, reviewer_notes, reviewed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            issue_id,
            existing["dataset_id"],
            prev_status,
            new_status,
            reviewer_id,
            reviewer_notes,
            reviewed_at,
        ),
    )
    return get_quality_issue_by_id(conn, issue_id)  # type: ignore[return-value]


def get_issue_review_history(conn: sqlite3.Connection, issue_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS reviewer_username
        FROM issue_review_history h
        LEFT JOIN users u ON u.user_id = h.reviewer_id
        WHERE h.issue_id = ?
        ORDER BY h.review_history_id ASC
        """,
        (issue_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def inherit_column_catalogue_attributes(
    conn: sqlite3.Connection,
    *,
    new_dataset_id: int,
    parent_version_id: int,
) -> None:
    """Copy Stage 5 column catalogue metadata for matching column names from prior version."""
    prior_cols = get_dataset_columns(conn, parent_version_id)
    for pc in prior_cols:
        conn.execute(
            """
            UPDATE dataset_columns
            SET business_name = ?,
                technical_description = ?,
                is_primary_key = ?,
                is_foreign_key = ?,
                is_unique_constraint = ?,
                allowed_values_json = ?,
                default_value = ?,
                column_sensitivity = ?,
                validation_notes = ?
            WHERE dataset_id = ? AND column_name = ?
            """,
            (
                pc.get("business_name", ""),
                pc.get("technical_description", ""),
                int(pc.get("is_primary_key", 0)),
                int(pc.get("is_foreign_key", 0)),
                int(pc.get("is_unique_constraint", 0)),
                pc.get("allowed_values_json", "[]"),
                pc.get("default_value"),
                pc.get("column_sensitivity", "Internal"),
                pc.get("validation_notes", ""),
                new_dataset_id,
                pc["column_name"],
            ),
        )


def update_dataset_metadata_fields(
    conn: sqlite3.Connection,
    *,
    dataset_id: int,
    updates: dict[str, Any],
    approval_status: str,
    completeness_score: float,
    inherited_fields: list[str],
    edited_fields: list[str],
    updated_by: int,
    updated_at: str,
    event_type: str,
    reason: str | None = None,
) -> dict[str, Any]:
    allowed_cols = (
        "description",
        "technical_description",
        "business_domain",
        "subdomain",
        "business_owner",
        "technical_owner",
        "data_steward",
        "department",
        "source_system",
        "target_system",
        "refresh_frequency",
        "sensitivity",
        "retention_policy",
        "dataset_status",
        "migration_notes",
    )
    set_parts = [f"{col} = ?" for col in allowed_cols if col in updates]
    params: list[Any] = [updates[col] for col in allowed_cols if col in updates]
    set_parts.extend(
        [
            "approval_status = ?",
            "metadata_completeness_score = ?",
            "inherited_fields_json = ?",
            "edited_fields_json = ?",
            "rejection_reason = NULL",
            "updated_by = ?",
            "updated_at = ?",
        ]
    )
    params.extend(
        [
            approval_status,
            completeness_score,
            json.dumps(sorted(set(inherited_fields))),
            json.dumps(sorted(set(edited_fields))),
            updated_by,
            updated_at,
            dataset_id,
        ]
    )
    conn.execute(f"UPDATE metadata SET {', '.join(set_parts)} WHERE dataset_id = ?", tuple(params))
    updated = get_metadata(conn, dataset_id)
    assert updated is not None
    insert_metadata_history(
        conn,
        metadata_id=int(updated["metadata_id"]),
        dataset_id=dataset_id,
        event_type=event_type,
        approval_status=approval_status,
        changed_fields=sorted(updates.keys()),
        snapshot={k: updated.get(k) for k in TRACKED_DATASET_METADATA_FIELDS},
        actor_user_id=updated_by,
        reason=reason,
        created_at=updated_at,
    )
    return updated


def update_metadata_governance_decision(
    conn: sqlite3.Connection,
    *,
    dataset_id: int,
    approval_status: str,
    reviewer_id: int,
    reason: str | None,
    now: str,
) -> dict[str, Any]:
    event_type = "APPROVED" if approval_status == "Approved" else "REJECTED"
    conn.execute(
        """
        UPDATE metadata
        SET approval_status = ?,
            rejection_reason = ?,
            approved_by = ?,
            approved_at = ?,
            updated_by = ?,
            updated_at = ?
        WHERE dataset_id = ?
        """,
        (
            approval_status,
            reason if approval_status == "Rejected" else None,
            reviewer_id if approval_status == "Approved" else None,
            now if approval_status == "Approved" else None,
            reviewer_id,
            now,
            dataset_id,
        ),
    )
    updated = get_metadata(conn, dataset_id)
    assert updated is not None
    insert_metadata_history(
        conn,
        metadata_id=int(updated["metadata_id"]),
        dataset_id=dataset_id,
        event_type=event_type,
        approval_status=approval_status,
        changed_fields=["approval_status"],
        snapshot={k: updated.get(k) for k in TRACKED_DATASET_METADATA_FIELDS},
        actor_user_id=reviewer_id,
        reason=reason,
        created_at=now,
    )
    return updated


def update_column_catalogue_fields(
    conn: sqlite3.Connection,
    *,
    column_id: int,
    updates: dict[str, Any],
    updated_by: int,
    updated_at: str,
) -> dict[str, Any] | None:
    allowed = {
        "business_name",
        "business_description",
        "technical_description",
        "is_required",
        "is_primary_key",
        "is_foreign_key",
        "is_business_key",
        "is_unique_constraint",
        "allowed_values_json",
        "default_value",
        "column_sensitivity",
        "validation_notes",
    }
    filtered = {k: v for k, v in updates.items() if k in allowed}
    if not filtered:
        row = conn.execute("SELECT * FROM dataset_columns WHERE column_id = ?", (column_id,)).fetchone()
        return row_to_dict(row)
    set_parts = [f"{k} = ?" for k in filtered]
    params = list(filtered.values())
    set_parts.extend(["description_updated_by = ?", "description_updated_at = ?"])
    params.extend([updated_by, updated_at, column_id])
    conn.execute(f"UPDATE dataset_columns SET {', '.join(set_parts)} WHERE column_id = ?", tuple(params))
    row = conn.execute("SELECT * FROM dataset_columns WHERE column_id = ?", (column_id,)).fetchone()
    return row_to_dict(row)


def get_metadata_history(conn: sqlite3.Connection, dataset_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS actor_username
        FROM metadata_history h
        LEFT JOIN users u ON u.user_id = h.actor_user_id
        WHERE h.dataset_id = ?
        ORDER BY h.meta_history_id ASC
        """,
        (dataset_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def search_metadata_catalogue(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    business_domain: str | None = None,
    classification_category: str | None = None,
    business_owner: str | None = None,
    lifecycle_status: str | None = None,
    approval_status: str | None = None,
    current_only: bool = True,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if current_only:
        clauses.append("d.is_current = 1")
    if query:
        like_q = f"%{query.strip()}%"
        clauses.append("(ld.logical_name LIKE ? OR m.description LIKE ? OR ld.dataset_code LIKE ?)")
        params.extend([like_q, like_q, like_q])
    if business_domain:
        clauses.append("m.business_domain = ?")
        params.append(business_domain)
    if classification_category:
        clauses.append("COALESCE(c.final_category, c.recommended_category) = ?")
        params.append(classification_category)
    if business_owner:
        clauses.append("m.business_owner = ?")
        params.append(business_owner)
    if lifecycle_status:
        clauses.append("m.dataset_status = ?")
        params.append(lifecycle_status)
    if approval_status:
        clauses.append("m.approval_status = ?")
        params.append(approval_status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT d.dataset_id, d.logical_dataset_id, d.version_number, d.row_count, d.column_count,
               d.is_current, d.uploaded_at, ld.dataset_code, ld.logical_name,
               m.*, COALESCE(c.final_category, c.recommended_category) AS classification_category,
               c.review_status AS classification_status
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN metadata m ON m.dataset_id = d.dataset_id
        LEFT JOIN classifications c ON c.dataset_id = d.dataset_id
        {where_sql}
        ORDER BY ld.dataset_code ASC, d.version_number DESC
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def upsert_relationship(
    conn: sqlite3.Connection,
    *,
    parent_dataset_id: int,
    parent_column: str,
    child_dataset_id: int,
    child_column: str,
    relationship_type: str,
    suggested_cardinality: str,
    validation_status: str,
    confidence_score: float,
    evidence_json: str,
    matched_count: int,
    orphan_count: int,
    missing_parent_keys: int,
    duplicate_parent_keys: int,
    null_fk_count: int,
    non_null_fk_count: int,
    parent_uniqueness_pct: float | None,
    child_fk_completeness_pct: float | None,
    match_rate_pct: float | None,
    type_compatible: bool,
    actor_user_id: int | None,
    now: str,
) -> tuple[int, str | None]:
    existing = conn.execute(
        """
        SELECT relationship_id, validation_status FROM relationships
        WHERE parent_dataset_id = ? AND parent_column = ?
          AND child_dataset_id = ? AND child_column = ?
        """,
        (parent_dataset_id, parent_column, child_dataset_id, child_column),
    ).fetchone()

    if existing is None:
        cur = conn.execute(
            """
            INSERT INTO relationships (
                parent_dataset_id, parent_column, child_dataset_id, child_column,
                relationship_type, suggested_cardinality, validation_status,
                confidence_score, evidence_json, matched_count, orphan_count,
                missing_parent_keys, duplicate_parent_keys, null_fk_count,
                non_null_fk_count, parent_uniqueness_pct, child_fk_completeness_pct,
                match_rate_pct, type_compatible, discovered_by, discovered_at, validated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                parent_dataset_id,
                parent_column,
                child_dataset_id,
                child_column,
                relationship_type,
                suggested_cardinality,
                validation_status,
                confidence_score,
                evidence_json,
                matched_count,
                orphan_count,
                missing_parent_keys,
                duplicate_parent_keys,
                null_fk_count,
                non_null_fk_count,
                parent_uniqueness_pct,
                child_fk_completeness_pct,
                match_rate_pct,
                1 if type_compatible else 0,
                actor_user_id,
                now,
                now,
            ),
        )
        return int(cur.lastrowid), None

    rel_id = int(existing["relationship_id"])
    prev_status = existing["validation_status"]
    conn.execute(
        """
        UPDATE relationships
        SET relationship_type = ?,
            suggested_cardinality = ?,
            confidence_score = ?,
            evidence_json = ?,
            matched_count = ?,
            orphan_count = ?,
            missing_parent_keys = ?,
            duplicate_parent_keys = ?,
            null_fk_count = ?,
            non_null_fk_count = ?,
            parent_uniqueness_pct = ?,
            child_fk_completeness_pct = ?,
            match_rate_pct = ?,
            type_compatible = ?,
            validated_at = ?
        WHERE relationship_id = ?
        """,
        (
            relationship_type,
            suggested_cardinality,
            confidence_score,
            evidence_json,
            matched_count,
            orphan_count,
            missing_parent_keys,
            duplicate_parent_keys,
            null_fk_count,
            non_null_fk_count,
            parent_uniqueness_pct,
            child_fk_completeness_pct,
            match_rate_pct,
            1 if type_compatible else 0,
            now,
            rel_id,
        ),
    )
    return rel_id, prev_status


def update_relationship_governance(
    conn: sqlite3.Connection,
    *,
    relationship_id: int,
    new_status: str,
    confirmed_by: int | None,
    governance_reason: str | None,
    matched_count: int,
    orphan_count: int,
    missing_parent_keys: int,
    duplicate_parent_keys: int,
    null_fk_count: int,
    non_null_fk_count: int,
    parent_uniqueness_pct: float | None,
    child_fk_completeness_pct: float | None,
    match_rate_pct: float | None,
    type_compatible: bool,
    evidence_json: str,
    validated_at: str,
) -> dict[str, Any]:
    conn.execute(
        """
        UPDATE relationships
        SET validation_status = ?,
            confirmed_by = ?,
            governance_reason = ?,
            matched_count = ?,
            orphan_count = ?,
            missing_parent_keys = ?,
            duplicate_parent_keys = ?,
            null_fk_count = ?,
            non_null_fk_count = ?,
            parent_uniqueness_pct = ?,
            child_fk_completeness_pct = ?,
            match_rate_pct = ?,
            type_compatible = ?,
            evidence_json = ?,
            validated_at = ?
        WHERE relationship_id = ?
        """,
        (
            new_status,
            confirmed_by,
            governance_reason,
            matched_count,
            orphan_count,
            missing_parent_keys,
            duplicate_parent_keys,
            null_fk_count,
            non_null_fk_count,
            parent_uniqueness_pct,
            child_fk_completeness_pct,
            match_rate_pct,
            1 if type_compatible else 0,
            evidence_json,
            validated_at,
            relationship_id,
        ),
    )
    return get_relationship_by_id(conn, relationship_id)  # type: ignore[return-value]


def insert_relationship_history(
    conn: sqlite3.Connection,
    *,
    relationship_id: int,
    previous_status: str | None,
    new_status: str,
    actor_user_id: int | None,
    reason: str | None,
    snapshot: dict[str, Any],
    created_at: str,
) -> None:
    conn.execute(
        """
        INSERT INTO relationship_history (
            relationship_id, previous_status, new_status, actor_user_id,
            reason, validation_snapshot_json, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            relationship_id,
            previous_status,
            new_status,
            actor_user_id,
            reason,
            json.dumps(snapshot),
            created_at,
        ),
    )


def get_relationship_by_id(conn: sqlite3.Connection, relationship_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT r.*,
               pld.logical_name AS parent_dataset_name, pd.version_number AS parent_version,
               pd.stored_filepath AS parent_stored_filepath, pd.sheet_name AS parent_sheet_name,
               cld.logical_name AS child_dataset_name, cd.version_number AS child_version,
               cd.stored_filepath AS child_stored_filepath, cd.sheet_name AS child_sheet_name,
               cu.username AS confirmed_by_username
        FROM relationships r
        JOIN datasets pd ON pd.dataset_id = r.parent_dataset_id
        JOIN logical_datasets pld ON pld.logical_dataset_id = pd.logical_dataset_id
        JOIN datasets cd ON cd.dataset_id = r.child_dataset_id
        JOIN logical_datasets cld ON cld.logical_dataset_id = cd.logical_dataset_id
        LEFT JOIN users cu ON cu.user_id = r.confirmed_by
        WHERE r.relationship_id = ?
        """,
        (relationship_id,),
    ).fetchone()
    return row_to_dict(row)


def list_relationships(
    conn: sqlite3.Connection,
    *,
    dataset_id: int | None = None,
    validation_status: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if dataset_id is not None:
        clauses.append("(r.parent_dataset_id = ? OR r.child_dataset_id = ?)")
        params.extend([dataset_id, dataset_id])
    if validation_status is not None:
        clauses.append("r.validation_status = ?")
        params.append(validation_status)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT r.*,
               pld.logical_name AS parent_dataset_name, pd.version_number AS parent_version,
               cld.logical_name AS child_dataset_name, cd.version_number AS child_version,
               cu.username AS confirmed_by_username
        FROM relationships r
        JOIN datasets pd ON pd.dataset_id = r.parent_dataset_id
        JOIN logical_datasets pld ON pld.logical_dataset_id = pd.logical_dataset_id
        JOIN datasets cd ON cd.dataset_id = r.child_dataset_id
        JOIN logical_datasets cld ON cld.logical_dataset_id = cd.logical_dataset_id
        LEFT JOIN users cu ON cu.user_id = r.confirmed_by
        {where_sql}
        ORDER BY r.confidence_score DESC, r.relationship_id ASC
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def get_relationship_history(conn: sqlite3.Connection, relationship_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS actor_username
        FROM relationship_history h
        LEFT JOIN users u ON u.user_id = h.actor_user_id
        WHERE h.relationship_id = ?
        ORDER BY h.rel_history_id ASC
        """,
        (relationship_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def save_migration_readiness_assessment(
    conn: sqlite3.Connection,
    *,
    result: MigrationReadinessResult,
    assessed_by: int,
    assessed_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_readiness_assessments (
            dataset_id, dataset_version, target_system, overall_readiness_score,
            readiness_outcome, blocking_issues_json, warnings_json, required_actions_json,
            evidence_json, assessment_version, assessed_by, assessed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            result.dataset_id,
            result.dataset_version,
            result.target_system,
            result.overall_readiness_score,
            result.readiness_outcome,
            json.dumps(result.blocking_issues),
            json.dumps(result.warnings),
            json.dumps(result.required_actions),
            json.dumps(result.evidence),
            result.assessment_version,
            assessed_by,
            assessed_at,
        ),
    )
    readiness_id = int(cur.lastrowid)

    # Preserve human-governed recommendations on repeated runs; replace only unreviewed 'Open' rows
    existing_governed = {
        (str(r["category"]), str(r["description"]))
        for r in conn.execute(
            """
            SELECT category, description
            FROM migration_recommendations
            WHERE dataset_id = ? AND status IN ('In Progress', 'Completed', 'Accepted Risk')
            """,
            (result.dataset_id,),
        ).fetchall()
    }
    conn.execute(
        "DELETE FROM migration_recommendations WHERE dataset_id = ? AND status = 'Open'",
        (result.dataset_id,),
    )
    for rec in result.recommendations:
        if (rec.category, rec.description) in existing_governed:
            continue
        conn.execute(
            """
            INSERT INTO migration_recommendations (
                readiness_id, dataset_id, category, priority, description,
                reason, evidence_json, suggested_action, status, updated_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?, ?, ?)
            """,
            (
                readiness_id,
                result.dataset_id,
                rec.category,
                rec.priority,
                rec.description,
                rec.reason,
                json.dumps(rec.evidence),
                rec.suggested_action,
                assessed_by,
                assessed_at,
                assessed_at,
            ),
        )
    return readiness_id


def get_migration_readiness_by_id(conn: sqlite3.Connection, readiness_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT mra.*, ld.dataset_code, ld.logical_name AS dataset_name, u.username AS assessed_by_username
        FROM migration_readiness_assessments mra
        JOIN datasets d ON d.dataset_id = mra.dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN users u ON u.user_id = mra.assessed_by
        WHERE mra.readiness_id = ?
        """,
        (readiness_id,),
    ).fetchone()
    return row_to_dict(row)


def get_latest_migration_readiness(conn: sqlite3.Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT readiness_id FROM migration_readiness_assessments WHERE dataset_id = ? ORDER BY readiness_id DESC LIMIT 1",
        (dataset_id,),
    ).fetchone()
    if row is None:
        return None
    return get_migration_readiness_by_id(conn, int(row["readiness_id"]))


def list_migration_recommendations(
    conn: sqlite3.Connection,
    *,
    dataset_id: int | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if dataset_id is not None:
        clauses.append("mr.dataset_id = ?")
        params.append(dataset_id)
    if status is not None:
        clauses.append("mr.status = ?")
        params.append(status)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT mr.*, ld.dataset_code, ld.logical_name AS dataset_name, u.username AS updated_by_username
        FROM migration_recommendations mr
        JOIN datasets d ON d.dataset_id = mr.dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        LEFT JOIN users u ON u.user_id = mr.updated_by
        {where_sql}
        ORDER BY
            CASE mr.priority WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END,
            mr.mig_rec_id ASC
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def update_migration_recommendation_status(
    conn: sqlite3.Connection,
    *,
    mig_rec_id: int,
    new_status: str,
    updated_by: int,
    updated_at: str,
) -> dict[str, Any] | None:
    conn.execute(
        """
        UPDATE migration_recommendations
        SET status = ?, updated_by = ?, updated_at = ?
        WHERE mig_rec_id = ?
        """,
        (new_status, updated_by, updated_at, mig_rec_id),
    )
    row = conn.execute(
        "SELECT * FROM migration_recommendations WHERE mig_rec_id = ?",
        (mig_rec_id,),
    ).fetchone()
    return row_to_dict(row)


def list_all_dataset_versions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return all dataset versions across logical datasets ordered by logical entity and version."""
    rows = conn.execute(
        """
        SELECT d.*, ld.dataset_code, ld.logical_name
        FROM datasets d
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        ORDER BY ld.dataset_code ASC, d.version_number ASC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def list_quality_assessments_chronological(
    conn: sqlite3.Connection,
    logical_dataset_id: int | None = None,
) -> list[dict[str, Any]]:
    """Return persisted quality assessments ordered chronologically across versions and runs."""
    clauses: list[str] = []
    params: list[Any] = []
    if logical_dataset_id is not None:
        clauses.append("d.logical_dataset_id = ?")
        params.append(logical_dataset_id)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT qa.*, d.logical_dataset_id, d.version_number, d.original_filename, d.row_count,
               ld.dataset_code, ld.logical_name
        FROM quality_assessments qa
        JOIN datasets d ON d.dataset_id = qa.dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        {where_sql}
        ORDER BY ld.dataset_code ASC, d.version_number ASC, qa.assessment_id ASC
        """,
        tuple(params),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        aid = int(item["assessment_id"])
        item["dimensions"] = rows_to_dicts(
            conn.execute(
                "SELECT * FROM quality_dimension_results WHERE assessment_id = ? ORDER BY dim_result_id",
                (aid,),
            ).fetchall()
        )
        item["rule_results"] = rows_to_dicts(
            conn.execute(
                "SELECT * FROM quality_rule_results WHERE assessment_id = ? ORDER BY rule_result_id",
                (aid,),
            ).fetchall()
        )
        results.append(item)
    return results


# =============================================================================
# STAGE 8: BACKUP HISTORY, OPERATIONAL TASKS & SYSTEM ALERTS
# =============================================================================


def insert_backup_record(
    conn: sqlite3.Connection,
    *,
    backup_filename: str,
    backup_filepath: str,
    file_size_bytes: int,
    sha256_hash: str,
    integrity_status: str,
    source_db_path: str,
    trigger_type: str,
    status: str,
    notes: str | None,
    created_by: int | None,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO backup_history (
            backup_filename, backup_filepath, file_size_bytes, sha256_hash,
            integrity_status, source_db_path, trigger_type, status, notes, created_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            backup_filename,
            backup_filepath,
            file_size_bytes,
            sha256_hash,
            integrity_status,
            source_db_path,
            trigger_type,
            status,
            notes,
            created_by,
            created_at,
        ),
    )
    return int(cur.lastrowid)


def list_backup_records(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.*, u.username AS created_by_username
        FROM backup_history b
        LEFT JOIN users u ON u.user_id = b.created_by
        ORDER BY b.backup_id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return rows_to_dicts(rows)


def get_backup_record_by_id(conn: sqlite3.Connection, backup_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT b.*, u.username AS created_by_username
        FROM backup_history b
        LEFT JOIN users u ON u.user_id = b.created_by
        WHERE b.backup_id = ?
        """,
        (backup_id,),
    ).fetchone()
    return row_to_dict(row)


def insert_system_alert(
    conn: sqlite3.Connection,
    *,
    alert_category: str,
    severity: str,
    title: str,
    message: str,
    source_component: str,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO system_alerts (
            alert_category, severity, title, message, source_component, status, created_at
        )
        VALUES (?, ?, ?, ?, ?, 'Active', ?)
        """,
        (alert_category, severity, title, message, source_component, created_at),
    )
    return int(cur.lastrowid)


def list_system_alerts(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("a.status = ?")
        params.append(status)
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT a.*, u.username AS acknowledged_by_username
        FROM system_alerts a
        LEFT JOIN users u ON u.user_id = a.acknowledged_by
        {where_sql}
        ORDER BY a.alert_id DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def update_system_alert_status(
    conn: sqlite3.Connection,
    *,
    alert_id: int,
    new_status: str,
    acknowledged_by: int,
    acknowledged_at: str,
) -> dict[str, Any] | None:
    conn.execute(
        """
        UPDATE system_alerts
        SET status = ?, acknowledged_by = ?, acknowledged_at = ?
        WHERE alert_id = ?
        """,
        (new_status, acknowledged_by, acknowledged_at, alert_id),
    )
    row = conn.execute("SELECT * FROM system_alerts WHERE alert_id = ?", (alert_id,)).fetchone()
    return row_to_dict(row)


def insert_operational_task_run(
    conn: sqlite3.Connection,
    *,
    task_name: str,
    schedule_key: str | None,
    trigger_type: str,
    status: str,
    started_at: str,
    finished_at: str | None,
    duration_ms: int,
    summary: str,
    error_message: str | None,
    actor_user_id: int | None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO operational_task_runs (
            task_name, schedule_key, trigger_type, status, started_at,
            finished_at, duration_ms, summary, error_message, actor_user_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task_name,
            schedule_key,
            trigger_type,
            status,
            started_at,
            finished_at,
            duration_ms,
            summary,
            error_message,
            actor_user_id,
        ),
    )
    return int(cur.lastrowid)


def update_operational_task_run(
    conn: sqlite3.Connection,
    *,
    task_run_id: int,
    status: str,
    finished_at: str,
    duration_ms: int,
    summary: str,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE operational_task_runs
        SET status = ?, finished_at = ?, duration_ms = ?, summary = ?, error_message = ?
        WHERE task_run_id = ?
        """,
        (status, finished_at, duration_ms, summary, error_message, task_run_id),
    )


def find_recent_scheduled_task_run(
    conn: sqlite3.Connection,
    *,
    task_name: str,
    schedule_key: str | None,
    window_start_iso: str,
) -> dict[str, Any] | None:
    """Return an active 'Running' run or recent 'Succeeded' scheduled run inside the guard window."""
    row = conn.execute(
        """
        SELECT * FROM operational_task_runs
        WHERE task_name = ?
          AND (
              status = 'Running'
              OR (trigger_type = 'Scheduled' AND status = 'Succeeded' AND started_at >= ?)
              OR (schedule_key IS NOT NULL AND schedule_key = ? AND status = 'Succeeded')
          )
        ORDER BY task_run_id DESC
        LIMIT 1
        """,
        (task_name, window_start_iso, schedule_key),
    ).fetchone()
    return row_to_dict(row)


def list_operational_task_runs(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT t.*, u.username AS actor_username
        FROM operational_task_runs t
        LEFT JOIN users u ON u.user_id = t.actor_user_id
        ORDER BY t.task_run_id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return rows_to_dicts(rows)


# ---------------------------------------------------------------------------
# Stage 9: Migration Planning & Execution Workbench Repositories
# ---------------------------------------------------------------------------


def insert_migration_target_schema(
    conn: sqlite3.Connection,
    *,
    schema_name: str,
    target_system: str,
    target_entity: str,
    version_number: int,
    fields_json: str,
    description: str,
    created_by: int | None,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_target_schemas (
            schema_name, target_system, target_entity, version_number,
            fields_json, description, created_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            schema_name,
            target_system,
            target_entity,
            version_number,
            fields_json,
            description,
            created_by,
            created_at,
        ),
    )
    return int(cur.lastrowid)


def get_migration_target_schema(
    conn: sqlite3.Connection,
    target_schema_id: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT s.*, u.username AS created_by_username
        FROM migration_target_schemas s
        LEFT JOIN users u ON u.user_id = s.created_by
        WHERE s.target_schema_id = ?
        """,
        (target_schema_id,),
    ).fetchone()
    return row_to_dict(row)


def get_migration_target_schema_by_name(
    conn: sqlite3.Connection,
    schema_name: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT s.*, u.username AS created_by_username
        FROM migration_target_schemas s
        LEFT JOIN users u ON u.user_id = s.created_by
        WHERE s.schema_name = ?
        """,
        (schema_name,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_target_schemas(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.*, u.username AS created_by_username
        FROM migration_target_schemas s
        LEFT JOIN users u ON u.user_id = s.created_by
        ORDER BY s.target_schema_id DESC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def mark_previous_mappings_non_current(
    conn: sqlite3.Connection,
    *,
    mapping_code: str,
    updated_at: str,
) -> None:
    conn.execute(
        """
        UPDATE migration_mappings
        SET is_current = 0, updated_at = ?
        WHERE mapping_code = ? AND is_current = 1
        """,
        (updated_at, mapping_code),
    )


def get_next_mapping_version(conn: sqlite3.Connection, mapping_code: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(version_number), 0) AS max_v FROM migration_mappings WHERE mapping_code = ?",
        (mapping_code,),
    ).fetchone()
    return int(row["max_v"]) + 1 if row else 1


def insert_migration_mapping(
    conn: sqlite3.Connection,
    *,
    mapping_code: str,
    mapping_name: str,
    version_number: int,
    parent_mapping_id: int | None,
    source_dataset_id: int,
    target_schema_id: int,
    mappings_json: str,
    composite_key_columns_json: str,
    mapping_completeness_pct: float,
    approval_status: str,
    is_current: int,
    created_by: int | None,
    created_at: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_mappings (
            mapping_code, mapping_name, version_number, parent_mapping_id,
            source_dataset_id, target_schema_id, mappings_json,
            composite_key_columns_json, mapping_completeness_pct,
            approval_status, is_current, created_by, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mapping_code,
            mapping_name,
            version_number,
            parent_mapping_id,
            source_dataset_id,
            target_schema_id,
            mappings_json,
            composite_key_columns_json,
            mapping_completeness_pct,
            approval_status,
            is_current,
            created_by,
            created_at,
            updated_at,
        ),
    )
    return int(cur.lastrowid)


def update_migration_mapping_draft(
    conn: sqlite3.Connection,
    *,
    mapping_id: int,
    mapping_name: str,
    mappings_json: str,
    composite_key_columns_json: str,
    mapping_completeness_pct: float,
    updated_at: str,
) -> None:
    conn.execute(
        """
        UPDATE migration_mappings
        SET mapping_name = ?,
            mappings_json = ?,
            composite_key_columns_json = ?,
            mapping_completeness_pct = ?,
            updated_at = ?
        WHERE mapping_id = ?
        """,
        (
            mapping_name,
            mappings_json,
            composite_key_columns_json,
            mapping_completeness_pct,
            updated_at,
            mapping_id,
        ),
    )


def update_migration_mapping_approval(
    conn: sqlite3.Connection,
    *,
    mapping_id: int,
    approval_status: str,
    approved_by: int | None,
    approved_at: str | None,
    rejection_reason: str | None,
    updated_at: str,
) -> None:
    conn.execute(
        """
        UPDATE migration_mappings
        SET approval_status = ?,
            approved_by = ?,
            approved_at = ?,
            rejection_reason = ?,
            updated_at = ?
        WHERE mapping_id = ?
        """,
        (
            approval_status,
            approved_by,
            approved_at,
            rejection_reason,
            updated_at,
            mapping_id,
        ),
    )


def get_migration_mapping(conn: sqlite3.Connection, mapping_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT m.*,
               ld.logical_name AS source_dataset_name,
               d.version_number AS source_dataset_version,
               s.schema_name AS target_schema_name,
               s.target_system,
               s.target_entity,
               cu.username AS created_by_username,
               au.username AS approved_by_username
        FROM migration_mappings m
        JOIN datasets d ON d.dataset_id = m.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_target_schemas s ON s.target_schema_id = m.target_schema_id
        LEFT JOIN users cu ON cu.user_id = m.created_by
        LEFT JOIN users au ON au.user_id = m.approved_by
        WHERE m.mapping_id = ?
        """,
        (mapping_id,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_mappings(
    conn: sqlite3.Connection,
    *,
    source_dataset_id: int | None = None,
    current_only: bool = False,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if source_dataset_id is not None:
        clauses.append("m.source_dataset_id = ?")
        params.append(source_dataset_id)
    if current_only:
        clauses.append("m.is_current = 1")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT m.*,
               ld.logical_name AS source_dataset_name,
               d.version_number AS source_dataset_version,
               s.schema_name AS target_schema_name,
               s.target_system,
               s.target_entity,
               cu.username AS created_by_username,
               au.username AS approved_by_username
        FROM migration_mappings m
        JOIN datasets d ON d.dataset_id = m.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_target_schemas s ON s.target_schema_id = m.target_schema_id
        LEFT JOIN users cu ON cu.user_id = m.created_by
        LEFT JOIN users au ON au.user_id = m.approved_by
        {where}
        ORDER BY m.mapping_id DESC
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def mark_previous_transform_configs_non_current(
    conn: sqlite3.Connection,
    *,
    mapping_id: int,
) -> None:
    conn.execute(
        """
        UPDATE migration_transformation_configs
        SET is_current = 0
        WHERE mapping_id = ? AND is_current = 1
        """,
        (mapping_id,),
    )


def get_next_transform_config_version(conn: sqlite3.Connection, mapping_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(version_number), 0) AS max_v FROM migration_transformation_configs WHERE mapping_id = ?",
        (mapping_id,),
    ).fetchone()
    return int(row["max_v"]) + 1 if row else 1


def insert_migration_transform_config(
    conn: sqlite3.Connection,
    *,
    config_name: str,
    version_number: int,
    mapping_id: int,
    rules_json: str,
    is_current: int,
    created_by: int | None,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_transformation_configs (
            config_name, version_number, mapping_id, rules_json,
            is_current, created_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (config_name, version_number, mapping_id, rules_json, is_current, created_by, created_at),
    )
    return int(cur.lastrowid)


def get_migration_transform_config(
    conn: sqlite3.Connection,
    transform_config_id: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT tc.*, u.username AS created_by_username
        FROM migration_transformation_configs tc
        LEFT JOIN users u ON u.user_id = tc.created_by
        WHERE tc.transform_config_id = ?
        """,
        (transform_config_id,),
    ).fetchone()
    return row_to_dict(row)


def get_current_transform_config_for_mapping(
    conn: sqlite3.Connection,
    mapping_id: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT tc.*, u.username AS created_by_username
        FROM migration_transformation_configs tc
        LEFT JOIN users u ON u.user_id = tc.created_by
        WHERE tc.mapping_id = ? AND tc.is_current = 1
        ORDER BY tc.version_number DESC
        LIMIT 1
        """,
        (mapping_id,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_transform_configs(
    conn: sqlite3.Connection,
    mapping_id: int,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT tc.*, u.username AS created_by_username
        FROM migration_transformation_configs tc
        LEFT JOIN users u ON u.user_id = tc.created_by
        WHERE tc.mapping_id = ?
        ORDER BY tc.version_number DESC
        """,
        (mapping_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def insert_migration_simulation(
    conn: sqlite3.Connection,
    *,
    source_dataset_id: int,
    mapping_id: int,
    transform_config_id: int,
    source_snapshot_hash: str,
    config_snapshot_json: str,
    total_source_rows: int,
    valid_count: int,
    warning_count: int,
    rejected_count: int,
    output_count: int,
    transformation_error_count: int,
    duplicate_target_key_count: int,
    validation_success_pct: float | None,
    reconciliation_status: str,
    reconciliation_json: str,
    summary_json: str,
    transformed_valid_json: str,
    transformed_warning_json: str,
    rejected_records_json: str,
    executed_by: int | None,
    executed_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_simulations (
            source_dataset_id, mapping_id, transform_config_id,
            source_snapshot_hash, config_snapshot_json,
            total_source_rows, valid_count, warning_count, rejected_count,
            output_count, transformation_error_count, duplicate_target_key_count,
            validation_success_pct, reconciliation_status, reconciliation_json,
            summary_json, transformed_valid_json, transformed_warning_json,
            rejected_records_json, executed_by, executed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_dataset_id,
            mapping_id,
            transform_config_id,
            source_snapshot_hash,
            config_snapshot_json,
            total_source_rows,
            valid_count,
            warning_count,
            rejected_count,
            output_count,
            transformation_error_count,
            duplicate_target_key_count,
            validation_success_pct,
            reconciliation_status,
            reconciliation_json,
            summary_json,
            transformed_valid_json,
            transformed_warning_json,
            rejected_records_json,
            executed_by,
            executed_at,
        ),
    )
    return int(cur.lastrowid)


def get_migration_simulation(
    conn: sqlite3.Connection,
    simulation_id: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT sim.*,
               ld.logical_name AS source_dataset_name,
               d.version_number AS source_dataset_version,
               m.mapping_code,
               m.mapping_name,
               m.version_number AS mapping_version,
               m.approval_status AS mapping_approval_status,
               s.schema_name AS target_schema_name,
               s.target_system,
               s.target_entity,
               tc.config_name AS transform_config_name,
               tc.version_number AS transform_version,
               u.username AS executed_by_username
        FROM migration_simulations sim
        JOIN datasets d ON d.dataset_id = sim.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_mappings m ON m.mapping_id = sim.mapping_id
        JOIN migration_target_schemas s ON s.target_schema_id = m.target_schema_id
        JOIN migration_transformation_configs tc ON tc.transform_config_id = sim.transform_config_id
        LEFT JOIN users u ON u.user_id = sim.executed_by
        WHERE sim.simulation_id = ?
        """,
        (simulation_id,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_simulations(
    conn: sqlite3.Connection,
    *,
    source_dataset_id: int | None = None,
    mapping_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if source_dataset_id is not None:
        clauses.append("sim.source_dataset_id = ?")
        params.append(source_dataset_id)
    if mapping_id is not None:
        clauses.append("sim.mapping_id = ?")
        params.append(mapping_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT sim.simulation_id, sim.source_dataset_id, sim.mapping_id,
               sim.transform_config_id, sim.source_snapshot_hash,
               sim.total_source_rows, sim.valid_count, sim.warning_count,
               sim.rejected_count, sim.output_count,
               sim.transformation_error_count, sim.duplicate_target_key_count,
               sim.validation_success_pct, sim.reconciliation_status,
               sim.executed_by, sim.executed_at,
               ld.logical_name AS source_dataset_name,
               d.version_number AS source_dataset_version,
               m.mapping_name, m.version_number AS mapping_version,
               m.approval_status AS mapping_approval_status,
               s.target_system, s.target_entity,
               tc.version_number AS transform_version,
               u.username AS executed_by_username
        FROM migration_simulations sim
        JOIN datasets d ON d.dataset_id = sim.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_mappings m ON m.mapping_id = sim.mapping_id
        JOIN migration_target_schemas s ON s.target_schema_id = m.target_schema_id
        JOIN migration_transformation_configs tc ON tc.transform_config_id = sim.transform_config_id
        LEFT JOIN users u ON u.user_id = sim.executed_by
        {where}
        ORDER BY sim.simulation_id DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def insert_migration_exceptions_bulk(
    conn: sqlite3.Connection,
    *,
    simulation_id: int,
    exceptions: list[dict[str, Any]],
    created_at: str,
) -> None:
    if not exceptions:
        return
    conn.executemany(
        """
        INSERT INTO migration_exceptions (
            simulation_id, record_reference, source_dataset_name, target_entity,
            failed_rule, error_description, transformation_involved,
            severity, record_outcome, review_status, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?)
        """,
        [
            (
                simulation_id,
                str(ex["record_reference"]),
                str(ex["source_dataset_name"]),
                str(ex["target_entity"]),
                str(ex["failed_rule"]),
                str(ex["error_description"]),
                ex.get("transformation_involved"),
                str(ex["severity"]),
                str(ex["record_outcome"]),
                created_at,
            )
            for ex in exceptions
        ],
    )


def get_migration_exception(conn: sqlite3.Connection, exception_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT e.*, u.username AS reviewer_username
        FROM migration_exceptions e
        LEFT JOIN users u ON u.user_id = e.reviewed_by
        WHERE e.exception_id = ?
        """,
        (exception_id,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_exceptions(
    conn: sqlite3.Connection,
    *,
    simulation_id: int | None = None,
    severity: str | None = None,
    review_status: str | None = None,
    record_outcome: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if simulation_id is not None:
        clauses.append("e.simulation_id = ?")
        params.append(simulation_id)
    if severity:
        clauses.append("e.severity = ?")
        params.append(severity)
    if review_status:
        clauses.append("e.review_status = ?")
        params.append(review_status)
    if record_outcome:
        clauses.append("e.record_outcome = ?")
        params.append(record_outcome)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT e.*, u.username AS reviewer_username
        FROM migration_exceptions e
        LEFT JOIN users u ON u.user_id = e.reviewed_by
        {where}
        ORDER BY
            CASE e.severity WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END,
            e.exception_id ASC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def update_migration_exception_review(
    conn: sqlite3.Connection,
    *,
    exception_id: int,
    review_status: str,
    reviewer_notes: str | None,
    reviewed_by: int | None,
    reviewed_at: str,
) -> None:
    conn.execute(
        """
        UPDATE migration_exceptions
        SET review_status = ?, reviewer_notes = ?, reviewed_by = ?, reviewed_at = ?
        WHERE exception_id = ?
        """,
        (review_status, reviewer_notes, reviewed_by, reviewed_at, exception_id),
    )


def insert_migration_exception_history(
    conn: sqlite3.Connection,
    *,
    exception_id: int,
    previous_status: str | None,
    new_status: str,
    reviewer_id: int | None,
    notes: str | None,
    reviewed_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_exception_history (
            exception_id, previous_status, new_status, reviewer_id, notes, reviewed_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (exception_id, previous_status, new_status, reviewer_id, notes, reviewed_at),
    )
    return int(cur.lastrowid)


def list_migration_exception_history(
    conn: sqlite3.Connection,
    exception_id: int,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS reviewer_username
        FROM migration_exception_history h
        LEFT JOIN users u ON u.user_id = h.reviewer_id
        WHERE h.exception_id = ?
        ORDER BY h.ex_history_id DESC
        """,
        (exception_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def insert_migration_batch(
    conn: sqlite3.Connection,
    *,
    batch_code: str,
    batch_name: str,
    source_dataset_id: int,
    source_version: int,
    target_system: str,
    target_entity: str,
    mapping_id: int,
    mapping_version: int,
    transform_config_id: int,
    transform_version: int,
    simulation_id: int,
    execution_status: str,
    created_by: int | None,
    created_at: str,
    updated_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_batches (
            batch_code, batch_name, source_dataset_id, source_version,
            target_system, target_entity, mapping_id, mapping_version,
            transform_config_id, transform_version, simulation_id,
            execution_status, created_by, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch_code,
            batch_name,
            source_dataset_id,
            source_version,
            target_system,
            target_entity,
            mapping_id,
            mapping_version,
            transform_config_id,
            transform_version,
            simulation_id,
            execution_status,
            created_by,
            created_at,
            updated_at,
        ),
    )
    return int(cur.lastrowid)


def get_migration_batch(conn: sqlite3.Connection, batch_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT b.*,
               ld.logical_name AS source_dataset_name,
               m.mapping_code,
               m.mapping_name,
               m.approval_status AS mapping_approval_status,
               sim.total_source_rows,
               sim.valid_count,
               sim.warning_count,
               sim.rejected_count,
               sim.validation_success_pct,
               sim.reconciliation_status,
               cu.username AS created_by_username,
               au.username AS approved_by_username
        FROM migration_batches b
        JOIN datasets d ON d.dataset_id = b.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_mappings m ON m.mapping_id = b.mapping_id
        JOIN migration_simulations sim ON sim.simulation_id = b.simulation_id
        LEFT JOIN users cu ON cu.user_id = b.created_by
        LEFT JOIN users au ON au.user_id = b.approved_by
        WHERE b.batch_id = ?
        """,
        (batch_id,),
    ).fetchone()
    return row_to_dict(row)


def list_migration_batches(
    conn: sqlite3.Connection,
    *,
    execution_status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if execution_status:
        clauses.append("b.execution_status = ?")
        params.append(execution_status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT b.*,
               ld.logical_name AS source_dataset_name,
               m.mapping_name,
               m.approval_status AS mapping_approval_status,
               sim.total_source_rows,
               sim.valid_count,
               sim.warning_count,
               sim.rejected_count,
               sim.reconciliation_status,
               cu.username AS created_by_username,
               au.username AS approved_by_username
        FROM migration_batches b
        JOIN datasets d ON d.dataset_id = b.source_dataset_id
        JOIN logical_datasets ld ON ld.logical_dataset_id = d.logical_dataset_id
        JOIN migration_mappings m ON m.mapping_id = b.mapping_id
        JOIN migration_simulations sim ON sim.simulation_id = b.simulation_id
        LEFT JOIN users cu ON cu.user_id = b.created_by
        LEFT JOIN users au ON au.user_id = b.approved_by
        {where}
        ORDER BY b.batch_id DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)


def update_migration_batch_status(
    conn: sqlite3.Connection,
    *,
    batch_id: int,
    execution_status: str,
    approved_by: int | None,
    approved_at: str | None,
    decision_notes: str | None,
    updated_at: str,
) -> None:
    conn.execute(
        """
        UPDATE migration_batches
        SET execution_status = ?,
            approved_by = COALESCE(?, approved_by),
            approved_at = COALESCE(?, approved_at),
            decision_notes = COALESCE(?, decision_notes),
            updated_at = ?
        WHERE batch_id = ?
        """,
        (execution_status, approved_by, approved_at, decision_notes, updated_at, batch_id),
    )


def insert_migration_batch_history(
    conn: sqlite3.Connection,
    *,
    batch_id: int,
    previous_status: str | None,
    new_status: str,
    actor_user_id: int | None,
    notes: str | None,
    created_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_batch_history (
            batch_id, previous_status, new_status, actor_user_id, notes, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (batch_id, previous_status, new_status, actor_user_id, notes, created_at),
    )
    return int(cur.lastrowid)


def list_migration_batch_history(
    conn: sqlite3.Connection,
    batch_id: int,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT h.*, u.username AS actor_username
        FROM migration_batch_history h
        LEFT JOIN users u ON u.user_id = h.actor_user_id
        WHERE h.batch_id = ?
        ORDER BY h.batch_history_id DESC
        """,
        (batch_id,),
    ).fetchall()
    return rows_to_dicts(rows)


def insert_migration_export_log(
    conn: sqlite3.Connection,
    *,
    batch_id: int,
    export_format: str,
    filename: str,
    sha256_hash: str,
    valid_records_exported: int,
    warning_records_exported: int,
    rejected_records_exported: int,
    exported_by: int | None,
    exported_at: str,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO migration_export_logs (
            batch_id, export_format, filename, sha256_hash,
            valid_records_exported, warning_records_exported, rejected_records_exported,
            exported_by, exported_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            batch_id,
            export_format,
            filename,
            sha256_hash,
            valid_records_exported,
            warning_records_exported,
            rejected_records_exported,
            exported_by,
            exported_at,
        ),
    )
    return int(cur.lastrowid)


def list_migration_export_logs(
    conn: sqlite3.Connection,
    *,
    batch_id: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if batch_id is not None:
        clauses.append("e.batch_id = ?")
        params.append(batch_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT e.*, b.batch_name, u.username AS exported_by_username
        FROM migration_export_logs e
        JOIN migration_batches b ON b.batch_id = e.batch_id
        LEFT JOIN users u ON u.user_id = e.exported_by
        {where}
        ORDER BY e.export_id DESC
        LIMIT ?
        """,
        tuple(params),
    ).fetchall()
    return rows_to_dicts(rows)



