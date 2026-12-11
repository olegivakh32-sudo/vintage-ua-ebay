BEGIN;
DO $$
DECLARE
    id text := repeat('1',32);
    revision text := repeat('a',40);
    args jsonb := jsonb_build_object('id',id,'case',repeat('2',32),'revision',revision,
                          'receipt',jsonb_build_object('payload_sha256',repeat('b',64)));
    run_args jsonb := jsonb_build_object('id',id,'run','123','revision',revision);
BEGIN
    IF lotnexo_analysis.count_bridge('stage','owner',args)->>'new' <> 'true' OR
       lotnexo_analysis.count_bridge('stage','owner',args || jsonb_build_object('id',repeat('3',32)))->>'new' <> 'false' THEN
        RAISE EXCEPTION 'dedup failed';
    END IF;
    PERFORM lotnexo_analysis.count_bridge('diagnostic','owner',jsonb_build_object('id',id,'phase','DISPATCH','http',403));
    PERFORM lotnexo_analysis.count_bridge('retryable','owner',args);
    IF lotnexo_analysis.count_bridge('stage','owner',args)->>'new' <> 'false' THEN
        RAISE EXCEPTION 'retry cooldown bypass';
    END IF;
    IF lotnexo_analysis.count_bridge('read','owner',args)->'diagnostic'->>'http' <> '403' THEN
        RAISE EXCEPTION 'diagnostic missing';
    END IF;
    UPDATE lotnexo_analysis.p115_count_requests SET last_dispatch=clock_timestamp()-interval '61 seconds'
        WHERE p115_count_requests.id=run_args->>'id';
    IF lotnexo_analysis.count_bridge('stage','owner',args)->>'new' <> 'true' OR
       lotnexo_analysis.count_bridge('stage','owner',args)->>'new' <> 'false' THEN
        RAISE EXCEPTION 'retry dedup failed';
    END IF;
    IF lotnexo_analysis.count_bridge('claim','owner',run_args) IS NULL OR
       lotnexo_analysis.count_bridge('claim','owner',run_args) IS NOT NULL THEN RAISE EXCEPTION 'claim replay'; END IF;
    args := run_args || jsonb_build_object('tokens',12000,'payload_sha256',repeat('b',64));
    IF lotnexo_analysis.count_bridge('finish','owner',args || '{"run":"999"}') <> 'false'::jsonb OR
       lotnexo_analysis.count_bridge('finish','owner',args || '{"payload_sha256":"wrong"}') <> 'false'::jsonb OR
       lotnexo_analysis.count_bridge('finish','owner',args) <> 'true'::jsonb OR
       lotnexo_analysis.count_bridge('finish','owner',args) <> 'false'::jsonb THEN RAISE EXCEPTION 'receipt binding failed'; END IF;
    IF lotnexo_analysis.count_bridge('read','owner',args)->>'tokens' <> '12000' THEN RAISE EXCEPTION 'receipt missing'; END IF;
    IF has_function_privilege('anon','lotnexo_analysis.count_bridge(text,text,jsonb)','EXECUTE') OR
       has_function_privilege('authenticated','lotnexo_analysis.count_bridge(text,text,jsonb)','EXECUTE') THEN
        RAISE EXCEPTION 'public access';
    END IF;
    args := jsonb_build_object('id',repeat('8',32),'case',repeat('9',32),'revision',revision,
               'receipt',jsonb_build_object('kind','EBAY_READ','payload_sha256',repeat('c',64)));
    PERFORM lotnexo_analysis.count_bridge('stage','owner',args);
    args := args || jsonb_build_object('run','456','payload_sha256',repeat('c',64),'tokens',10000,
                                     'metadata',jsonb_build_object('candidates','[]'::jsonb));
    PERFORM lotnexo_analysis.count_bridge('claim','owner',args);
    IF lotnexo_analysis.count_bridge('finish','owner',args) IS DISTINCT FROM 'false'::jsonb OR
       lotnexo_analysis.count_bridge('ebay_finish','owner',args || '{"run":"wrong"}') IS DISTINCT FROM 'false'::jsonb OR
       lotnexo_analysis.count_bridge('ebay_finish','owner',args) IS DISTINCT FROM 'true'::jsonb OR
       lotnexo_analysis.count_bridge('read','owner',args)->>'state' IS DISTINCT FROM 'EBAY_READY' THEN
        RAISE EXCEPTION 'eBay receipt scope failed';
    END IF;
END;
$$;
ROLLBACK;
