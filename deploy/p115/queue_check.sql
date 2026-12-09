BEGIN;
DO $$
DECLARE
    tenant text := 'p115_check_' || replace(gen_random_uuid()::text,'-','');
    job jsonb;
    next_job jsonb;
    data jsonb;
BEGIN
    PERFORM lotnexo_analysis.queue_command('authorize',tenant,'{"lot":30000,"day":50000,"month":70000}');
    job := lotnexo_analysis.queue_command('enqueue',tenant,
        jsonb_build_object('case_id',repeat('1',32),'seal',repeat('a',64)));
    data := lotnexo_analysis.queue_command('enqueue',tenant,
        jsonb_build_object('case_id',repeat('1',32),'seal',repeat('a',64)));
    IF data->>'id' IS DISTINCT FROM job->>'id' THEN RAISE EXCEPTION 'duplicate job'; END IF;
    IF lotnexo_analysis.queue_command('claim',tenant||'_other','{}') IS NOT NULL THEN
        RAISE EXCEPTION 'tenant leakage';
    END IF;
    job := lotnexo_analysis.queue_command('claim',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,job||'{"ceiling":28000}');
    IF data IS DISTINCT FROM jsonb_build_object('reservation',job->>'id','ceiling',28000) THEN
        RAISE EXCEPTION 'first reserve denied';
    END IF;
    UPDATE lotnexo_analysis.jobs SET lease_until=now()-interval '1 second' WHERE id=(job->>'id')::uuid;
    data := lotnexo_analysis.queue_command('claim',tenant,'{}');
    IF data IS NOT NULL
        OR (SELECT status FROM lotnexo_analysis.jobs WHERE id=(job->>'id')::uuid) <> 'RECONCILE' THEN
        RAISE EXCEPTION 'charge ambiguity must never requeue';
    END IF;
    PERFORM lotnexo_analysis.queue_command('enqueue',tenant,
        jsonb_build_object('case_id',repeat('2',32),'seal',repeat('a',64)));
    next_job := lotnexo_analysis.queue_command('claim',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":28000}');
    IF data->>'blocked' IS DISTINCT FROM 'BUDGET_LIMIT' THEN RAISE EXCEPTION 'daily cap failed'; END IF;
    UPDATE lotnexo_analysis.jobs SET charged_on=(date_trunc('month',clock_timestamp() AT TIME ZONE 'UTC')::date
            + CASE WHEN extract(day FROM clock_timestamp() AT TIME ZONE 'UTC')=1 THEN 1 ELSE 0 END)
      WHERE id=(job->>'id')::uuid;
    PERFORM lotnexo_analysis.queue_command('authorize',tenant,'{"lot":30000,"day":55000,"month":55000}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":28000}');
    IF data->>'blocked' IS DISTINCT FROM 'BUDGET_LIMIT' THEN RAISE EXCEPTION 'monthly cap failed'; END IF;
    PERFORM lotnexo_analysis.queue_command('revoke',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":10000}');
    IF data->>'blocked' IS DISTINCT FROM 'NOT_AUTHORIZED' THEN RAISE EXCEPTION 'revocation failed'; END IF;
    IF lotnexo_analysis.queue_command('finish',tenant,next_job||'{"result":"{}"}') IS NOT NULL THEN
        RAISE EXCEPTION 'free finish failed';
    END IF;
    data := lotnexo_analysis.queue_command('results',tenant,next_job);
    IF jsonb_array_length(data) <> 1 THEN RAISE EXCEPTION 'result missing'; END IF;
    PERFORM lotnexo_analysis.queue_command('imported',tenant,next_job);
    IF lotnexo_analysis.queue_command('results',tenant,next_job) <> '[]' THEN
        RAISE EXCEPTION 'import acknowledgment failed';
    END IF;
    IF lotnexo_analysis.queue_command('ready_cases',tenant,'{}') <> '[]' THEN
        RAISE EXCEPTION 'already imported case still pending';
    END IF;
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":2}');
    IF data->>'status' IS DISTINCT FROM 'QUEUED' OR data->>'id' IS DISTINCT FROM next_job->>'id' THEN
        RAISE EXCEPTION 'free refresh did not reuse the existing job';
    END IF;
    PERFORM lotnexo_analysis.queue_command('authorize',tenant,'{"lot":30000,"day":55000,"month":55000}');
    next_job := lotnexo_analysis.queue_command('claim',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":10000}');
    IF data->>'blocked' IS DISTINCT FROM 'NOT_AUTHORIZED' THEN RAISE EXCEPTION 'free refresh can bill'; END IF;
    PERFORM lotnexo_analysis.queue_command('finish',tenant,next_job || jsonb_build_object('result','{"recognition_revision":2}'));
    data := lotnexo_analysis.queue_command('ready_cases',tenant,'{}');
    IF data IS DISTINCT FROM jsonb_build_array(next_job->>'case_id') THEN
        RAISE EXCEPTION 'finished refresh not visible for background import';
    END IF;
    PERFORM lotnexo_analysis.queue_command('imported',tenant,next_job);
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":2}');
    IF data->>'status' IS DISTINCT FROM 'IMPORTED' THEN RAISE EXCEPTION 'refresh repeated'; END IF;
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":3}');
    IF data->>'status' IS DISTINCT FROM 'QUEUED' OR data->>'id' IS DISTINCT FROM next_job->>'id' THEN
        RAISE EXCEPTION 'revision 3 did not preserve the old job';
    END IF;
    next_job := lotnexo_analysis.queue_command('claim',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":10000}');
    IF data->>'blocked' IS DISTINCT FROM 'NOT_AUTHORIZED' THEN RAISE EXCEPTION 'revision 3 can bill'; END IF;
    PERFORM lotnexo_analysis.queue_command('finish',tenant,next_job||jsonb_build_object('result','{"recognition_revision":3}'));
    PERFORM lotnexo_analysis.queue_command('imported',tenant,next_job);
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":3}');
    IF data->>'status' IS DISTINCT FROM 'IMPORTED' THEN RAISE EXCEPTION 'revision 3 repeated'; END IF;
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":4}');
    IF data->>'status' IS DISTINCT FROM 'QUEUED' OR data->>'id' IS DISTINCT FROM next_job->>'id' THEN
        RAISE EXCEPTION 'revision 4 did not preserve the old job';
    END IF;
    next_job := lotnexo_analysis.queue_command('claim',tenant,'{}');
    data := lotnexo_analysis.queue_command('begin_paid',tenant,next_job||'{"ceiling":10000}');
    IF data->>'blocked' IS DISTINCT FROM 'NOT_AUTHORIZED' THEN RAISE EXCEPTION 'revision 4 can bill'; END IF;
    PERFORM lotnexo_analysis.queue_command('finish',tenant,next_job||jsonb_build_object('result','{"recognition_revision":4}'));
    PERFORM lotnexo_analysis.queue_command('imported',tenant,next_job);
    data := lotnexo_analysis.queue_command('enqueue',tenant,next_job||'{"refresh_revision":4}');
    IF data->>'status' IS DISTINCT FROM 'IMPORTED' THEN RAISE EXCEPTION 'revision 4 repeated'; END IF;
END;
$$;
ROLLBACK;
