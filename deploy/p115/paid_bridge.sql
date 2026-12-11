BEGIN;
CREATE TABLE IF NOT EXISTS lotnexo_analysis.p115_paid_requests (
    id text PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    case_id text NOT NULL CHECK (case_id ~ '^[a-f0-9]{32}$'),
    hold_sha text UNIQUE NOT NULL CHECK (hold_sha ~ '^[a-f0-9]{64}$'),
    revision text NOT NULL CHECK (revision ~ '^[a-f0-9]{40}$'),
    count_id text NOT NULL,
    ceiling integer NOT NULL CHECK (ceiling BETWEEN 1 AND 40000),
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    charged_on date,
    run text,
    state text NOT NULL DEFAULT 'STAGED',
    lineage jsonb NOT NULL,
    digest text NOT NULL,
    tokens integer NOT NULL CHECK (tokens BETWEEN 1 AND 28000),
    spent integer CHECK (spent BETWEEN 0 AND ceiling),
    result jsonb
);
ALTER TABLE lotnexo_analysis.p115_paid_requests
    ADD COLUMN IF NOT EXISTS provider_request_id text,
    ADD COLUMN IF NOT EXISTS provider_response jsonb;
ALTER TABLE lotnexo_analysis.p115_paid_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON lotnexo_analysis.p115_paid_requests FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION lotnexo_analysis.paid_bridge(operation text, tenant text, args jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, lotnexo_analysis AS $$
DECLARE
    quote lotnexo_analysis.p115_count_requests%ROWTYPE;
    job lotnexo_analysis.p115_paid_requests%ROWTYPE;
    today date := (clock_timestamp() AT TIME ZONE 'UTC')::date;
    today_spent bigint;
    month_spent bigint;
BEGIN
    IF tenant IS DISTINCT FROM 'owner' THEN RAISE EXCEPTION 'INVALID_SCOPE'; END IF;
    IF operation = 'stage' THEN
        SELECT * INTO quote FROM p115_count_requests WHERE id=args->>'count_id' AND state='COUNTED'
            AND case_id=args->>'case' AND receipt->>'hold_sha256'=args->>'hold'
            AND receipt->>'payload_sha256'=args->>'digest'
            AND receipt->>'candidate_sha256'=args->'lineage'->'candidate'->>'archive_sha256';
        IF NOT FOUND OR quote.tokens IS NULL OR quote.tokens+12000 IS DISTINCT FROM (args->>'ceiling')::integer
            OR quote.run IS DISTINCT FROM args->>'count_run' THEN RETURN NULL; END IF;
        INSERT INTO p115_paid_requests(id,case_id,hold_sha,revision,count_id,ceiling,lineage,digest,tokens)
            VALUES(args->>'id',args->>'case',args->>'hold',args->>'revision',quote.id,
                   quote.tokens+12000,args->'lineage',quote.digest,quote.tokens)
            ON CONFLICT(hold_sha) DO NOTHING RETURNING * INTO job;
        RETURN to_jsonb(job.id);
    ELSIF operation = 'claim' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('lotnexo_analysis:owner',0));
        SELECT * INTO job FROM p115_paid_requests WHERE id=args->>'id' AND state='STAGED'
            AND revision=args->>'revision' AND created >= clock_timestamp()-interval '15 minutes' FOR UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF EXISTS(SELECT 1 FROM jobs WHERE owner='owner' AND seal=job.hold_sha AND charged_on IS NOT NULL) THEN
            RETURN NULL;
        END IF;
        SELECT COALESCE(sum(amount) FILTER (WHERE ledger_date=today),0), COALESCE(sum(amount),0)
        INTO today_spent,month_spent FROM (
            SELECT charged_on AS ledger_date, COALESCE(spent,reserved) amount FROM jobs WHERE owner='owner'
            UNION ALL
            SELECT charged_on, COALESCE(spent,ceiling) FROM p115_paid_requests
        ) ledger WHERE ledger_date>=date_trunc('month',today::timestamp)::date;
        IF today_spent+job.ceiling > (args->>'day_cap')::integer
            OR month_spent+job.ceiling > (args->>'month_cap')::integer
            OR args->>'day_cap' IS NULL OR args->>'month_cap' IS NULL THEN RETURN NULL; END IF;
        UPDATE p115_paid_requests SET state='IN_FLIGHT',run=args->>'run',charged_on=today WHERE id=job.id;
        RETURN jsonb_build_object('tokens',job.tokens,'digest',job.digest,'ceiling',job.ceiling);
    ELSIF operation = 'checkpoint' THEN
        UPDATE p115_paid_requests SET provider_request_id=args->>'request_id'
            WHERE id=args->>'id' AND revision=args->>'revision' AND run=args->>'run' AND state='IN_FLIGHT'
            AND args->>'request_id' ~ '^[A-Za-z0-9_-]{1,128}$'
            AND (provider_request_id IS NULL OR provider_request_id=args->>'request_id');
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'receive' THEN
        UPDATE p115_paid_requests SET state='RECEIVED',provider_response=args->'response'
            WHERE id=args->>'id' AND revision=args->>'revision' AND run=args->>'run' AND state='IN_FLIGHT'
            AND jsonb_typeof(args->'response')='object'
            AND octet_length((args->'response')::text) BETWEEN 1 AND 256000;
        IF FOUND THEN RETURN 'true'::jsonb; END IF;
        RETURN to_jsonb(EXISTS (SELECT 1 FROM p115_paid_requests WHERE id=args->>'id'
             AND revision=args->>'revision' AND run=args->>'run'
             AND provider_response=args->'response'));
    ELSIF operation = 'settle_unusable' THEN
        UPDATE p115_paid_requests SET state='BILLED_REVIEW',spent=(args->>'spent')::integer
            WHERE id=args->>'id' AND state='RECEIVED';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'finish' THEN
        UPDATE p115_paid_requests SET state='RESULT_READY',spent=(args->>'spent')::integer,result=args->'result'
            WHERE id=args->>'id' AND revision=args->>'revision' AND run=args->>'run' AND state='RECEIVED'
            AND octet_length((args->'result')::text) BETWEEN 1 AND 256000;
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'imported' THEN
        UPDATE p115_paid_requests SET state='IMPORTED' WHERE id=args->>'id' AND state='RESULT_READY';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'ready' THEN
        RETURN COALESCE((SELECT jsonb_agg(id ORDER BY created)
            FROM p115_paid_requests WHERE state IN ('RECEIVED','RESULT_READY')), '[]'::jsonb);
    ELSIF operation = 'lookup' THEN
        SELECT * INTO job FROM p115_paid_requests WHERE case_id=args->>'case'
            AND hold_sha=args->>'hold';
        RETURN to_jsonb(job.id);
    ELSIF operation = 'read' THEN
        SELECT * INTO job FROM p115_paid_requests WHERE id=args->>'id';
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN to_jsonb(job);
    ELSE
        RAISE EXCEPTION 'INVALID_OPERATION';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION lotnexo_analysis.paid_bridge(text,text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION lotnexo_analysis.paid_bridge(text,text,jsonb) TO service_role;
NOTIFY pgrst, 'reload schema';
COMMIT;
