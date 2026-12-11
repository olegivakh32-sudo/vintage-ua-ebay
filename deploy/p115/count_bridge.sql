BEGIN;
CREATE TABLE IF NOT EXISTS lotnexo_analysis.p115_count_requests (
    id text PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    case_id text NOT NULL CHECK (case_id ~ '^[a-f0-9]{32}$'),
    revision text NOT NULL CHECK (revision ~ '^[a-f0-9]{40}$'),
    receipt jsonb NOT NULL CHECK (octet_length(receipt::text) <= 12000),
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    state text NOT NULL DEFAULT 'STAGED',
    run text,
    tokens integer CHECK (tokens BETWEEN 1 AND 10000000),
    digest text GENERATED ALWAYS AS (receipt->>'payload_sha256') STORED NOT NULL,
    UNIQUE (case_id, revision, digest)
);
ALTER TABLE lotnexo_analysis.p115_count_requests
    ADD COLUMN IF NOT EXISTS diagnostic jsonb,
    ADD COLUMN IF NOT EXISTS ebay_result jsonb,
    ADD COLUMN IF NOT EXISTS last_dispatch timestamptz NOT NULL DEFAULT clock_timestamp();
ALTER TABLE lotnexo_analysis.p115_count_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON lotnexo_analysis.p115_count_requests FROM PUBLIC, anon, authenticated, service_role;
CREATE OR REPLACE FUNCTION lotnexo_analysis.count_bridge(operation text, tenant text, args jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, lotnexo_analysis AS $$
DECLARE
    row lotnexo_analysis.p115_count_requests%ROWTYPE;
    inserted boolean;
BEGIN
    IF tenant IS DISTINCT FROM 'owner' THEN RAISE EXCEPTION 'INVALID_SCOPE'; END IF;
    IF operation = 'stage' THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('p115_count', 0));
        DELETE FROM p115_count_requests WHERE created < clock_timestamp() - interval '7 days';
        UPDATE p115_count_requests SET state='FAILED' WHERE state IN ('STAGED','CLAIMED')
            AND created < clock_timestamp() - interval '15 minutes';
        SELECT * INTO row FROM p115_count_requests WHERE case_id=args->>'case'
            AND digest=args->'receipt'->>'payload_sha256' AND state='COUNTED'
            AND receipt->>'hold_sha256'=args->'receipt'->>'hold_sha256'
            AND receipt->>'candidate_sha256'=args->'receipt'->>'candidate_sha256'
            ORDER BY created DESC LIMIT 1;
        IF FOUND THEN RETURN jsonb_build_object('id',row.id,'new',false); END IF;
        INSERT INTO p115_count_requests(id, case_id, revision, receipt)
            VALUES(args->>'id', args->>'case', args->>'revision', args->'receipt')
            ON CONFLICT (case_id, revision, digest) DO NOTHING;
        inserted := FOUND;
        SELECT * INTO row FROM p115_count_requests
            WHERE case_id=args->>'case' AND revision=args->>'revision' AND digest=args->'receipt'->>'payload_sha256';
        IF NOT inserted AND row.state='RETRYABLE' AND row.run IS NULL
                AND row.tokens IS NULL AND row.last_dispatch <= clock_timestamp() - interval '60 seconds' THEN
            UPDATE p115_count_requests SET state='STAGED', last_dispatch=clock_timestamp(),
                created=clock_timestamp(), diagnostic=NULL WHERE id=row.id AND state='RETRYABLE';
            inserted := FOUND;
        END IF;
        RETURN jsonb_build_object('id',row.id,'new',inserted);
    ELSIF operation = 'diagnostic' THEN
        IF args->>'phase' NOT IN ('REF','REF_UNVERIFIED','DISPATCH','DISPATCH_UNCONFIRMED','PREPARED') THEN
            RAISE EXCEPTION 'INVALID_PHASE';
        END IF;
        UPDATE p115_count_requests SET diagnostic=COALESCE(diagnostic,'{}'::jsonb)
            || jsonb_build_object('phase',args->>'phase','http',args->'http',
                                   CASE WHEN args->>'phase' LIKE 'REF%' THEN 'ref_http' ELSE 'dispatch_http' END,
                                   args->'http') || CASE WHEN args->>'phase'='PREPARED' THEN
                jsonb_build_object('stage_ms',args->'elapsed_ms') ELSE '{}'::jsonb END
            WHERE id=args->>'id';
    ELSIF operation = 'retryable' THEN
        UPDATE p115_count_requests SET state='RETRYABLE'
            WHERE id=args->>'id' AND state='STAGED' AND run IS NULL AND tokens IS NULL;
    ELSIF operation = 'claim' THEN
        UPDATE p115_count_requests SET state='CLAIMED', run=args->>'run'
            WHERE id=args->>'id' AND state='STAGED' AND revision=args->>'revision'
            AND created >= clock_timestamp() - interval '15 minutes' RETURNING * INTO row;
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN jsonb_build_object('case',row.case_id,'receipt',row.receipt);
    ELSIF operation = 'progress' THEN
        UPDATE p115_count_requests SET diagnostic=COALESCE(diagnostic,'{}'::jsonb)
            || jsonb_build_object('runner_phase', 'COUNT', 'claim_ms', (args->>'elapsed_ms')::integer)
            WHERE id=args->>'id' AND run=args->>'run' AND revision=args->>'revision' AND state='CLAIMED';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'ebay_finish' THEN
        UPDATE p115_count_requests SET state='EBAY_READY',ebay_result=args->'metadata' || jsonb_build_object('checked_at',clock_timestamp())
            WHERE id=args->>'id' AND state='CLAIMED' AND run=args->>'run' AND revision=args->>'revision'
            AND receipt->>'kind'='EBAY_READ' AND digest=args->>'payload_sha256'
            AND octet_length((args->'metadata')::text) BETWEEN 1 AND 256000
            AND created >= clock_timestamp()-interval '15 minutes';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'finish' THEN
        UPDATE p115_count_requests SET state='COUNTED', tokens=(args->>'tokens')::integer,
            diagnostic=COALESCE(diagnostic,'{}'::jsonb) || jsonb_build_object('provider_ms',args->'elapsed_ms')
            WHERE id=args->>'id' AND state='CLAIMED' AND run=args->>'run' AND revision=args->>'revision'
            AND COALESCE(receipt->>'kind','')<>'EBAY_READ'
            AND receipt->>'payload_sha256'=args->>'payload_sha256'
            AND created >= clock_timestamp() - interval '15 minutes';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'reject' THEN
        UPDATE p115_count_requests SET state='FAILED' WHERE id=args->>'id'
            AND state='CLAIMED' AND run=args->>'run' AND revision=args->>'revision';
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'latest' THEN
        SELECT * INTO row FROM p115_count_requests WHERE case_id=args->>'case'
            AND receipt->>'hold_sha256'=args->>'hold' AND state='COUNTED'
            AND created >= clock_timestamp() - interval '7 days'
            ORDER BY created DESC LIMIT 1;
        RETURN to_jsonb(row.id);
    ELSIF operation = 'read' THEN
        SELECT * INTO row FROM p115_count_requests WHERE id=args->>'id'
            AND created >= clock_timestamp() - interval '7 days';
        IF NOT FOUND THEN RETURN NULL; END IF;
        IF row.state IN ('STAGED','CLAIMED') AND row.created < clock_timestamp() - interval '15 minutes' THEN
            UPDATE p115_count_requests SET state='FAILED' WHERE id=row.id
                AND state IN ('STAGED','CLAIMED') RETURNING * INTO row;
            IF NOT FOUND THEN SELECT * INTO row FROM p115_count_requests WHERE id=args->>'id'; END IF;
        END IF;
        RETURN jsonb_build_object('case',row.case_id,'receipt',row.receipt,'state',row.state,'tokens',row.tokens,'run',row.run,'ebay_result',row.ebay_result,'diagnostic',row.diagnostic);
    ELSE
        RAISE EXCEPTION 'INVALID_OPERATION';
    END IF;
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION lotnexo_analysis.count_bridge(text,text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION lotnexo_analysis.count_bridge(text,text,jsonb) TO service_role;
NOTIFY pgrst, 'reload schema';
COMMIT;
