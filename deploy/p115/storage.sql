-- Replace the all-zero UUID with the isolated P115 Auth identity before running.
BEGIN;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM auth.users WHERE id='00000000-0000-0000-0000-000000000000'::uuid) THEN
        RAISE EXCEPTION 'The dedicated P115 Auth identity is required';
    END IF;
END
$$;

INSERT INTO storage.buckets(id,name,public,file_size_limit,allowed_mime_types)
VALUES ('lotnexo-p115-test','lotnexo-p115-test',false,5242880,
        ARRAY['application/octet-stream','application/json']);

CREATE POLICY "P115 private isolation" ON storage.objects AS RESTRICTIVE
FOR ALL TO public
USING (CASE WHEN bucket_id='lotnexo-p115-test'
    THEN auth.uid()='00000000-0000-0000-0000-000000000000'::uuid
    ELSE auth.uid() IS DISTINCT FROM '00000000-0000-0000-0000-000000000000'::uuid END)
WITH CHECK (CASE WHEN bucket_id='lotnexo-p115-test'
    THEN auth.uid()='00000000-0000-0000-0000-000000000000'::uuid
    ELSE auth.uid() IS DISTINCT FROM '00000000-0000-0000-0000-000000000000'::uuid END);
CREATE POLICY "P115 read" ON storage.objects FOR SELECT TO authenticated
USING (bucket_id='lotnexo-p115-test');
CREATE POLICY "P115 insert" ON storage.objects FOR INSERT TO authenticated
WITH CHECK (bucket_id='lotnexo-p115-test'
    AND name ~ '^[0-9a-f]{32}-(draft\.json|final\.json|[0-9]{2}-[0-4]\.part|selection\.json|local-validation\.json|validation\.json|commercial\.json)$');

CREATE POLICY "P115 update state only" ON storage.objects FOR UPDATE TO authenticated
USING (bucket_id='lotnexo-p115-test')
WITH CHECK (bucket_id='lotnexo-p115-test');
CREATE POLICY "P115 protect originals" ON storage.objects AS RESTRICTIVE FOR UPDATE TO public
USING (bucket_id<>'lotnexo-p115-test' OR
    name ~ '^[0-9a-f]{32}-(selection\.json|local-validation\.json|validation\.json|commercial\.json)$')
WITH CHECK (bucket_id<>'lotnexo-p115-test' OR
    name ~ '^[0-9a-f]{32}-(selection\.json|local-validation\.json|validation\.json|commercial\.json)$');

CREATE OR REPLACE FUNCTION lotnexo_analysis.unfinished_photo_upload(object_name text)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=''
AS $$
    SELECT auth.uid()='00000000-0000-0000-0000-000000000000'::uuid
        AND object_name ~ '^[0-9a-f]{32}-(draft\.json|[0-9]{2}-[0-4]\.part)$'
        AND NOT EXISTS (SELECT FROM storage.objects WHERE bucket_id='lotnexo-p115-test'
                        AND name=pg_catalog.left(object_name,32)||'-final.json')
$$;
REVOKE ALL ON FUNCTION lotnexo_analysis.unfinished_photo_upload(text) FROM public, anon;
GRANT USAGE ON SCHEMA lotnexo_analysis TO authenticated;
GRANT EXECUTE ON FUNCTION lotnexo_analysis.unfinished_photo_upload(text) TO authenticated;
CREATE POLICY "P115 protect finalized uploads" ON storage.objects AS RESTRICTIVE FOR DELETE TO public
USING (CASE WHEN bucket_id<>'lotnexo-p115-test' THEN true
            WHEN auth.uid() IS NOT NULL THEN lotnexo_analysis.unfinished_photo_upload(name)
            ELSE false END);
CREATE POLICY "P115 cancel unfinished upload" ON storage.objects FOR DELETE TO authenticated
USING (bucket_id='lotnexo-p115-test' AND lotnexo_analysis.unfinished_photo_upload(name));
COMMIT;
