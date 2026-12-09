-- Run only against an isolated regression database after queue.sql and sessions.sql.
begin;
do $$
declare
    test_token text := repeat('a', 64);
    test_csrf text := repeat('A', 43);
    has_access boolean;
    db_role text;
begin
    foreach db_role in array array['anon', 'authenticated', 'service_role'] loop
        select has_table_privilege(db_role, 'lotnexo_analysis.owner_sessions', 'SELECT,INSERT,UPDATE,DELETE')
            into has_access;
        if has_access then raise exception 'Unexpected table access for %', db_role; end if;
        select has_function_privilege(db_role, 'lotnexo_analysis.session_command(text,text,jsonb)', 'EXECUTE')
            into has_access;
        if has_access is distinct from (db_role = 'service_role') then
            raise exception 'Unexpected RPC privilege for %', db_role;
        end if;
    end loop;
    if not (select relrowsecurity from pg_class where oid = 'lotnexo_analysis.owner_sessions'::regclass) then
        raise exception 'Session RLS disabled';
    end if;
    set local role service_role;
    if lotnexo_analysis.session_command('ready', 'owner', '{}') is distinct from 'true'::jsonb then
        raise exception 'Session RPC unavailable';
    end if;
    perform lotnexo_analysis.session_command('create', 'owner', jsonb_build_object('token',test_token,'csrf',test_csrf));
    if lotnexo_analysis.session_command('read', 'owner', jsonb_build_object('token',test_token))
        is distinct from to_jsonb(test_csrf) then raise exception 'Session read failed'; end if;
    reset role;
    update lotnexo_analysis.owner_sessions set expires_at = clock_timestamp() where token_hash = test_token;
    set local role service_role;
    if lotnexo_analysis.session_command('read', 'owner', jsonb_build_object('token',test_token))
        is not null then raise exception 'Expired session accepted'; end if;
    perform lotnexo_analysis.session_command('revoke', 'owner', jsonb_build_object('token',test_token));
    reset role;
    if exists(select 1 from lotnexo_analysis.owner_sessions where token_hash = test_token) then
        raise exception 'Revoked session remains';
    end if;
end;
$$;
rollback;
