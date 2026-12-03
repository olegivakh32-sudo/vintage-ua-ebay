create schema lotnexo_transport;
revoke all on schema lotnexo_transport from public, anon, authenticated;
grant usage on schema lotnexo_transport to service_role;

alter table public.lotnexo_transport_jobs set schema lotnexo_transport;
alter function public.lotnexo_claim_transport_job(uuid, text, text)
  set schema lotnexo_transport;

revoke all on lotnexo_transport.lotnexo_transport_jobs from public, anon, authenticated;
revoke all on function lotnexo_transport.lotnexo_claim_transport_job(uuid, text, text)
  from public, anon, authenticated;
grant select, insert, update, delete on lotnexo_transport.lotnexo_transport_jobs to service_role;
grant execute on function lotnexo_transport.lotnexo_claim_transport_job(uuid, text, text)
  to service_role;

create or replace function lotnexo_transport.lotnexo_claim_transport_job(
  job uuid, commit_sha text, github_run text
) returns jsonb
language sql
security invoker
set search_path = ''
as $$
  update lotnexo_transport.lotnexo_transport_jobs
     set run_id = github_run
   where id = job and revision = commit_sha and payload is not null
     and expires_at > now() + interval '5 minutes'
     and (run_id is null or run_id = github_run)
  returning payload;
$$;

notify pgrst, 'reload schema';
