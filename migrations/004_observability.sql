BEGIN;
SELECT pg_advisory_xact_lock(713004);
SET LOCAL search_path=yodel,pg_catalog;
-- Only wall-clock diagnostics. Never consult these fields for policy or replay.
ALTER TABLE runs ADD COLUMN IF NOT EXISTS predecessor jsonb;
ALTER TABLE changes ADD COLUMN IF NOT EXISTS received_at timestamptz DEFAULT statement_timestamp();
ALTER TABLE assessments ADD COLUMN IF NOT EXISTS assessed_at timestamptz;
ALTER TABLE intents ADD COLUMN IF NOT EXISTS queued_at timestamptz DEFAULT statement_timestamp();
ALTER TABLE checkpoints ADD COLUMN IF NOT EXISTS recorded_at timestamptz DEFAULT statement_timestamp();
ALTER TABLE entries ADD COLUMN IF NOT EXISTS recorded_at timestamptz DEFAULT statement_timestamp();
ALTER TABLE commands ADD COLUMN IF NOT EXISTS recorded_at timestamptz DEFAULT statement_timestamp();
COMMIT;
