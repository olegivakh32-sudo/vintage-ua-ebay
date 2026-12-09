-- Apply to the existing isolated P115 database before deploying the session-enabled app.
begin;

create table if not exists lotnexo_analysis.owner_sessions (
    token_hash text primary key check (token_hash ~ '^[a-f0-9]{64}$'),
    csrf text not null check (csrf ~ '^[A-Za-z0-9_-]{43}$'),
    expires_at timestamptz not null
);
alter table lotnexo_analysis.owner_sessions enable row level security;
revoke all on lotnexo_analysis.owner_sessions from public, anon, authenticated, service_role;

create or replace function lotnexo_analysis.session_command(operation text, tenant text, args jsonb)
returns jsonb
language plpgsql security definer
set search_path = pg_catalog, lotnexo_analysis
as $$
declare
    target text := args->>'token';
begin
    if tenant is distinct from 'owner' then
        raise exception 'Invalid session scope';
    end if;
    if operation = 'ready' then
        return 'true'::jsonb;
    end if;
    if target is null or target !~ '^[a-f0-9]{64}$' then
        raise exception 'Invalid session token';
    end if;
    case operation
        when 'create' then
            delete from owner_sessions where expires_at <= clock_timestamp();
            insert into owner_sessions (token_hash, csrf, expires_at)
            values (target, args->>'csrf', clock_timestamp() + interval '24 hours');
            return 'true'::jsonb;
        when 'read' then
            return (select to_jsonb(csrf) from owner_sessions
                    where token_hash = target and expires_at > clock_timestamp());
        when 'revoke' then
            delete from owner_sessions where token_hash = target;
            return 'true'::jsonb;
        else
            raise exception 'Invalid session operation';
    end case;
end;
$$;
revoke all on function lotnexo_analysis.session_command(text, text, jsonb) from public, anon, authenticated;
grant execute on function lotnexo_analysis.session_command(text, text, jsonb) to service_role;
notify pgrst, 'reload schema';
commit;
