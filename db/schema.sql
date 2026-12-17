-- DataBridge SQLite Relational Schema (v2.1)
-- Enforces foreign keys, dataset versioning, composite business keys,
-- data dictionary metadata, issue explorer review workflow, and transparent scoring.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('Admin', 'Data Steward', 'MDM Analyst', 'Viewer')),
    department TEXT,
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS logical_datasets (
    logical_dataset_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_code TEXT UNIQUE NOT NULL,
    logical_name TEXT UNIQUE NOT NULL,
    current_version_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS datasets (
    dataset_id INTEGER PRIMARY KEY AUTOINCREMENT,
    logical_dataset_id INTEGER NOT NULL REFERENCES logical_datasets(logical_dataset_id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL DEFAULT 1 CHECK (version_number >= 1),
    parent_version_id INTEGER REFERENCES datasets(dataset_id) ON DELETE SET NULL,
    original_filename TEXT NOT NULL,
    stored_filepath TEXT NOT NULL,
    file_extension TEXT NOT NULL CHECK (file_extension IN ('.csv', '.xlsx', '.xls')),
    sheet_name TEXT,
    file_size_bytes INTEGER NOT NULL CHECK (file_size_bytes >= 0),
    file_hash_sha256 TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    column_count INTEGER NOT NULL CHECK (column_count >= 0),
    business_key_columns_json TEXT NOT NULL DEFAULT '[]',
    is_current INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
    is_demo_data INTEGER NOT NULL DEFAULT 0 CHECK (is_demo_data IN (0, 1)),
    uploaded_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    uploaded_at TEXT NOT NULL,
    last_profiled_at TEXT,
    UNIQUE (logical_dataset_id, version_number)
);

CREATE TABLE IF NOT EXISTS dataset_columns (
    column_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
    column_order INTEGER NOT NULL,
    column_name TEXT NOT NULL,
    detected_dtype TEXT NOT NULL,
    semantic_type TEXT NOT NULL,
    total_count INTEGER NOT NULL CHECK (total_count >= 0),
    non_null_count INTEGER NOT NULL CHECK (non_null_count >= 0),
    missing_count INTEGER NOT NULL CHECK (missing_count >= 0),
    missing_pct REAL NOT NULL CHECK (missing_pct >= 0.0 AND missing_pct <= 100.0),
    unique_count INTEGER NOT NULL CHECK (unique_count >= 0),
    duplicate_freq INTEGER NOT NULL CHECK (duplicate_freq >= 0),
    min_value TEXT,
    max_value TEXT,
    is_empty_column INTEGER NOT NULL DEFAULT 0 CHECK (is_empty_column IN (0, 1)),
    is_constant_column INTEGER NOT NULL DEFAULT 0 CHECK (is_constant_column IN (0, 1)),
    is_potential_id INTEGER NOT NULL DEFAULT 0 CHECK (is_potential_id IN (0, 1)),
    is_business_key INTEGER NOT NULL DEFAULT 0 CHECK (is_business_key IN (0, 1)),
    key_order INTEGER,
    is_required INTEGER NOT NULL DEFAULT 0 CHECK (is_required IN (0, 1)),
    example_format TEXT NOT NULL DEFAULT '',
    business_description TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    technical_description TEXT NOT NULL DEFAULT '',
    is_primary_key INTEGER NOT NULL DEFAULT 0 CHECK (is_primary_key IN (0, 1)),
    is_foreign_key INTEGER NOT NULL DEFAULT 0 CHECK (is_foreign_key IN (0, 1)),
    is_unique_constraint INTEGER NOT NULL DEFAULT 0 CHECK (is_unique_constraint IN (0, 1)),
    allowed_values_json TEXT NOT NULL DEFAULT '[]',
    default_value TEXT,
    column_sensitivity TEXT NOT NULL DEFAULT 'Internal' CHECK (
        column_sensitivity IN ('Public', 'Internal', 'Confidential', 'Restricted')
    ),
    validation_notes TEXT NOT NULL DEFAULT '',
    description_updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    description_updated_at TEXT,
    UNIQUE (dataset_id, column_name)
);

CREATE TABLE IF NOT EXISTS metadata (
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
);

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

CREATE TABLE IF NOT EXISTS classifications (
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
);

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
);

CREATE TABLE IF NOT EXISTS data_quality_issues (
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
);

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

CREATE TABLE IF NOT EXISTS relationships (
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

CREATE TABLE IF NOT EXISTS migration_assessments (
    assessment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
    completeness_score REAL,
    uniqueness_score REAL,
    validity_score REAL,
    consistency_score REAL,
    referential_score REAL,
    overall_readiness_score REAL,
    readiness_tier TEXT NOT NULL CHECK (
        readiness_tier IN ('Ready', 'Needs Remediation', 'Not Ready', 'Cannot Assess - No Records')
    ),
    critical_issues_count INTEGER NOT NULL DEFAULT 0,
    warnings_count INTEGER NOT NULL DEFAULT 0,
    reviewed_issues_count INTEGER NOT NULL DEFAULT 0,
    evidence_json TEXT NOT NULL,
    weights_snapshot_json TEXT NOT NULL,
    recommended_actions TEXT NOT NULL,
    assessed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recommendations (
    recommendation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER NOT NULL REFERENCES datasets(dataset_id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('RETAIN', 'AUTOMATE', 'CONSOLIDATE', 'DECOMMISSION')),
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    risk_level TEXT NOT NULL CHECK (risk_level IN ('Low', 'Medium', 'High')),
    suggested_next_step TEXT NOT NULL,
    approval_status TEXT NOT NULL DEFAULT 'Pending Business Owner' CHECK (
        approval_status IN ('Pending Business Owner', 'Approved', 'Deferred', 'Rejected')
    ),
    approved_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    decision_notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    action_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scoring_config (
    config_key TEXT PRIMARY KEY,
    config_value_json TEXT NOT NULL,
    updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    updated_at TEXT NOT NULL
);

-- Indexes for fast dashboard, explorer, catalogue, and version queries
CREATE INDEX IF NOT EXISTS idx_datasets_logical_version ON datasets(logical_dataset_id, version_number DESC);
CREATE INDEX IF NOT EXISTS idx_datasets_current ON datasets(is_current);
CREATE INDEX IF NOT EXISTS idx_columns_dataset ON dataset_columns(dataset_id);
CREATE INDEX IF NOT EXISTS idx_metadata_status ON metadata(approval_status, dataset_status, department);
CREATE INDEX IF NOT EXISTS idx_issues_dataset_dim_sev ON data_quality_issues(dataset_id, dimension, severity, review_status);
CREATE INDEX IF NOT EXISTS idx_rel_parent_child ON relationships(parent_dataset_id, child_dataset_id, validation_status);
CREATE INDEX IF NOT EXISTS idx_assessments_dataset_time ON migration_assessments(dataset_id, assessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_recommendations_status ON recommendations(dataset_id, approval_status);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_classification_history_ds ON classification_history(dataset_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_quality_assessments_ds ON quality_assessments(dataset_id, assessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_quality_dim_assessment ON quality_dimension_results(assessment_id, dimension);
CREATE INDEX IF NOT EXISTS idx_quality_rule_assessment ON quality_rule_results(assessment_id, dimension);
CREATE INDEX IF NOT EXISTS idx_issue_review_history_issue ON issue_review_history(issue_id, reviewed_at DESC);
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
