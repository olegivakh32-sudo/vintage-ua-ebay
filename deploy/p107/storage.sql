-- Apply in lotnexo-storage after the P106 private-bucket setup.
begin;

do $$
begin
  if not exists (select from storage.buckets where id = 'lotnexo-p106-test' and not public)
     or not exists (select from pg_policies where schemaname = 'storage' and tablename = 'objects'
                    and policyname = 'P106 private isolation' and permissive = 'RESTRICTIVE') then
    raise exception 'P106 private storage setup is required';
  end if;
end $$;

update storage.buckets
set allowed_mime_types = array_append(allowed_mime_types, 'application/octet-stream')
where id = 'lotnexo-p106-test'
  and not ('application/octet-stream' = any(allowed_mime_types));

create policy "P107 insert chunks and manifests" on storage.objects for insert to authenticated
with check (
  bucket_id = 'lotnexo-p106-test'
  and name ~ '^[0-9a-f]{32}-(draft\.json|final\.json|[0-9]{2}-[0-4]\.part)$'
);

alter policy "P106 prevent archive updates" on storage.objects
using (bucket_id <> 'lotnexo-p106-test' or name !~ '-(originals\.zip|draft\.json|final\.json|[0-9]{2}-[0-4]\.part)$')
with check (bucket_id <> 'lotnexo-p106-test' or name !~ '-(originals\.zip|draft\.json|final\.json|[0-9]{2}-[0-4]\.part)$');

create schema if not exists lotnexo_p107;
revoke all on schema lotnexo_p107 from public;
grant usage on schema lotnexo_p107 to authenticated;
create function lotnexo_p107.unfinished(object_name text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select object_name ~ '^[0-9a-f]{32}-(draft\.json|[0-9]{2}-[0-4]\.part)$'
     and not exists (
       select from storage.objects
       where bucket_id = 'lotnexo-p106-test'
         and name = pg_catalog.left(object_name, 32) || '-final.json'
     )
$$;
revoke all on function lotnexo_p107.unfinished(text) from public;
grant execute on function lotnexo_p107.unfinished(text) to authenticated;

-- The existing restrictive P106 owner policy still applies to all operations.
alter policy "P106 prevent deletion" on storage.objects
using (case when bucket_id <> 'lotnexo-p106-test' then true
            when auth.uid() is not null then lotnexo_p107.unfinished(name) else false end);
create policy "P107 discard unfinished upload" on storage.objects for delete to authenticated
using (bucket_id = 'lotnexo-p106-test' and lotnexo_p107.unfinished(name));

commit;
