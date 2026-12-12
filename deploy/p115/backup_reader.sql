-- Run once as the authorized schema administrator in the P115 project.
BEGIN;
CREATE ROLE p116_backup_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
    NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE p116_backup_reader SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA lotnexo_analysis TO p116_backup_reader;

DO $$
DECLARE
    name text;
    target regclass;
BEGIN
    FOREACH name IN ARRAY ARRAY['permissions','jobs','owner_sessions',
                               'p115_count_requests','p115_paid_requests','storage_traffic'] LOOP
        target := to_regclass(format('lotnexo_analysis.%I', name));
        IF name = 'storage_traffic' AND target IS NULL THEN CONTINUE; END IF;
        IF target IS NULL OR NOT (SELECT relrowsecurity FROM pg_class WHERE oid=target) THEN
            RAISE EXCEPTION 'Required RLS table missing: %', name;
        END IF;
        IF EXISTS (
            SELECT FROM pg_policy
            WHERE polrelid=target AND NOT polpermissive AND polcmd IN ('*','r')
              AND (0::oid=ANY(polroles) OR to_regrole('p116_backup_reader')::oid=ANY(polroles))
        ) THEN
            RAISE EXCEPTION 'Restrictive policy requires an explicit completeness review: %', name;
        END IF;
        EXECUTE format('GRANT SELECT ON %s TO p116_backup_reader', target);
        EXECUTE format('CREATE POLICY p116_backup_read ON %s AS PERMISSIVE FOR SELECT TO p116_backup_reader USING (true)', target);
        IF has_table_privilege('p116_backup_reader',target,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
           OR has_any_column_privilege('p116_backup_reader',target,'INSERT,UPDATE,REFERENCES') THEN
            RAISE EXCEPTION 'Unexpected write permission: %', name;
        END IF;
    END LOOP;
    IF has_schema_privilege('p116_backup_reader','lotnexo_analysis','CREATE') OR EXISTS (
        SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='lotnexo_analysis' AND has_function_privilege('p116_backup_reader',p.oid,'EXECUTE')
    ) THEN
        RAISE EXCEPTION 'Unexpected schema or function permission';
    END IF;
END;
$$;
COMMIT;
