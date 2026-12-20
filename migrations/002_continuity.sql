BEGIN;
SELECT pg_advisory_xact_lock(713002);
SET LOCAL search_path=yodel,pg_catalog;

-- The tenant feed is serialized at append/cursor capture, not by sequence allocation.
CREATE TABLE IF NOT EXISTS changes(
 tenant text DEFAULT current_user, cursor bigint, event text NOT NULL, entity text NOT NULL,
 version bigint NOT NULL CHECK(version>0), body jsonb NOT NULL,
 PRIMARY KEY(tenant,cursor), UNIQUE(tenant,event), UNIQUE(tenant,entity,version));
CREATE TABLE IF NOT EXISTS resolutions(
 tenant text DEFAULT current_user, request text, decision jsonb NOT NULL,
 PRIMARY KEY(tenant,request));
CREATE TABLE IF NOT EXISTS interests(
 tenant text DEFAULT current_user, root text, revision int, entity text,
 subject boolean NOT NULL, dependencies text[] NOT NULL, mode text NOT NULL,
 baseline bigint NOT NULL, assessed bigint NOT NULL, highest bigint NOT NULL,
 captured bigint NOT NULL, confirmed boolean DEFAULT false NOT NULL,
 valid boolean DEFAULT true NOT NULL, paused boolean DEFAULT false NOT NULL,
 retired boolean DEFAULT false NOT NULL, suppression bigint,
 PRIMARY KEY(tenant,root,revision,entity));
CREATE UNIQUE INDEX IF NOT EXISTS one_subject ON interests(tenant,root,revision) WHERE subject;
CREATE INDEX IF NOT EXISTS reverse_interest ON interests(tenant,entity,root,revision) WHERE NOT retired;
CREATE TABLE IF NOT EXISTS assessments(
 tenant text DEFAULT current_user, root text, revision int, cursor bigint,
 result text, contiguous bigint, PRIMARY KEY(tenant,root,revision,cursor),
 FOREIGN KEY(tenant,cursor) REFERENCES changes);
CREATE INDEX IF NOT EXISTS pending_assessment ON assessments(tenant,cursor) WHERE result IS NULL;
CREATE TABLE IF NOT EXISTS searches(
 tenant text DEFAULT current_user, root text, generation int, query jsonb NOT NULL,
 captured bigint NOT NULL, cutoff bigint NOT NULL, refresh bigint NOT NULL,
 coverage text NOT NULL, outcome text, matches jsonb, charged int DEFAULT 0,
 PRIMARY KEY(tenant,root,generation));
CREATE TABLE IF NOT EXISTS runs(
 tenant text DEFAULT current_user, id text, principal text NOT NULL, agent text NOT NULL,
 seq bigint NOT NULL DEFAULT 0, fence bigint NOT NULL DEFAULT 1,
 manifest jsonb NOT NULL, state jsonb NOT NULL, status text NOT NULL DEFAULT 'ACTIVE',
 PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS checkpoints(
 tenant text DEFAULT current_user, id text, seq bigint, fence bigint NOT NULL,
 event text NOT NULL, body jsonb NOT NULL, PRIMARY KEY(tenant,id,seq),
 FOREIGN KEY(tenant,id) REFERENCES runs);
CREATE TABLE IF NOT EXISTS mappings(
 tenant text DEFAULT current_user, id text, migration text, prior jsonb NOT NULL,
 target jsonb NOT NULL, state_digest text NOT NULL, fence bigint NOT NULL,
 PRIMARY KEY(tenant,id,migration), FOREIGN KEY(tenant,id) REFERENCES runs);
CREATE TABLE IF NOT EXISTS intents(
 tenant text DEFAULT current_user, ref text, id text NOT NULL, seq bigint NOT NULL,
 fence bigint NOT NULL, kind text NOT NULL, published boolean NOT NULL DEFAULT false,
 PRIMARY KEY(tenant,ref), UNIQUE(tenant,id,seq,kind), FOREIGN KEY(tenant,id) REFERENCES runs);
CREATE TABLE IF NOT EXISTS notices(
 tenant text DEFAULT current_user, id text, seq bigint, body jsonb NOT NULL,
 PRIMARY KEY(tenant,id,seq));
DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['changes','resolutions','interests','assessments','searches',
                           'runs','checkpoints','mappings','intents','notices']
 LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
    EXECUTE format('DROP POLICY IF EXISTS own_tenant ON %I',t);
    EXECUTE format('CREATE POLICY own_tenant ON %I USING (tenant=current_user::text COLLATE "default") WITH CHECK (tenant=current_user::text COLLATE "default")',t);
    EXECUTE format('GRANT SELECT, INSERT ON %I TO yodel_runtime',t);
 END LOOP;
END $$;
GRANT UPDATE ON interests,assessments,searches,runs,intents TO yodel_runtime;
COMMIT;
