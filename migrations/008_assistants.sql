-- The migration owner is separate from every runtime login.
BEGIN;
SELECT pg_advisory_xact_lock(713008);
SET LOCAL search_path=yodel,pg_catalog;

CREATE TABLE IF NOT EXISTS assistant_plans (
 tenant text DEFAULT current_user, id text, deployment text NOT NULL,
 version bigint NOT NULL DEFAULT 0, state jsonb NOT NULL,
 updated timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant,id));
CREATE INDEX IF NOT EXISTS assistant_queue ON assistant_plans(tenant,deployment,updated,id)
 WHERE state->>'status'='OPEN';

-- An unanswered reservation is a durable charge. Never delete it on worker loss.
CREATE TABLE IF NOT EXISTS assistant_calls (
 tenant text DEFAULT current_user, deployment text, objective text, slot text,
 fingerprint text NOT NULL, model text NOT NULL,
 tokens bigint NOT NULL CHECK(tokens>=0), micros bigint NOT NULL CHECK(micros>=0),
 outcome jsonb, started timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(tenant,deployment,objective,slot));

CREATE TABLE IF NOT EXISTS assistant_events (
 tenant text DEFAULT current_user, deployment text, kind text, id text, version bigint,
 recorded timestamptz NOT NULL DEFAULT clock_timestamp(), status text, operation text,
 PRIMARY KEY(tenant,kind,id,version));

DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['assistant_plans','assistant_calls','assistant_events']
 LOOP
   EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
   EXECUTE format('DROP POLICY IF EXISTS own_tenant ON %I',t);
   EXECUTE format('CREATE POLICY own_tenant ON %I USING (tenant=current_user::text) WITH CHECK (tenant=current_user::text)',t);
 END LOOP;
END $$;
GRANT SELECT,INSERT,UPDATE(state,version,updated) ON assistant_plans TO yodel_runtime;
GRANT SELECT,INSERT,UPDATE(outcome,tokens,micros) ON assistant_calls TO yodel_runtime;
GRANT SELECT ON assistant_events TO yodel_runtime;

-- Record transitions transactionally. Only the owner can modify the audit trail.
CREATE OR REPLACE FUNCTION yodel.record_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
BEGIN
 IF TG_TABLE_NAME='assistant_plans' THEN
   INSERT INTO yodel.assistant_events(tenant,deployment,kind,id,version,status)
   VALUES(NEW.tenant,NEW.deployment,'plan',NEW.id,NEW.version,NEW.state->>'status');
 ELSE
   INSERT INTO yodel.assistant_events(tenant,deployment,kind,id,version,status,operation)
   VALUES(NEW.tenant,NEW.deployment,'run',NEW.id,NEW.version,NEW.state->>'result',NEW.operation);
 END IF;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION yodel.record_transition() FROM PUBLIC;
DROP TRIGGER IF EXISTS assistant_transition ON assistant_plans;
CREATE TRIGGER assistant_transition AFTER INSERT OR UPDATE OF version ON assistant_plans
 FOR EACH ROW EXECUTE FUNCTION yodel.record_transition();
DROP TRIGGER IF EXISTS runner_transition ON runner_records;
CREATE TRIGGER runner_transition AFTER INSERT OR UPDATE OF version ON runner_records
 FOR EACH ROW WHEN (NEW.state->'context' ? 'assistantPlan')
 EXECUTE FUNCTION yodel.record_transition();
COMMIT;
