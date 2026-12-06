-- Read-only inspection in lotnexo-storage. No object names are returned.
begin read only;

select id, public, file_size_limit, allowed_mime_types
from storage.buckets where id = 'lotnexo-p106-test';

select relrowsecurity as rls_enabled, relforcerowsecurity as rls_forced
from pg_class where oid = 'storage.objects'::regclass;

select policyname, permissive, roles, cmd, qual, with_check
from pg_policies
where schemaname = 'storage' and tablename = 'objects'
  and (policyname like 'P106 %' or policyname like 'P107 %')
order by policyname;

select count(*) as object_count,
       coalesce(sum((metadata->>'size')::bigint)
                filter (where metadata->>'size' ~ '^[0-9]+$'), 0) as bytes
from storage.objects where bucket_id = 'lotnexo-p106-test';

rollback;
