-- One database login per sandbox tenant. The migration owner is never a runtime login.
BEGIN;
SELECT pg_advisory_xact_lock(713001);
DO $$
BEGIN
    IF current_setting('server_version_num')::int < 140000 THEN
        RAISE EXCEPTION 'Requires PostgreSQL 14 or newer';
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='yodel_runtime') THEN
        CREATE ROLE yodel_runtime NOLOGIN;
    END IF;
END $$;
CREATE SCHEMA IF NOT EXISTS yodel;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA yodel TO yodel_runtime;
SET LOCAL search_path=yodel,pg_catalog;

CREATE TABLE IF NOT EXISTS commands(
 tenant text DEFAULT current_user, actor text, command_id text, fingerprint text NOT NULL,
 result jsonb NOT NULL, PRIMARY KEY(tenant,actor,command_id));
CREATE TABLE IF NOT EXISTS objectives(
 tenant text DEFAULT current_user, id text, principal text NOT NULL, agent text NOT NULL,
 seq bigint NOT NULL DEFAULT 0, revision int NOT NULL DEFAULT 1,
 PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS plans(
 tenant text DEFAULT current_user, objective text, revision int, operation text NOT NULL,
 document jsonb NOT NULL, review text NOT NULL, PRIMARY KEY(tenant,objective,revision),
 UNIQUE(tenant,operation), FOREIGN KEY(tenant,objective) REFERENCES objectives);
CREATE TABLE IF NOT EXISTS operations(
 tenant text DEFAULT current_user, id text, phase text NOT NULL, sender text NOT NULL DEFAULT 'NONE',
 accounting text NOT NULL DEFAULT 'EMPTY', closure text NOT NULL DEFAULT 'OPEN',
 fence bigint NOT NULL DEFAULT 1, owner text, next_review bigint, escalation bigint,
 PRIMARY KEY(tenant,id), FOREIGN KEY(tenant,id) REFERENCES plans(tenant,operation));
CREATE TABLE IF NOT EXISTS attempts(
 tenant text DEFAULT current_user, operation text, attempt int CHECK(attempt>0),
 root text NOT NULL, slot int NOT NULL DEFAULT 1, fence bigint NOT NULL, provider_key text NOT NULL,
 payload_digest text NOT NULL, admitted bigint NOT NULL, handoff bigint, sender_digest text,
 PRIMARY KEY(tenant,operation,attempt), UNIQUE(tenant,root,slot), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE TABLE IF NOT EXISTS approvals(
 tenant text DEFAULT current_user, operation text, role text, decision text NOT NULL,
 fingerprint text NOT NULL, expires bigint NOT NULL, used boolean NOT NULL DEFAULT false,
 revoked boolean NOT NULL DEFAULT false, PRIMARY KEY(tenant,operation,role),
 UNIQUE(tenant,decision), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE TABLE IF NOT EXISTS grants(
 tenant text DEFAULT current_user, operation text, reference text NOT NULL, fence bigint NOT NULL,
 expires bigint NOT NULL, used boolean NOT NULL DEFAULT false, PRIMARY KEY(tenant,operation),
 UNIQUE(tenant,reference), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE TABLE IF NOT EXISTS claims(
 tenant text DEFAULT current_user, business_key text, operation text, protection int8range NOT NULL,
 PRIMARY KEY(tenant,business_key,operation), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE TABLE IF NOT EXISTS budgets(
 tenant text DEFAULT current_user, owner text, meter text, ceiling numeric NOT NULL CHECK(ceiling>=0),
 used numeric NOT NULL DEFAULT 0 CHECK(used>=0), held numeric NOT NULL DEFAULT 0 CHECK(held>=0),
 PRIMARY KEY(tenant,owner,meter));
CREATE TABLE IF NOT EXISTS meter_groups(
 tenant text DEFAULT current_user, operation text, owner text, meter text,
 remaining numeric NOT NULL CHECK(remaining>=0), PRIMARY KEY(tenant,operation,owner,meter),
 FOREIGN KEY(tenant,operation) REFERENCES operations, FOREIGN KEY(tenant,owner,meter) REFERENCES budgets);
CREATE TABLE IF NOT EXISTS entries(
 tenant text DEFAULT current_user, operation text, owner text, meter text, event text,
 held_delta numeric NOT NULL, used_delta numeric NOT NULL,
 PRIMARY KEY(tenant,operation,owner,meter,event),
 FOREIGN KEY(tenant,operation,owner,meter) REFERENCES meter_groups);
CREATE TABLE IF NOT EXISTS inbox(
 tenant text DEFAULT current_user, issuer text, event text, fingerprint text NOT NULL,
 operation text NOT NULL, disposition text NOT NULL, PRIMARY KEY(tenant,issuer,event));
CREATE TABLE IF NOT EXISTS evidence(
 tenant text DEFAULT current_user, issuer text, event text, operation text NOT NULL,
 effect text, proof jsonb NOT NULL, PRIMARY KEY(tenant,issuer,event),
 FOREIGN KEY(tenant,operation) REFERENCES operations, FOREIGN KEY(tenant,issuer,event) REFERENCES inbox);
CREATE INDEX IF NOT EXISTS evidence_by_operation ON evidence(tenant,operation);
CREATE TABLE IF NOT EXISTS outbox(
 tenant text DEFAULT current_user, operation text, kind text, done boolean DEFAULT false NOT NULL,
 PRIMARY KEY(tenant,operation,kind), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(tenant,kind,operation) WHERE NOT done;
CREATE TABLE IF NOT EXISTS audit(
 tenant text DEFAULT current_user, aggregate text, seq bigint, previous text NOT NULL,
 entry jsonb NOT NULL, seal text NOT NULL, PRIMARY KEY(tenant,aggregate,seq));
CREATE TABLE IF NOT EXISTS catalog(
 tenant text DEFAULT current_user, subject text, version bigint, item jsonb NOT NULL,
 PRIMARY KEY(tenant,subject,version));
CREATE TABLE IF NOT EXISTS controls(
 tenant text DEFAULT current_user, version bigint, body jsonb NOT NULL, PRIMARY KEY(tenant,version));
CREATE TABLE IF NOT EXISTS local_records(
 tenant text DEFAULT current_user, operation text, value jsonb NOT NULL,
 PRIMARY KEY(tenant,operation), FOREIGN KEY(tenant,operation) REFERENCES operations);
CREATE TABLE IF NOT EXISTS receipts(
 tenant text DEFAULT current_user, operation text, outcome jsonb NOT NULL,
 PRIMARY KEY(tenant,operation), FOREIGN KEY(tenant,operation) REFERENCES operations);
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['commands','objectives','plans','operations','attempts','approvals',
        'grants','claims','budgets','meter_groups','entries','inbox','evidence','outbox','audit','controls','receipts','catalog','local_records']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
        EXECUTE format('DROP POLICY IF EXISTS own_tenant ON %I',t);
        -- current_user is a name with collation "C". Compare it as text in the
        -- column collation, so tenant, the first key column, stays indexable.
        EXECUTE format('CREATE POLICY own_tenant ON %I USING (tenant=current_user::text COLLATE "default") WITH CHECK (tenant=current_user::text COLLATE "default")',t);
        EXECUTE format('GRANT SELECT, INSERT ON %I TO yodel_runtime',t);
    END LOOP;
END $$;
GRANT UPDATE ON operations,objectives,claims,budgets,meter_groups,outbox TO yodel_runtime;
GRANT UPDATE(used,revoked) ON approvals TO yodel_runtime;
GRANT UPDATE(used) ON grants TO yodel_runtime;
GRANT UPDATE(handoff,sender_digest) ON attempts TO yodel_runtime;
COMMIT;
