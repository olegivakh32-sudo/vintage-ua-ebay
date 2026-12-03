create table public.lotnexo_transport_jobs (
  id uuid primary key,
  revision text not null check (revision ~ '^[0-9a-f]{40}$'),
  expires_at timestamptz not null,
  payload jsonb,
  run_id text check (run_id ~ '^[0-9]{1,20}$'),
  acknowledged_at timestamptz,
  check ((payload is null) = (acknowledged_at is not null))
);

alter table public.lotnexo_transport_jobs enable row level security;
revoke all on public.lotnexo_transport_jobs from public, anon, authenticated;
grant select, insert, update, delete on public.lotnexo_transport_jobs to service_role;

create function public.lotnexo_claim_transport_job(
  job uuid, commit_sha text, github_run text
) returns jsonb
language sql
set search_path = ''
as $$
  update public.lotnexo_transport_jobs
     set run_id = github_run
   where id = job and revision = commit_sha and payload is not null
     and expires_at > now() + interval '5 minutes'
     and (run_id is null or run_id = github_run)
  returning payload;
$$;

revoke all on function public.lotnexo_claim_transport_job(uuid, text, text)
  from public, anon, authenticated;
grant execute on function public.lotnexo_claim_transport_job(uuid, text, text)
  to service_role;
