-- GCC Growth Engine SQLite Schema (Version 1)
-- Idempotent DDL; never drops or resets existing tables/data.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (LENGTH(TRIM(name)) > 0),
    domain TEXT NOT NULL UNIQUE CHECK (LENGTH(TRIM(domain)) > 0 AND domain = LOWER(TRIM(domain))),
    hq_country TEXT,
    india_city TEXT,
    industry TEXT,
    score REAL NOT NULL DEFAULT 0.0 CHECK (score >= 0.0),
    why_now TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'partial', 'failed')),
    params_json TEXT NOT NULL DEFAULT '{}',
    found INTEGER NOT NULL DEFAULT 0 CHECK (found >= 0),
    verified INTEGER NOT NULL DEFAULT 0 CHECK (verified >= 0),
    rejected INTEGER NOT NULL DEFAULT 0 CHECK (rejected >= 0),
    contacts_found INTEGER NOT NULL DEFAULT 0 CHECK (contacts_found >= 0),
    input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS triggers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE RESTRICT,
    trigger_type TEXT NOT NULL CHECK (LENGTH(TRIM(trigger_type)) > 0),
    summary TEXT NOT NULL CHECK (LENGTH(TRIM(summary)) > 0),
    event_date TEXT CHECK (
        event_date IS NULL
        OR event_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    source_url TEXT NOT NULL CHECK (
        source_url LIKE 'http://%' OR source_url LIKE 'https://%'
    ),
    evidence_quote TEXT NOT NULL CHECK (LENGTH(TRIM(evidence_quote)) > 0),
    verification_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        verification_status IN ('pending', 'verified', 'rejected', 'needs_review')
    ),
    verify_notes TEXT,
    rejection_reason TEXT,
    checked_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (company_id, source_url)
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    full_name TEXT,
    title TEXT NOT NULL CHECK (LENGTH(TRIM(title)) > 0),
    profile_url TEXT CHECK (
        profile_url IS NULL
        OR profile_url LIKE 'http://%'
        OR profile_url LIKE 'https://%'
    ),
    source_url TEXT CHECK (
        source_url IS NULL
        OR source_url LIKE 'http://%'
        OR source_url LIKE 'https://%'
    ),
    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low', 'not_found')),
    review_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        review_status IN ('pending', 'approved', 'rejected')
    ),
    checked_at TEXT,
    created_at TEXT NOT NULL,
    CHECK (confidence != 'not_found' OR (full_name IS NULL AND profile_url IS NULL)),
    CHECK (
        full_name IS NULL
        OR (
            LENGTH(TRIM(full_name)) > 0
            AND source_url IS NOT NULL
            AND LENGTH(TRIM(source_url)) > 0
        )
    )
);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    trigger_id INTEGER NOT NULL REFERENCES triggers(id) ON DELETE CASCADE,
    contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'linkedin')),
    kind TEXT NOT NULL CHECK (kind IN ('first', 'followup', 'objection')),
    subject TEXT,
    body TEXT NOT NULL CHECK (LENGTH(TRIM(body)) > 0),
    fact_check_status TEXT NOT NULL DEFAULT 'pending' CHECK (
        fact_check_status IN ('pending', 'passed', 'failed', 'needs_review')
    ),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (
        status IN ('draft', 'approved', 'sent_manually')
    ),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    entity_type TEXT NOT NULL CHECK (LENGTH(TRIM(entity_type)) > 0),
    entity_id INTEGER,
    stage TEXT NOT NULL CHECK (LENGTH(TRIM(stage)) > 0),
    action TEXT NOT NULL CHECK (LENGTH(TRIM(action)) > 0),
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contact_verification_details (
    contact_id INTEGER PRIMARY KEY REFERENCES contacts(id) ON DELETE CASCADE,
    employer TEXT,
    role_scope TEXT,
    ai_confidence TEXT CHECK (
        ai_confidence IS NULL OR ai_confidence IN ('high', 'medium', 'low', 'not_found')
    ),
    verified_confidence TEXT NOT NULL CHECK (
        verified_confidence IN ('high', 'medium', 'low', 'not_found')
    ),
    confidence_reason TEXT,
    evidence_quote TEXT,
    evidence_date TEXT CHECK (
        evidence_date IS NULL
        OR evidence_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    verification_notes_json TEXT NOT NULL DEFAULT '{}',
    is_selected INTEGER NOT NULL DEFAULT 0 CHECK (is_selected IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_scores (
    company_id INTEGER PRIMARY KEY REFERENCES companies(id) ON DELETE CASCADE,
    total_score INTEGER NOT NULL CHECK (total_score >= 0 AND total_score <= 8),
    priority TEXT NOT NULL CHECK (priority IN ('High', 'Medium', 'Low')),
    score_breakdown_json TEXT NOT NULL,
    selected_trigger_id INTEGER REFERENCES triggers(id) ON DELETE SET NULL,
    selected_contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    why_now_json TEXT NOT NULL DEFAULT '{}',
    rule_version TEXT NOT NULL,
    as_of_date TEXT NOT NULL CHECK (
        as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    research_timezone TEXT NOT NULL,
    scored_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS draft_metadata (
    draft_id INTEGER PRIMARY KEY REFERENCES drafts(id) ON DELETE CASCADE,
    parent_draft_id INTEGER REFERENCES drafts(id) ON DELETE SET NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    is_latest INTEGER NOT NULL DEFAULT 1 CHECK (is_latest IN (0, 1)),
    lifecycle_status TEXT NOT NULL DEFAULT 'generated' CHECK (
        lifecycle_status IN ('generated', 'needs_review', 'approved', 'rejected')
    ),
    linkedin_subtype TEXT CHECK (
        linkedin_subtype IS NULL OR linkedin_subtype IN ('direct_message', 'connection_request')
    ),
    relative_timing_days INTEGER CHECK (relative_timing_days IS NULL OR relative_timing_days >= 1),
    content_hash TEXT NOT NULL,
    context_hash TEXT NOT NULL,
    evidence_snapshot_json TEXT NOT NULL DEFAULT '{}',
    fact_check_details_json TEXT NOT NULL DEFAULT '{}',
    prompt_version TEXT NOT NULL,
    model_id TEXT NOT NULL,
    cta TEXT,
    personalization_reason TEXT,
    review_reason TEXT,
    reviewed_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL CHECK (job_type IN ('discover', 'verify', 'contacts', 'score', 'pipeline')),
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'completed', 'partially_completed', 'failed', 'cancelled')
    ),
    current_stage TEXT NOT NULL,
    progress_message TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    usage_json TEXT NOT NULL DEFAULT '{}',
    run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

-- Indexes for verification status, company relationships, run history and score
CREATE INDEX IF NOT EXISTS idx_companies_score ON companies(score DESC);
CREATE INDEX IF NOT EXISTS idx_triggers_verification_status ON triggers(verification_status);
CREATE INDEX IF NOT EXISTS idx_triggers_company_id ON triggers(company_id);
CREATE INDEX IF NOT EXISTS idx_triggers_run_id ON triggers(run_id);
CREATE INDEX IF NOT EXISTS idx_contacts_company_id ON contacts(company_id);
CREATE INDEX IF NOT EXISTS idx_drafts_company_id ON drafts(company_id);
CREATE INDEX IF NOT EXISTS idx_drafts_trigger_id ON drafts(trigger_id);
CREATE INDEX IF NOT EXISTS idx_drafts_contact_id ON drafts(contact_id);
CREATE INDEX IF NOT EXISTS idx_runs_started_at ON runs(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
CREATE INDEX IF NOT EXISTS idx_audit_logs_run_id ON audit_logs(run_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_entity ON audit_logs(entity_type, entity_id);
