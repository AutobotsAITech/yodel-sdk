BEGIN;
SELECT pg_advisory_xact_lock(713003);
SET LOCAL search_path=yodel,pg_catalog;
CREATE TABLE IF NOT EXISTS invocations(
 tenant text DEFAULT current_user, objective text, invocation text,
 principal text NOT NULL, agent text NOT NULL, fingerprint text NOT NULL,
 revision text NOT NULL, model text NOT NULL, prompt text NOT NULL,
 tokens int NOT NULL CHECK(tokens>0), cents int NOT NULL CHECK(cents>=0),
 PRIMARY KEY(tenant,objective,invocation));
CREATE TABLE IF NOT EXISTS replies(
 tenant text DEFAULT current_user, objective text, invocation text,
 disposition text NOT NULL, artifact jsonb NOT NULL,
 tokens int NOT NULL CHECK(tokens>=0), cents int NOT NULL CHECK(cents>=0),
 PRIMARY KEY(tenant,objective,invocation),
 FOREIGN KEY(tenant,objective,invocation) REFERENCES invocations);
DO $$
DECLARE t text;
BEGIN
 FOREACH t IN ARRAY ARRAY['invocations','replies']
 LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY',t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY',t);
    EXECUTE format('DROP POLICY IF EXISTS own_tenant ON %I',t);
    EXECUTE format('CREATE POLICY own_tenant ON %I USING (tenant=current_user::text COLLATE "default") WITH CHECK (tenant=current_user::text COLLATE "default")',t);
    EXECUTE format('GRANT SELECT, INSERT ON %I TO yodel_runtime',t);
 END LOOP;
END $$;
COMMIT;
