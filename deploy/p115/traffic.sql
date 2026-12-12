BEGIN;
CREATE TABLE IF NOT EXISTS lotnexo_analysis.storage_traffic (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    month date NOT NULL,
    case_id text NOT NULL CHECK (case_id ~ '^[a-f0-9]{32}$'),
    module text NOT NULL CHECK (module IN ('hold','photo_part','card_state')),
    reserved integer NOT NULL CHECK (reserved BETWEEN 1 AND 25165824),
    actual integer CHECK (actual BETWEEN 0 AND reserved)
);
CREATE INDEX IF NOT EXISTS p115_storage_traffic_month ON lotnexo_analysis.storage_traffic(month);
ALTER TABLE lotnexo_analysis.storage_traffic ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON lotnexo_analysis.storage_traffic FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION lotnexo_analysis.storage_traffic_command(operation text, tenant text, args jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, pg_temp AS $$
DECLARE
    period date := date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC')::date;
    cap bigint := (args->>'cap')::bigint;
    requested integer;
    used bigint;
    reservation uuid;
BEGIN
    IF tenant IS DISTINCT FROM 'owner' OR cap IS NULL OR cap NOT BETWEEN 1 AND 5000000000 THEN
        RAISE EXCEPTION 'INVALID_STORAGE_BUDGET';
    END IF;
    IF operation = 'reserve' THEN
        requested := (args->>'bytes')::integer;
        IF requested IS NULL OR requested NOT BETWEEN 1 AND 25165824 THEN
            RAISE EXCEPTION 'INVALID_STORAGE_READ';
        END IF;
        PERFORM pg_advisory_xact_lock(hashtextextended('lotnexo:p115:storage-egress', 0));
        SELECT coalesce(sum(coalesce(actual, reserved)), 0) INTO used
        FROM lotnexo_analysis.storage_traffic WHERE month=period;
        IF used + requested > cap THEN RETURN NULL; END IF;
        INSERT INTO lotnexo_analysis.storage_traffic(month,case_id,module,reserved)
        VALUES(period,args->>'case',args->>'module',requested) RETURNING id INTO reservation;
        RETURN to_jsonb(reservation);
    ELSIF operation = 'settle' THEN
        requested := (args->>'bytes')::integer;
        IF requested IS NULL OR requested NOT BETWEEN 0 AND 25165824 THEN
            RAISE EXCEPTION 'INVALID_STORAGE_SETTLEMENT';
        END IF;
        UPDATE lotnexo_analysis.storage_traffic SET actual=requested
        WHERE id=(args->>'id')::uuid AND actual IS NULL AND requested <= reserved;
        RETURN to_jsonb(FOUND);
    ELSIF operation = 'ready' THEN
        RETURN 'true'::jsonb;
    ELSIF operation = 'receipt' THEN
        SELECT coalesce(sum(coalesce(actual, reserved)), 0) INTO used
        FROM lotnexo_analysis.storage_traffic WHERE month=period;
        RETURN jsonb_build_object('scope','p115_storage_read_payloads_utc_month', 'month',period,
            'bytes',used,'cap',cap,'warning',used * 10 >= cap * 8,
            'records',coalesce((SELECT jsonb_agg(row_to_json(t)) FROM
                (SELECT case_id, module, sum(coalesce(actual,reserved)) AS bytes
                 FROM lotnexo_analysis.storage_traffic WHERE month=period GROUP BY case_id,module) t), '[]'::jsonb));
    END IF;
    RAISE EXCEPTION 'INVALID_OPERATION';
END;
$$;
REVOKE ALL ON FUNCTION lotnexo_analysis.storage_traffic_command(text,text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION lotnexo_analysis.storage_traffic_command(text,text,jsonb) TO service_role;
NOTIFY pgrst, 'reload schema';
COMMIT;
