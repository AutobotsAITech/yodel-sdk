-- Public Runner storage. The deployment owner grants a worker a finite allowance.
BEGIN;
SELECT pg_advisory_xact_lock(713007);
SET LOCAL search_path=yodel,pg_catalog;

CREATE TABLE IF NOT EXISTS runner_deployments(
 tenant text, module text, pin text NOT NULL CHECK(length(pin)=64),
 expires timestamptz NOT NULL, write_limit bigint NOT NULL CHECK(write_limit >= 0),
 spend_limit_cents bigint NOT NULL DEFAULT 0 CHECK(spend_limit_cents >= 0),
 -- PostgreSQL requires an update privilege to take a row lock.
 lock_slot boolean NOT NULL DEFAULT false CHECK(NOT lock_slot),
 PRIMARY KEY(tenant,module));

CREATE TABLE IF NOT EXISTS runner_records(
 tenant text DEFAULT current_user, id text, module text NOT NULL,
 deployment text NOT NULL, subject text NOT NULL, state jsonb NOT NULL,
 version bigint NOT NULL DEFAULT 0, due text COLLATE "C",
 unresolved boolean NOT NULL DEFAULT false, operation text,
 claims text[] NOT NULL DEFAULT '{}', held text COLLATE "C",
 holder text, leased_until timestamptz,
 PRIMARY KEY(tenant,id), UNIQUE(tenant,operation));
CREATE INDEX IF NOT EXISTS runner_due ON runner_records(tenant,module,deployment,due,id)
 WHERE due IS NOT NULL;
CREATE INDEX IF NOT EXISTS runner_open ON runner_records(tenant,subject) WHERE unresolved;
CREATE INDEX IF NOT EXISTS runner_claims ON runner_records USING gin(claims);

CREATE TABLE IF NOT EXISTS runner_admissions(
 tenant text DEFAULT current_user, module text, id text, operation text NOT NULL,
 cents bigint NOT NULL CHECK(cents >= 0), deployment text NOT NULL, admitted timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant,module,id), FOREIGN KEY(tenant,id) REFERENCES runner_records);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['runner_deployments','runner_records','runner_admissions']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
        EXECUTE format('DROP POLICY IF EXISTS own_tenant ON %I',t);
        EXECUTE format('CREATE POLICY own_tenant ON %I USING (tenant=current_user::text) WITH CHECK (tenant=current_user::text)',t);
    END LOOP;
END $$;
GRANT SELECT,UPDATE(lock_slot) ON runner_deployments TO yodel_runtime;
GRANT SELECT,INSERT,UPDATE ON runner_records TO yodel_runtime;
GRANT SELECT,INSERT ON runner_admissions TO yodel_runtime;
COMMIT;
