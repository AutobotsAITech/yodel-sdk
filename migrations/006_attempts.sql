-- Exact model costs, in millionths of a dollar, and why a reply was refused.
-- Rows written before this keep null, and their cents still count.
BEGIN;
SELECT pg_advisory_xact_lock(713006);
SET LOCAL search_path=yodel,pg_catalog;
ALTER TABLE invocations ADD COLUMN IF NOT EXISTS micros bigint CHECK(micros>=0);
ALTER TABLE replies ADD COLUMN IF NOT EXISTS micros bigint CHECK(micros>=0);
ALTER TABLE replies ADD COLUMN IF NOT EXISTS detail jsonb;
COMMIT;
