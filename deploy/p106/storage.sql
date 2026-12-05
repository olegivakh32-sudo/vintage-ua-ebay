-- Run only in lotnexo-storage. Replace the UUID once with the dedicated
-- P106 Auth user ID. A fresh private bucket is required.
begin;

do $$
begin
  if not exists (
      select from auth.users where id = '00000000-0000-0000-0000-000000000000'::uuid
  ) then
    raise exception 'Configure the dedicated P106 Auth user UUID first';
  end if;
end $$;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('lotnexo-p106-test', 'lotnexo-p106-test', false, 25165824,
        array['application/zip', 'application/json']);

-- Apply to both anon and authenticated clients, including existing policies.
create policy "P106 private isolation" on storage.objects as restrictive
for all to public
using (
  case when bucket_id = 'lotnexo-p106-test'
       then auth.uid() = '00000000-0000-0000-0000-000000000000'::uuid
       else auth.uid() is distinct from '00000000-0000-0000-0000-000000000000'::uuid end
)
with check (
  case when bucket_id = 'lotnexo-p106-test'
       then auth.uid() = '00000000-0000-0000-0000-000000000000'::uuid
       else auth.uid() is distinct from '00000000-0000-0000-0000-000000000000'::uuid end
);

create policy "P106 read" on storage.objects for select to authenticated
using (bucket_id = 'lotnexo-p106-test');

create policy "P106 insert" on storage.objects for insert to authenticated
with check (
  bucket_id = 'lotnexo-p106-test'
  and name ~ '^[0-9a-f]{32}-(originals\.zip|selection\.json|local-validation\.json|validation\.json|commercial\.json)$'
);

create policy "P106 update state only" on storage.objects for update to authenticated
using (bucket_id = 'lotnexo-p106-test' and name !~ '-originals\.zip$')
with check (bucket_id = 'lotnexo-p106-test'
  and name ~ '^[0-9a-f]{32}-(selection\.json|local-validation\.json|validation\.json|commercial\.json)$');

-- Prevent broader existing policies from offering archive updates or deletion.
create policy "P106 prevent archive updates" on storage.objects as restrictive
for update to public
using (bucket_id <> 'lotnexo-p106-test' or name !~ '-originals\.zip$')
with check (bucket_id <> 'lotnexo-p106-test' or name !~ '-originals\.zip$');

create policy "P106 prevent deletion" on storage.objects as restrictive
for delete to public using (bucket_id <> 'lotnexo-p106-test');

commit;
