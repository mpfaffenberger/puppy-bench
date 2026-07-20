CREATE TABLE IF NOT EXISTS repositories (
    full_name TEXT PRIMARY KEY,
    stars INTEGER NOT NULL DEFAULT 0 CHECK (stars >= 0),
    candidates_seen INTEGER NOT NULL DEFAULT 0 CHECK (candidates_seen >= 0),
    status TEXT NOT NULL DEFAULT 'discovered'
        CHECK (status IN ('discovered', 'mined', 'verifying', 'good', 'rejected', 'error')),
    failure_reason TEXT NOT NULL DEFAULT '',
    baseline_tests INTEGER NOT NULL DEFAULT 0 CHECK (baseline_tests >= 0),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_checked_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pull_requests (
    repo_full_name TEXT NOT NULL REFERENCES repositories(full_name) ON DELETE CASCADE,
    pr_number INTEGER NOT NULL,
    title TEXT NOT NULL,
    issue_numbers INTEGER[] NOT NULL DEFAULT '{}',
    issue_texts TEXT[] NOT NULL DEFAULT '{}',
    base_ref TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    merged_at TIMESTAMPTZ NOT NULL,
    changed_files INTEGER NOT NULL,
    additions INTEGER NOT NULL,
    deletions INTEGER NOT NULL,
    ci_green BOOLEAN NOT NULL,
    stars INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'mined'
        CHECK (status IN ('mined', 'verifying', 'good', 'rejected', 'error')),
    failure_reason TEXT NOT NULL DEFAULT '',
    baseline_tests INTEGER NOT NULL DEFAULT 0 CHECK (baseline_tests >= 0),
    candidate_json JSONB NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_checked_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (repo_full_name, pr_number)
);

CREATE INDEX IF NOT EXISTS idx_repositories_status ON repositories(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_pull_requests_status ON pull_requests(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_pull_requests_merged ON pull_requests(merged_at DESC);
