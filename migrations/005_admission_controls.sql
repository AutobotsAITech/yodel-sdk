-- A separate operator login can append stop decisions, never mutate the ledger.
BEGIN;
SELECT pg_advisory_xact_lock(713005);
SET LOCAL search_path=pg_catalog,yodel;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='yodel_safety') THEN
        CREATE ROLE yodel_safety NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA yodel TO yodel_safety;
CREATE TABLE IF NOT EXISTS yodel.admission_controls(
    tenant text NOT NULL, scope text NOT NULL, target text NOT NULL,
    generation bigint GENERATED ALWAYS AS IDENTITY,
    stopped boolean NOT NULL, operator_name text NOT NULL, evidence text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant,scope,target,generation),
    CHECK (scope IN ('global','tenant','skill','provider','objective','withdrawal')),
    CHECK (CASE WHEN scope='global' THEN tenant='' ELSE tenant ~ '^[a-zA-Z0-9_.:-]{1,128}$' END),
    CHECK (CASE WHEN scope IN ('global','tenant') THEN target='' ELSE target ~ '^[a-zA-Z0-9_.:-]{1,128}$' END),
    CHECK (evidence ~ '^[a-f0-9]{64}$'));
ALTER TABLE yodel.admission_controls ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS visible_controls ON yodel.admission_controls;
CREATE POLICY visible_controls ON yodel.admission_controls FOR SELECT TO yodel_runtime
    USING (tenant IN ('',current_user::text));
DROP POLICY IF EXISTS all_controls ON yodel.admission_controls;
CREATE POLICY all_controls ON yodel.admission_controls FOR SELECT TO yodel_safety USING (true);
-- A runtime can only invalidate its own binding epoch. This never
-- clears a safety stop, which has a distinct scope and operator role.
DROP POLICY IF EXISTS observed_withdrawal ON yodel.admission_controls;
CREATE POLICY observed_withdrawal ON yodel.admission_controls FOR INSERT TO yodel_runtime
    WITH CHECK (tenant=current_user::text AND operator_name=current_user::text
                AND scope='withdrawal' AND NOT stopped);
GRANT INSERT(tenant,scope,target,stopped,operator_name,evidence) ON yodel.admission_controls TO yodel_runtime;
GRANT SELECT ON yodel.admission_controls TO yodel_runtime,yodel_safety;

-- One exclusive lock orders changes against the shared checks in all tenants.
-- A delayed resume cannot lift a newer stop. Preserve even cleared generations.
CREATE OR REPLACE FUNCTION yodel.admission_control(
    customer text, area text, subject text, stop boolean, expected bigint, receipt text
) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE prior bigint;
BEGIN
    PERFORM pg_advisory_xact_lock(713005);
    SELECT coalesce(max(generation),0) INTO prior FROM yodel.admission_controls
        WHERE tenant=customer AND scope=area AND target=subject;
    IF area='withdrawal' OR prior IS DISTINCT FROM expected OR (prior=0 AND NOT stop) THEN
        RAISE EXCEPTION 'CONTROL_VERSION';
    END IF;
    INSERT INTO yodel.admission_controls(tenant,scope,target,stopped,operator_name,evidence)
        VALUES(customer,area,subject,stop,session_user,receipt) RETURNING generation INTO prior;
    RETURN prior;
END $$;
REVOKE ALL ON FUNCTION yodel.admission_control FROM PUBLIC;
GRANT EXECUTE ON FUNCTION yodel.admission_control TO yodel_safety;
COMMIT;
