"""Migration-safe SQLite schema upgrades preserving existing DataBridge records."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

_LEGACY_CATEGORY_MAP: dict[str, str] = {
    "Master Data": "Master Data",
    "Transactional Data": "Transactional Data",
    "Reference Data": "Reference Data",
    "Mapping Data": "Relational / Mapping Data",
    "Operational Parameters": "Configuration / Operational Data",
    "External Provider Data": "Reference Data",
}

_LEGACY_STATUS_MAP: dict[str, str] = {
    "Suggested": "Pending Review",
    "Confirmed": "Confirmed",
    "Modified": "Overridden",
}


def apply_migrations(conn: sqlite3.Connection) -> list[str]:
    """Upgrade existing database tables in place without losing existing rows."""
    applied: list[str] = []
    cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(classifications)").fetchall()
    }
    if not cols:
        return applied

    # Migrate Stage 0 classifications table -> Stage 3 schema if still on legacy columns
    if "suggested_category" in cols and "recommended_category" not in cols:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        existing_rows = conn.execute("SELECT * FROM classifications").fetchall()

        conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            conn.execute(
                """
                CREATE TABLE classifications_v3 (
                    classification_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dataset_id INTEGER UNIQUE NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                    recommended_category TEXT NOT NULL CHECK (
                        recommended_category IN (
                            'Master Data',
                            'Transactional Data',
                            'Reference Data',
                            'Relational / Mapping Data',
                            'Historical / Archival Data',
                            'Configuration / Operational Data'
                        )
                    ),
                    final_category TEXT CHECK (
                        final_category IN (
                            'Master Data',
                            'Transactional Data',
                            'Reference Data',
                            'Relational / Mapping Data',
                            'Historical / Archival Data',
                            'Configuration / Operational Data'
                        )
                    ),
                    confidence_score REAL NOT NULL CHECK (confidence_score >= 0.0 AND confidence_score <= 100.0),
                    category_scores_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    explanation TEXT NOT NULL,
                    engine_version TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'Pending Review' CHECK (
                        review_status IN ('Pending Review', 'Confirmed', 'Overridden', 'Rejected')
                    ),
                    reviewer_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    reviewed_at TEXT,
                    override_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

            for r in existing_rows:
                rec_cat = _LEGACY_CATEGORY_MAP.get(r["suggested_category"], "Master Data")
                fin_cat = _LEGACY_CATEGORY_MAP.get(r["confirmed_category"]) if r["confirmed_category"] else None
                raw_conf = float(r["confidence_score"])
                conf_pct = round(raw_conf * 100.0, 2) if raw_conf <= 1.0 else round(raw_conf, 2)
                status = _LEGACY_STATUS_MAP.get(r["status"], "Pending Review")
                reviewed_at = r["reviewed_at"]
                created_at = reviewed_at or now
                conn.execute(
                    """
                    INSERT INTO classifications_v3 (
                        classification_id, dataset_id, recommended_category, final_category,
                        confidence_score, category_scores_json, evidence_json, explanation,
                        engine_version, review_status, reviewer_id, reviewed_at,
                        override_reason, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'legacy-migrated', ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        r["classification_id"],
                        r["dataset_id"],
                        rec_cat,
                        fin_cat,
                        conf_pct,
                        json.dumps({rec_cat: conf_pct}),
                        json.dumps({"positive_evidence": [r["rationale"]], "contradictory_evidence": [], "alternatives": []}),
                        r["rationale"],
                        status,
                        r["reviewed_by"],
                        reviewed_at,
                        created_at,
                        now,
                    ),
                )

            conn.execute("DROP TABLE classifications;")
            conn.execute("ALTER TABLE classifications_v3 RENAME TO classifications;")
            applied.append("migrated_classifications_to_stage3")
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    # Ensure classification_history exists
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS classification_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            classification_id INTEGER NOT NULL REFERENCES classifications(classification_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (
                event_type IN ('RECOMMENDED', 'CONFIRMED', 'OVERRIDDEN', 'REJECTED', 'REASSESSED')
            ),
            recommended_category TEXT NOT NULL,
            final_category TEXT,
            confidence_score REAL NOT NULL,
            category_scores_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            explanation TEXT NOT NULL,
            engine_version TEXT NOT NULL,
            review_status TEXT NOT NULL,
            reviewer_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            override_reason TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_classification_history_ds ON classification_history(dataset_id, created_at DESC);"
    )

    # Migrate data_quality_issues to Stage 4 if rule_name / evidence_json / new statuses are missing
    dqi_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(data_quality_issues)").fetchall()
    }
    if dqi_cols and "evidence_json" not in dqi_cols:
        existing_dqi = conn.execute("SELECT * FROM data_quality_issues").fetchall()
        dqi_status_map = {
            "Open": "Open",
            "Reviewed": "Under Review",
            "Under Review": "Under Review",
            "Resolved": "Resolved",
            "Accepted Risk": "Accepted Risk",
        }
        conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            conn.execute(
                """
                CREATE TABLE data_quality_issues_v4 (
                    issue_id TEXT PRIMARY KEY,
                    dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                    column_name TEXT,
                    dimension TEXT NOT NULL CHECK (
                        dimension IN ('Completeness', 'Uniqueness', 'Validity', 'Consistency', 'Referential Integrity')
                    ),
                    rule_code TEXT NOT NULL,
                    rule_name TEXT NOT NULL DEFAULT '',
                    affected_count INTEGER NOT NULL CHECK (affected_count >= 0),
                    severity TEXT NOT NULL CHECK (severity IN ('Critical', 'High', 'Medium', 'Low', 'Informational')),
                    explanation TEXT NOT NULL,
                    suggested_correction TEXT NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    affected_row_indices_json TEXT NOT NULL DEFAULT '[]',
                    affected_record_keys_json TEXT NOT NULL DEFAULT '[]',
                    review_status TEXT NOT NULL DEFAULT 'Open' CHECK (
                        review_status IN ('Open', 'Under Review', 'Resolved', 'Accepted Risk')
                    ),
                    reviewed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    reviewed_at TEXT,
                    reviewer_notes TEXT,
                    detected_at TEXT NOT NULL
                )
                """
            )
            for r in existing_dqi:
                mapped_status = dqi_status_map.get(r["review_status"], "Open")
                conn.execute(
                    """
                    INSERT INTO data_quality_issues_v4 (
                        issue_id, dataset_id, column_name, dimension, rule_code, rule_name,
                        affected_count, severity, explanation, suggested_correction,
                        evidence_json, affected_row_indices_json, affected_record_keys_json,
                        review_status, reviewed_by, reviewed_at, reviewer_notes, detected_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["issue_id"],
                        r["dataset_id"],
                        r["column_name"],
                        r["dimension"],
                        r["rule_code"],
                        r["rule_code"],
                        r["affected_count"],
                        r["severity"],
                        r["explanation"],
                        r["suggested_correction"],
                        r["affected_row_indices_json"],
                        r["affected_record_keys_json"],
                        mapped_status,
                        r["reviewed_by"],
                        r["reviewed_at"],
                        r["reviewer_notes"],
                        r["detected_at"],
                    ),
                )
            conn.execute("DROP TABLE data_quality_issues;")
            conn.execute("ALTER TABLE data_quality_issues_v4 RENAME TO data_quality_issues;")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_issues_dataset_dim_sev ON data_quality_issues(dataset_id, dimension, severity, review_status);"
            )
            applied.append("migrated_data_quality_issues_to_stage4")
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    # Ensure Stage 4 quality & issue history tables exist
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS quality_rules (
            rule_id TEXT PRIMARY KEY,
            rule_name TEXT NOT NULL,
            dimension TEXT NOT NULL CHECK (
                dimension IN ('Completeness', 'Uniqueness', 'Validity', 'Consistency', 'Referential Integrity')
            ),
            description TEXT NOT NULL,
            rule_type TEXT NOT NULL CHECK (rule_type IN ('default', 'metadata_driven', 'custom')),
            default_severity TEXT NOT NULL CHECK (
                default_severity IN ('Critical', 'High', 'Medium', 'Low', 'Informational')
            ),
            is_enabled INTEGER NOT NULL DEFAULT 1 CHECK (is_enabled IN (0, 1)),
            config_json TEXT NOT NULL DEFAULT '{}',
            updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quality_assessments (
            assessment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            completeness_score REAL,
            uniqueness_score REAL,
            validity_score REAL,
            consistency_score REAL,
            referential_score REAL,
            overall_quality_score REAL,
            readiness_tier TEXT NOT NULL CHECK (
                readiness_tier IN ('Ready', 'Needs Remediation', 'Not Ready', 'Cannot Assess - No Records')
            ),
            total_rows INTEGER NOT NULL DEFAULT 0,
            total_issues_count INTEGER NOT NULL DEFAULT 0,
            critical_issues_count INTEGER NOT NULL DEFAULT 0,
            weights_snapshot_json TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            assessed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            assessed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quality_dimension_results (
            dim_result_id INTEGER PRIMARY KEY AUTOINCREMENT,
            assessment_id INTEGER NOT NULL REFERENCES quality_assessments(assessment_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            dimension TEXT NOT NULL CHECK (
                dimension IN ('Completeness', 'Uniqueness', 'Validity', 'Consistency', 'Referential Integrity')
            ),
            score REAL,
            assessment_status TEXT NOT NULL CHECK (
                assessment_status IN ('Assessed', 'Not Assessed', 'Cannot Assess - No Records')
            ),
            total_evaluated INTEGER NOT NULL DEFAULT 0,
            passing_count INTEGER NOT NULL DEFAULT 0,
            failing_count INTEGER NOT NULL DEFAULT 0,
            issue_count INTEGER NOT NULL DEFAULT 0,
            configured_weight REAL NOT NULL,
            effective_weight REAL,
            evidence_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quality_rule_results (
            rule_result_id INTEGER PRIMARY KEY AUTOINCREMENT,
            assessment_id INTEGER NOT NULL REFERENCES quality_assessments(assessment_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            rule_id TEXT NOT NULL,
            rule_name TEXT NOT NULL,
            dimension TEXT NOT NULL CHECK (
                dimension IN ('Completeness', 'Uniqueness', 'Validity', 'Consistency', 'Referential Integrity')
            ),
            target_columns_json TEXT NOT NULL DEFAULT '[]',
            rule_type TEXT NOT NULL,
            severity TEXT NOT NULL CHECK (severity IN ('Critical', 'High', 'Medium', 'Low', 'Informational')),
            is_enabled INTEGER NOT NULL DEFAULT 1,
            evaluation_status TEXT NOT NULL CHECK (
                evaluation_status IN ('Passed', 'Failed', 'Skipped', 'Not Assessed')
            ),
            affected_rows INTEGER NOT NULL DEFAULT 0,
            evidence_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS issue_review_history (
            review_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            issue_id TEXT NOT NULL REFERENCES data_quality_issues(issue_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL CHECK (
                new_status IN ('Open', 'Under Review', 'Resolved', 'Accepted Risk')
            ),
            reviewer_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            reviewer_notes TEXT,
            reviewed_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_quality_assessments_ds ON quality_assessments(dataset_id, assessed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_quality_dim_assessment ON quality_dimension_results(assessment_id, dimension);
        CREATE INDEX IF NOT EXISTS idx_quality_rule_assessment ON quality_rule_results(assessment_id, dimension);
        CREATE INDEX IF NOT EXISTS idx_issue_review_history_issue ON issue_review_history(issue_id, reviewed_at DESC);
        """
    )

    # Stage 5: Extend dataset_columns safely
    dc_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(dataset_columns)").fetchall()
    }
    if dc_cols and "business_name" not in dc_cols:
        col_additions = [
            ("business_name", "TEXT NOT NULL DEFAULT ''"),
            ("technical_description", "TEXT NOT NULL DEFAULT ''"),
            ("is_primary_key", "INTEGER NOT NULL DEFAULT 0"),
            ("is_foreign_key", "INTEGER NOT NULL DEFAULT 0"),
            ("is_unique_constraint", "INTEGER NOT NULL DEFAULT 0"),
            ("allowed_values_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("default_value", "TEXT"),
            ("column_sensitivity", "TEXT NOT NULL DEFAULT 'Internal'"),
            ("validation_notes", "TEXT NOT NULL DEFAULT ''"),
        ]
        for col_name, col_def in col_additions:
            if col_name not in dc_cols:
                conn.execute(f"ALTER TABLE dataset_columns ADD COLUMN {col_name} {col_def};")
        applied.append("extended_dataset_columns_to_stage5")

    # Stage 5: Migrate metadata table to support Draft status and enterprise catalogue fields
    meta_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(metadata)").fetchall()
    }
    if meta_cols and "business_domain" not in meta_cols:
        existing_meta = conn.execute("SELECT * FROM metadata").fetchall()
        conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            conn.execute(
                """
                CREATE TABLE metadata_v5 (
                    metadata_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dataset_id INTEGER UNIQUE NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                    description TEXT NOT NULL DEFAULT '',
                    technical_description TEXT NOT NULL DEFAULT '',
                    business_domain TEXT NOT NULL DEFAULT 'Unassigned',
                    subdomain TEXT NOT NULL DEFAULT '',
                    business_owner TEXT NOT NULL DEFAULT 'Unassigned',
                    technical_owner TEXT NOT NULL DEFAULT 'Unassigned',
                    data_steward TEXT NOT NULL DEFAULT 'Unassigned',
                    department TEXT NOT NULL DEFAULT 'Unassigned',
                    source_system TEXT NOT NULL DEFAULT 'Manual Upload',
                    target_system TEXT NOT NULL DEFAULT 'Target ERP',
                    refresh_frequency TEXT NOT NULL DEFAULT 'Ad-hoc' CHECK (
                        refresh_frequency IN ('Real-time', 'Daily', 'Weekly', 'Monthly', 'Ad-hoc', 'Legacy/Static')
                    ),
                    sensitivity TEXT NOT NULL DEFAULT 'Internal' CHECK (
                        sensitivity IN ('Public', 'Internal', 'Confidential', 'Restricted')
                    ),
                    retention_policy TEXT NOT NULL DEFAULT '',
                    approval_status TEXT NOT NULL DEFAULT 'Draft' CHECK (
                        approval_status IN ('Draft', 'Pending Review', 'Approved', 'Changes Requested', 'Rejected')
                    ),
                    dataset_status TEXT NOT NULL DEFAULT 'Active' CHECK (
                        dataset_status IN ('Active', 'Under Review', 'Deprecated', 'Archived')
                    ),
                    migration_notes TEXT NOT NULL DEFAULT '',
                    metadata_completeness_score REAL NOT NULL DEFAULT 0.0,
                    inherited_fields_json TEXT NOT NULL DEFAULT '[]',
                    edited_fields_json TEXT NOT NULL DEFAULT '[]',
                    rejection_reason TEXT,
                    approved_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    approved_at TEXT,
                    created_at TEXT,
                    updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            for r in existing_meta:
                conn.execute(
                    """
                    INSERT INTO metadata_v5 (
                        metadata_id, dataset_id, description, business_owner, department,
                        source_system, refresh_frequency, sensitivity, approval_status,
                        dataset_status, created_at, updated_by, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["metadata_id"],
                        r["dataset_id"],
                        r["description"],
                        r["business_owner"],
                        r["department"],
                        r["source_system"],
                        r["refresh_frequency"],
                        r["sensitivity"],
                        r["approval_status"],
                        r["dataset_status"],
                        r["updated_at"],
                        r["updated_by"],
                        r["updated_at"],
                    ),
                )
            conn.execute("DROP TABLE metadata;")
            conn.execute("ALTER TABLE metadata_v5 RENAME TO metadata;")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_metadata_status ON metadata(approval_status, dataset_status, department);"
            )
            applied.append("migrated_metadata_to_stage5")
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    # Stage 5: Migrate relationships table to support Many-to-One, Inactive, and discovery/validation columns
    rel_cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(relationships)").fetchall()
    }
    if rel_cols and "confidence_score" not in rel_cols:
        existing_rels = conn.execute("SELECT * FROM relationships").fetchall()
        conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            conn.execute(
                """
                CREATE TABLE relationships_v5 (
                    relationship_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    parent_dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                    parent_column TEXT NOT NULL,
                    child_dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
                    child_column TEXT NOT NULL,
                    relationship_type TEXT NOT NULL DEFAULT 'One-to-Many' CHECK (
                        relationship_type IN ('One-to-One', 'One-to-Many', 'Many-to-One', 'Many-to-Many')
                    ),
                    suggested_cardinality TEXT NOT NULL DEFAULT 'One-to-Many' CHECK (
                        suggested_cardinality IN ('One-to-One', 'One-to-Many', 'Many-to-One', 'Many-to-Many')
                    ),
                    validation_status TEXT NOT NULL DEFAULT 'Pending Confirmation' CHECK (
                        validation_status IN (
                            'Pending Confirmation',
                            'Confirmed Valid',
                            'Broken / Orphans Found',
                            'Not Assessed - No Non-Null Keys',
                            'Rejected',
                            'Inactive'
                        )
                    ),
                    confidence_score REAL NOT NULL DEFAULT 0.0,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    matched_count INTEGER NOT NULL DEFAULT 0,
                    orphan_count INTEGER NOT NULL DEFAULT 0,
                    missing_parent_keys INTEGER NOT NULL DEFAULT 0,
                    duplicate_parent_keys INTEGER NOT NULL DEFAULT 0,
                    null_fk_count INTEGER NOT NULL DEFAULT 0,
                    non_null_fk_count INTEGER NOT NULL DEFAULT 0,
                    parent_uniqueness_pct REAL,
                    child_fk_completeness_pct REAL,
                    match_rate_pct REAL,
                    type_compatible INTEGER NOT NULL DEFAULT 1 CHECK (type_compatible IN (0, 1)),
                    discovered_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    discovered_at TEXT,
                    confirmed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
                    governance_reason TEXT,
                    validated_at TEXT,
                    UNIQUE (parent_dataset_id, parent_column, child_dataset_id, child_column)
                )
                """
            )
            for r in existing_rels:
                conn.execute(
                    """
                    INSERT INTO relationships_v5 (
                        relationship_id, parent_dataset_id, parent_column, child_dataset_id, child_column,
                        relationship_type, suggested_cardinality, validation_status,
                        matched_count, orphan_count, missing_parent_keys, non_null_fk_count,
                        match_rate_pct, confirmed_by, validated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["relationship_id"],
                        r["parent_dataset_id"],
                        r["parent_column"],
                        r["child_dataset_id"],
                        r["child_column"],
                        r["relationship_type"],
                        r["relationship_type"],
                        r["validation_status"],
                        r["matched_count"],
                        r["orphan_count"],
                        r["missing_parent_keys"],
                        r["non_null_fk_count"],
                        r["match_rate_pct"],
                        r["confirmed_by"],
                        r["validated_at"],
                    ),
                )
            conn.execute("DROP TABLE relationships;")
            conn.execute("ALTER TABLE relationships_v5 RENAME TO relationships;")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rel_parent_child ON relationships(parent_dataset_id, child_dataset_id, validation_status);"
            )
            applied.append("migrated_relationships_to_stage5")
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")

    # Stage 5: Create history, readiness, and recommendation tables
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS metadata_history (
            meta_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            metadata_id INTEGER NOT NULL REFERENCES metadata(metadata_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            event_type TEXT NOT NULL CHECK (
                event_type IN ('CREATED', 'INHERITED', 'UPDATED', 'SUBMITTED', 'APPROVED', 'REJECTED', 'COLUMN_UPDATED')
            ),
            approval_status TEXT NOT NULL,
            changed_fields_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json TEXT NOT NULL,
            actor_user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            reason TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS relationship_history (
            rel_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            relationship_id INTEGER NOT NULL REFERENCES relationships(relationship_id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            actor_user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            reason TEXT,
            validation_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_readiness_assessments (
            readiness_id INTEGER PRIMARY KEY AUTOINCREMENT,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            dataset_version INTEGER NOT NULL,
            target_system TEXT NOT NULL,
            overall_readiness_score REAL,
            readiness_outcome TEXT NOT NULL CHECK (
                readiness_outcome IN (
                    'Ready for Migration',
                    'Ready with Conditions',
                    'Needs Remediation',
                    'Not Ready',
                    'Cannot Assess'
                )
            ),
            blocking_issues_json TEXT NOT NULL DEFAULT '[]',
            warnings_json TEXT NOT NULL DEFAULT '[]',
            required_actions_json TEXT NOT NULL DEFAULT '[]',
            evidence_json TEXT NOT NULL DEFAULT '{}',
            assessment_version TEXT NOT NULL,
            assessed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            assessed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_recommendations (
            mig_rec_id INTEGER PRIMARY KEY AUTOINCREMENT,
            readiness_id INTEGER REFERENCES migration_readiness_assessments(readiness_id) ON DELETE CASCADE,
            dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            category TEXT NOT NULL,
            priority TEXT NOT NULL CHECK (priority IN ('Critical', 'High', 'Medium', 'Low')),
            description TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL DEFAULT '{}',
            suggested_action TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Open' CHECK (
                status IN ('Open', 'In Progress', 'Completed', 'Accepted Risk')
            ),
            updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_metadata_history_ds ON metadata_history(dataset_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_rel_history_rel ON relationship_history(relationship_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_mig_readiness_ds ON migration_readiness_assessments(dataset_id, assessed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_mig_recs_ds_status ON migration_recommendations(dataset_id, status);

        -- Stage 8: Production Readiness, Backups, Alerts & Operational Automation
        CREATE TABLE IF NOT EXISTS backup_history (
            backup_id INTEGER PRIMARY KEY AUTOINCREMENT,
            backup_filename TEXT NOT NULL,
            backup_filepath TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes >= 0),
            sha256_hash TEXT NOT NULL,
            integrity_status TEXT NOT NULL CHECK (integrity_status IN ('Verified', 'Failed')),
            source_db_path TEXT NOT NULL,
            trigger_type TEXT NOT NULL CHECK (trigger_type IN ('Manual', 'Scheduled', 'Pre-Restore Safety Snapshot')),
            status TEXT NOT NULL CHECK (status IN ('Completed', 'Failed', 'Restored')),
            notes TEXT,
            created_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS operational_task_runs (
            task_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_name TEXT NOT NULL,
            schedule_key TEXT,
            trigger_type TEXT NOT NULL CHECK (trigger_type IN ('Manual', 'Scheduled')),
            status TEXT NOT NULL CHECK (status IN ('Running', 'Succeeded', 'Failed', 'Skipped - Duplicate')),
            started_at TEXT NOT NULL,
            finished_at TEXT,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            summary TEXT NOT NULL,
            error_message TEXT,
            actor_user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS system_alerts (
            alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_category TEXT NOT NULL CHECK (
                alert_category IN ('Backup', 'Database Integrity', 'Application Error', 'Storage', 'Scheduled Task', 'Configuration')
            ),
            severity TEXT NOT NULL CHECK (severity IN ('Critical', 'Warning', 'Info')),
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            source_component TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'Acknowledged', 'Resolved')),
            acknowledged_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            acknowledged_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_backup_history_time ON backup_history(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_ops_tasks_name_time ON operational_task_runs(task_name, started_at DESC);
        CREATE INDEX IF NOT EXISTS idx_system_alerts_status_time ON system_alerts(status, severity, created_at DESC);

        -- Stage 9: Enterprise Migration Planning & Execution Workbench
        CREATE TABLE IF NOT EXISTS migration_target_schemas (
            target_schema_id INTEGER PRIMARY KEY AUTOINCREMENT,
            schema_name TEXT UNIQUE NOT NULL,
            target_system TEXT NOT NULL,
            target_entity TEXT NOT NULL,
            version_number INTEGER NOT NULL DEFAULT 1,
            fields_json TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_mappings (
            mapping_id INTEGER PRIMARY KEY AUTOINCREMENT,
            mapping_code TEXT NOT NULL,
            mapping_name TEXT NOT NULL,
            version_number INTEGER NOT NULL DEFAULT 1,
            parent_mapping_id INTEGER REFERENCES migration_mappings(mapping_id) ON DELETE SET NULL,
            source_dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            target_schema_id INTEGER NOT NULL REFERENCES migration_target_schemas(target_schema_id) ON DELETE CASCADE,
            mappings_json TEXT NOT NULL,
            composite_key_columns_json TEXT NOT NULL DEFAULT '[]',
            mapping_completeness_pct REAL NOT NULL DEFAULT 0.0,
            approval_status TEXT NOT NULL DEFAULT 'Draft' CHECK (
                approval_status IN ('Draft', 'Pending Review', 'Approved', 'Rejected')
            ),
            approved_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            approved_at TEXT,
            rejection_reason TEXT,
            is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
            created_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (mapping_code, version_number)
        );

        CREATE TABLE IF NOT EXISTS migration_transformation_configs (
            transform_config_id INTEGER PRIMARY KEY AUTOINCREMENT,
            config_name TEXT NOT NULL,
            version_number INTEGER NOT NULL DEFAULT 1,
            mapping_id INTEGER NOT NULL REFERENCES migration_mappings(mapping_id) ON DELETE CASCADE,
            rules_json TEXT NOT NULL DEFAULT '[]',
            is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
            created_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            UNIQUE (mapping_id, version_number)
        );

        CREATE TABLE IF NOT EXISTS migration_simulations (
            simulation_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            mapping_id INTEGER NOT NULL REFERENCES migration_mappings(mapping_id) ON DELETE CASCADE,
            transform_config_id INTEGER NOT NULL REFERENCES migration_transformation_configs(transform_config_id) ON DELETE CASCADE,
            source_snapshot_hash TEXT NOT NULL,
            config_snapshot_json TEXT NOT NULL,
            total_source_rows INTEGER NOT NULL DEFAULT 0,
            valid_count INTEGER NOT NULL DEFAULT 0,
            warning_count INTEGER NOT NULL DEFAULT 0,
            rejected_count INTEGER NOT NULL DEFAULT 0,
            output_count INTEGER NOT NULL DEFAULT 0,
            transformation_error_count INTEGER NOT NULL DEFAULT 0,
            duplicate_target_key_count INTEGER NOT NULL DEFAULT 0,
            validation_success_pct REAL,
            reconciliation_status TEXT NOT NULL CHECK (
                reconciliation_status IN ('Matched', 'Matched with Differences', 'Mismatch', 'Cannot Assess')
            ),
            reconciliation_json TEXT NOT NULL DEFAULT '{}',
            summary_json TEXT NOT NULL DEFAULT '{}',
            transformed_valid_json TEXT NOT NULL DEFAULT '[]',
            transformed_warning_json TEXT NOT NULL DEFAULT '[]',
            rejected_records_json TEXT NOT NULL DEFAULT '[]',
            executed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            executed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_exceptions (
            exception_id INTEGER PRIMARY KEY AUTOINCREMENT,
            simulation_id INTEGER NOT NULL REFERENCES migration_simulations(simulation_id) ON DELETE CASCADE,
            record_reference TEXT NOT NULL,
            source_dataset_name TEXT NOT NULL,
            target_entity TEXT NOT NULL,
            failed_rule TEXT NOT NULL,
            error_description TEXT NOT NULL,
            transformation_involved TEXT,
            severity TEXT NOT NULL CHECK (severity IN ('Critical', 'High', 'Medium', 'Low')),
            record_outcome TEXT NOT NULL CHECK (record_outcome IN ('Rejected', 'Valid with Warnings')),
            review_status TEXT NOT NULL DEFAULT 'Open' CHECK (
                review_status IN ('Open', 'Under Review', 'Resolved', 'Accepted Risk')
            ),
            reviewer_notes TEXT,
            reviewed_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            reviewed_at TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_exception_history (
            ex_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            exception_id INTEGER NOT NULL REFERENCES migration_exceptions(exception_id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            reviewer_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            notes TEXT,
            reviewed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_batches (
            batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_code TEXT UNIQUE NOT NULL,
            batch_name TEXT NOT NULL,
            source_dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
            source_version INTEGER NOT NULL,
            target_system TEXT NOT NULL,
            target_entity TEXT NOT NULL,
            mapping_id INTEGER NOT NULL REFERENCES migration_mappings(mapping_id) ON DELETE CASCADE,
            mapping_version INTEGER NOT NULL,
            transform_config_id INTEGER NOT NULL REFERENCES migration_transformation_configs(transform_config_id) ON DELETE CASCADE,
            transform_version INTEGER NOT NULL,
            simulation_id INTEGER NOT NULL REFERENCES migration_simulations(simulation_id) ON DELETE CASCADE,
            execution_status TEXT NOT NULL DEFAULT 'Draft' CHECK (
                execution_status IN ('Draft', 'Pending Review', 'Approved for Export', 'Exported', 'Failed')
            ),
            approved_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            approved_at TEXT,
            decision_notes TEXT,
            created_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_batch_history (
            batch_history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES migration_batches(batch_id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            actor_user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            notes TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_export_logs (
            export_id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL REFERENCES migration_batches(batch_id) ON DELETE CASCADE,
            export_format TEXT NOT NULL CHECK (export_format IN ('csv', 'xlsx', 'json')),
            filename TEXT NOT NULL,
            sha256_hash TEXT NOT NULL,
            valid_records_exported INTEGER NOT NULL DEFAULT 0,
            warning_records_exported INTEGER NOT NULL DEFAULT 0,
            rejected_records_exported INTEGER NOT NULL DEFAULT 0,
            exported_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
            exported_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_mig_mappings_src ON migration_mappings(source_dataset_id, is_current);
        CREATE INDEX IF NOT EXISTS idx_mig_sim_map ON migration_simulations(source_dataset_id, executed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_mig_exc_sim ON migration_exceptions(simulation_id, review_status, severity);
        CREATE INDEX IF NOT EXISTS idx_mig_batch_status ON migration_batches(execution_status, created_at DESC);
        """
    )
    return applied
