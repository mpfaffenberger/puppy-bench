ALTER TABLE pull_requests
    ADD COLUMN IF NOT EXISTS agent_test_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (agent_test_status IN ('pending', 'running', 'passed', 'failed', 'error')),
    ADD COLUMN IF NOT EXISTS agent_test_report JSONB,
    ADD COLUMN IF NOT EXISTS agent_test_transcript TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS agent_test_model TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS agent_tested_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_pull_requests_agent_test
    ON pull_requests(agent_test_status, classified_at);
