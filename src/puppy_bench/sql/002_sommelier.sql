ALTER TABLE pull_requests
    ADD COLUMN IF NOT EXISTS classifier_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (classifier_status IN ('pending', 'classifying', 'recommended', 'not_recommended', 'error')),
    ADD COLUMN IF NOT EXISTS utility_score DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS classification JSONB,
    ADD COLUMN IF NOT EXISTS classifier_model TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS classifier_prompt_version TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS classifier_input_hash TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS classified_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_pull_requests_classifier
    ON pull_requests(classifier_status, utility_score DESC NULLS LAST);
