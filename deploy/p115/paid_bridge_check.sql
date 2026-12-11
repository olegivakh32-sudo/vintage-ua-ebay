BEGIN;
DO $$
DECLARE
 q text := repeat('1',32);
 p text := repeat('2',32);
 c text := repeat('3',32);
 r text := repeat('a',40);
 h text := repeat('b',64);
 d text := repeat('c',64);
 a text := repeat('d',64);
 spec jsonb;
 claim jsonb;
BEGIN
 IF lotnexo_analysis.paid_bridge('read','owner',jsonb_build_object('id',repeat('9',32))) IS NOT NULL THEN
    RAISE EXCEPTION 'missing paid request must be NULL';
 END IF;
 INSERT INTO lotnexo_analysis.p115_count_requests(id,case_id,revision,receipt,state,run,tokens)
 VALUES(q,c,r,jsonb_build_object('hold_sha256',h,'payload_sha256',d,'candidate_sha256',a),'COUNTED','48552940373',15485);
 IF lotnexo_analysis.count_bridge('latest','owner',jsonb_build_object('case',c,'hold',h))
        IS DISTINCT FROM to_jsonb(q) THEN RAISE EXCEPTION 'missing counted quote'; END IF;
 IF lotnexo_analysis.count_bridge('stage','owner',jsonb_build_object(
        'id',repeat('4',32),'case',c,'revision',repeat('e',40),
        'receipt',jsonb_build_object('hold_sha256',h,'payload_sha256',d,'candidate_sha256',a)))
        IS DISTINCT FROM jsonb_build_object('id',q,'new',false) THEN
    RAISE EXCEPTION 'identical request would be recounted';
 END IF;
 spec := jsonb_build_object('id',p,'case',c,'hold',h,'count_id',q,'count_run','48552940373',
           'revision',r,'ceiling',27485,'digest',d,
           'lineage',jsonb_build_object('candidate',jsonb_build_object('archive_sha256',a)));
 IF lotnexo_analysis.paid_bridge('stage','owner',spec || '{"ceiling":27484}') IS NOT NULL THEN
    RAISE EXCEPTION 'Wrong budget passed';
 END IF;
 IF lotnexo_analysis.paid_bridge('stage','owner',spec) IS DISTINCT FROM to_jsonb(p) OR
    lotnexo_analysis.paid_bridge('stage','owner',spec) IS NOT NULL THEN RAISE EXCEPTION 'duplicate hold'; END IF;
 claim := jsonb_build_object('id',p,'run','123','revision',r,'day_cap',27485,'month_cap',27485);
 IF lotnexo_analysis.paid_bridge('claim','owner',claim || '{"day_cap":27484}') IS NOT NULL OR
    lotnexo_analysis.paid_bridge('claim','owner',claim)->>'tokens' IS DISTINCT FROM '15485' OR
    lotnexo_analysis.paid_bridge('claim','owner',claim) IS NOT NULL THEN RAISE EXCEPTION 'bad reservation'; END IF;
 IF lotnexo_analysis.paid_bridge('checkpoint','owner',claim || '{"request_id":"req_fixture"}') IS DISTINCT FROM 'true'::jsonb THEN
    RAISE EXCEPTION 'checkpoint failed';
 END IF;
 IF lotnexo_analysis.paid_bridge('receive','owner',claim || '{"response":{"id":"resp_example"} }') IS DISTINCT FROM 'true'::jsonb OR
    lotnexo_analysis.paid_bridge('receive','owner',claim || '{"response":{"id":"resp_example"} }') IS DISTINCT FROM 'true'::jsonb OR
    lotnexo_analysis.paid_bridge('receive','owner',claim || '{"response":{"id":"resp_other"} }') IS DISTINCT FROM 'false'::jsonb THEN
    RAISE EXCEPTION 'response acknowledgment is not idempotent';
 END IF;
 IF lotnexo_analysis.paid_bridge('finish','owner',claim || '{"run":"999","spent":23000,"result":{"card":{}}}') IS DISTINCT FROM 'false'::jsonb OR
    lotnexo_analysis.paid_bridge('finish','owner',claim || '{"spent":23000,"result":{"card":{}}}') IS DISTINCT FROM 'true'::jsonb THEN
    RAISE EXCEPTION 'bad completion';
 END IF;
 PERFORM lotnexo_analysis.paid_bridge('imported','owner',claim);
 IF lotnexo_analysis.paid_bridge('read','owner',claim)->>'state' IS DISTINCT FROM 'IMPORTED' THEN
    RAISE EXCEPTION 'missing import';
 END IF;
END;
$$;
ROLLBACK;
