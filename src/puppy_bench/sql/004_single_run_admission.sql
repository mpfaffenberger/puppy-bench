-- Re-evaluate verdicts produced under the old unconditional three-run policy.
-- New rows start at policy v1; existing rows are reset exactly once.
ALTER TABLE pull_requests
    ADD COLUMN IF NOT EXISTS verification_policy_version INTEGER NOT NULL DEFAULT 0;

UPDATE pull_requests
SET status = 'mined', failure_reason = '', baseline_tests = 0,
    verification_policy_version = 1, updated_at = now()
WHERE verification_policy_version < 1
  AND status IN ('rejected', 'verifying');

UPDATE pull_requests
SET verification_policy_version = 1
WHERE verification_policy_version < 1;

ALTER TABLE pull_requests
    ALTER COLUMN verification_policy_version SET DEFAULT 1;

ALTER TABLE repositories
    ADD COLUMN IF NOT EXISTS verification_policy_version INTEGER NOT NULL DEFAULT 0;

UPDATE repositories
SET status = 'mined', failure_reason = '', baseline_tests = 0,
    verification_policy_version = 1, updated_at = now()
WHERE verification_policy_version < 1 AND status = 'rejected';

UPDATE repositories
SET verification_policy_version = 1
WHERE verification_policy_version < 1;

ALTER TABLE repositories
    ALTER COLUMN verification_policy_version SET DEFAULT 1;
