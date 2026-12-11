BEGIN;
CREATE SCHEMA IF NOT EXISTS lotnexo_analysis;
REVOKE ALL ON SCHEMA lotnexo_analysis FROM PUBLIC, anon, authenticated;
GRANT USAGE ON SCHEMA lotnexo_analysis TO service_role;

CREATE TABLE IF NOT EXISTS lotnexo_analysis.permissions (
    owner text PRIMARY KEY,
    enabled boolean NOT NULL,
    lot bigint NOT NULL CHECK (lot BETWEEN 1 AND 40000),
    day bigint NOT NULL CHECK (day >= lot),
    month bigint NOT NULL CHECK (month BETWEEN day AND 1000000000)
);
CREATE TABLE IF NOT EXISTS lotnexo_analysis.jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner text NOT NULL,
    case_id text NOT NULL CHECK (case_id ~ '^[0-9a-f]{32}$'),
    seal text NOT NULL CHECK (seal ~ '^[0-9a-f]{64}$'),
    status text NOT NULL DEFAULT 'QUEUED' CHECK (status IN (
        'QUEUED', 'PREPARING', 'IN_FLIGHT', 'RECONCILE', 'RESULT_READY', 'IMPORTED', 'REVIEW')),
    created timestamptz NOT NULL DEFAULT now(),
    lease uuid,
    lease_until timestamptz,
    reserved bigint NOT NULL DEFAULT 0,
    spent bigint CHECK (spent BETWEEN 0 AND reserved),
    charged_on date,
    result text,
    UNIQUE (owner, case_id, seal)
);
ALTER TABLE lotnexo_analysis.permissions ENABLE ROW LEVEL SECURITY;
ALTER TABLE lotnexo_analysis.jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA lotnexo_analysis FROM PUBLIC, anon, authenticated, service_role;
CREATE INDEX IF NOT EXISTS p115_owner_status ON lotnexo_analysis.jobs(owner, status, created);
CREATE INDEX IF NOT EXISTS p115_owner_charged ON lotnexo_analysis.jobs(owner, charged_on);

CREATE OR REPLACE FUNCTION lotnexo_analysis.queue_command(operation text, tenant text, args jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO pg_catalog, lotnexo_analysis
AS $$
DECLARE
    job lotnexo_analysis.jobs%ROWTYPE;
    grant_row lotnexo_analysis.permissions%ROWTYPE;
    moment timestamptz := clock_timestamp();
    today date := (moment AT TIME ZONE 'UTC')::date;
    amount bigint;
    cap bigint;
    daily bigint;
    monthly bigint;
    output jsonb;
BEGIN
    IF tenant IS NULL OR tenant !~ '^[a-zA-Z0-9_-]{1,64}$' OR args IS NULL THEN
        RAISE EXCEPTION 'INVALID_SCOPE';
    END IF;
    IF operation IN ('authorize', 'revoke', 'begin_paid') THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('lotnexo_analysis:' || tenant, 0));
        moment := clock_timestamp();
        today := (moment AT TIME ZONE 'UTC')::date;
    END IF;
    CASE operation
    WHEN 'authorize' THEN
        INSERT INTO lotnexo_analysis.permissions VALUES (
            tenant, true, (args->>'lot')::bigint, (args->>'day')::bigint, (args->>'month')::bigint)
        ON CONFLICT (owner) DO UPDATE SET enabled=true, lot=EXCLUDED.lot, day=EXCLUDED.day, month=EXCLUDED.month;
    WHEN 'revoke' THEN
        UPDATE lotnexo_analysis.permissions SET enabled=false WHERE owner=tenant;
    WHEN 'enabled' THEN
        RETURN to_jsonb(COALESCE((SELECT enabled FROM lotnexo_analysis.permissions WHERE owner=tenant), false));
    WHEN 'enqueue' THEN
        INSERT INTO lotnexo_analysis.jobs(owner,case_id,seal) VALUES (tenant,args->>'case_id',args->>'seal')
        ON CONFLICT (owner,case_id,seal) DO NOTHING;
        IF args->>'refresh_revision' IN ('2', '3', '4', '5', '6', '7') THEN
            UPDATE lotnexo_analysis.jobs SET status='QUEUED',lease=NULL,lease_until=NULL
                WHERE owner=tenant AND case_id=args->>'case_id' AND seal=args->>'seal'
                AND status='IMPORTED' AND reserved=0 AND spent IS NULL AND charged_on IS NULL
                AND result IS NOT NULL AND ((result::jsonb->>'recognition_revision') IS NULL
                  OR (args->>'refresh_revision' IN ('3', '4', '5', '6', '7') AND result::jsonb->>'recognition_revision' = '2')
                  OR (args->>'refresh_revision' IN ('4', '5', '6', '7') AND result::jsonb->>'recognition_revision' = '3')
                  OR (args->>'refresh_revision' IN ('5', '6', '7') AND result::jsonb->>'recognition_revision' = '4')
                  OR (args->>'refresh_revision' IN ('6', '7') AND result::jsonb->>'recognition_revision' = '5')
                  OR (args->>'refresh_revision' = '7' AND result::jsonb->>'recognition_revision' = '6'));
        END IF;
        SELECT * INTO job FROM lotnexo_analysis.jobs WHERE owner=tenant
            AND case_id=args->>'case_id' AND seal=args->>'seal';
        RETURN to_jsonb(job);
    WHEN 'claim' THEN
        UPDATE lotnexo_analysis.jobs SET status='QUEUED',lease=NULL WHERE owner=tenant
            AND status='PREPARING' AND lease_until<=moment;
        UPDATE lotnexo_analysis.jobs SET status='RECONCILE' WHERE owner=tenant
            AND status='IN_FLIGHT' AND lease_until<=moment;
        SELECT * INTO job FROM lotnexo_analysis.jobs WHERE owner=tenant AND status='QUEUED'
            ORDER BY created,id LIMIT 1 FOR UPDATE SKIP LOCKED;
        IF NOT FOUND THEN RETURN NULL; END IF;
        UPDATE lotnexo_analysis.jobs SET status='PREPARING',lease=gen_random_uuid(),
            lease_until=moment+interval '10 minutes' WHERE id=job.id RETURNING * INTO job;
        RETURN to_jsonb(job);
    WHEN 'lookup' THEN
        SELECT jsonb_build_object('id',id,'status',status) INTO output FROM lotnexo_analysis.jobs
            WHERE owner=tenant AND case_id=args->>'case_id' AND seal=args->>'seal';
        RETURN output;
    WHEN 'ready_cases' THEN
        RETURN COALESCE((SELECT jsonb_agg(case_id ORDER BY case_id) FROM
            (SELECT DISTINCT case_id FROM lotnexo_analysis.jobs WHERE owner=tenant AND status='RESULT_READY') ready),
            '[]'::jsonb);
    WHEN 'results' THEN
        RETURN COALESCE((SELECT jsonb_agg(to_jsonb(j) ORDER BY created,id)
            FROM lotnexo_analysis.jobs j WHERE owner=tenant AND case_id=args->>'case_id' AND status='RESULT_READY'), '[]'::jsonb);
    WHEN 'imported' THEN
        UPDATE lotnexo_analysis.jobs SET status='IMPORTED'
            WHERE owner=tenant AND id=(args->>'id')::uuid AND status='RESULT_READY';
    WHEN 'reject' THEN
        UPDATE lotnexo_analysis.jobs SET status='REVIEW' WHERE owner=tenant
            AND id=(args->>'id')::uuid AND lease=(args->>'lease')::uuid AND status='PREPARING';
    WHEN 'begin_paid' THEN
        cap := (args->>'ceiling')::bigint;
        SELECT * INTO job FROM lotnexo_analysis.jobs WHERE owner=tenant
            AND id=(args->>'id')::uuid AND lease=(args->>'lease')::uuid
            AND status='PREPARING' AND lease_until>moment FOR UPDATE;
        IF NOT FOUND THEN RETURN jsonb_build_object('blocked','LEASE_LOST'); END IF;
        SELECT * INTO grant_row FROM lotnexo_analysis.permissions WHERE owner=tenant;
        IF NOT FOUND OR job.result IS NOT NULL OR NOT grant_row.enabled OR cap IS NULL OR cap<=0 OR cap>grant_row.lot THEN
            RETURN jsonb_build_object('blocked','NOT_AUTHORIZED');
        END IF;
        SELECT COALESCE(sum(COALESCE(spent,reserved)) FILTER (WHERE charged_on=today),0),
            COALESCE(sum(COALESCE(spent,reserved)),0) INTO daily,monthly
            FROM lotnexo_analysis.jobs WHERE owner=tenant AND charged_on>=date_trunc('month',today::timestamp)::date;
        IF daily+cap>grant_row.day OR monthly+cap>grant_row.month THEN
            RETURN jsonb_build_object('blocked','BUDGET_LIMIT');
        END IF;
        UPDATE lotnexo_analysis.jobs SET status='IN_FLIGHT',reserved=cap,charged_on=today,
            lease_until=moment+interval '10 minutes' WHERE id=job.id;
        RETURN jsonb_build_object('reservation',job.id,'ceiling',cap);
    WHEN 'finish' THEN
        amount := (args->>'spent')::bigint;
        SELECT * INTO job FROM lotnexo_analysis.jobs WHERE owner=tenant
            AND id=(args->>'id')::uuid AND lease=(args->>'lease')::uuid FOR UPDATE;
        IF NOT FOUND OR NOT (job.status IN ('IN_FLIGHT','RECONCILE')
                OR (job.status='PREPARING' AND job.lease_until>moment)) THEN
            RETURN jsonb_build_object('blocked','LEASE_LOST');
        END IF;
        IF (job.status='PREPARING' AND amount IS NOT NULL)
            OR (job.status<>'PREPARING' AND (amount IS NULL OR amount<0 OR amount>job.reserved))
            OR COALESCE(octet_length(args->>'result'),0) NOT BETWEEN 1 AND 256000 THEN
            RETURN jsonb_build_object('blocked','UNVERIFIED_CHARGE');
        END IF;
        UPDATE lotnexo_analysis.jobs SET status='RESULT_READY',result=args->>'result',spent=amount WHERE id=job.id;
    ELSE
        RAISE EXCEPTION 'UNKNOWN_OPERATION';
    END CASE;
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION lotnexo_analysis.queue_command(text,text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION lotnexo_analysis.queue_command(text,text,jsonb) TO service_role;
COMMIT;
