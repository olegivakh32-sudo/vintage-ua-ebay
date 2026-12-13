"""P116 private backup. Run once on the protected GitHub runner."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile


SOURCE = 'aiidxnltmeovcrrkipya'
BUCKET = 'lotnexo-p115-test'
TABLES = ('jobs', 'permissions', 'owner_sessions', 'p115_count_requests', 'p115_paid_requests')
MIB = 1024 * 1024


class BackupError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def need(name):
    value = os.environ.get(name)
    if not value:
        raise BackupError(f'Missing {name}')
    return value


def command(args, *, env=None, data=None):
    result = subprocess.run(args, input=data, capture_output=True, env=env, timeout=150)
    if result.returncode:
        raise BackupError(f'Local verification failed: {Path(args[0]).name}')
    return result.stdout


class Storage:
    def __init__(self, project, bucket, token, *, api_key=None):
        self.root = f'https://{project}.supabase.co/storage/v1/'
        self.bucket = bucket
        self.headers = {'Authorization': f'Bearer {token}', 'apikey': api_key or token}
        self.opener = build_opener(NoRedirect())

    def request(self, method, path, data=None, headers=None):
        return self.opener.open(Request(self.root + path, data=data, method=method,
                                       headers=self.headers | (headers or {})), timeout=30)

    def private_bucket(self):
        with self.request('GET', f'bucket/{self.bucket}') as response:
            settings = json.load(response)
            if settings.get('public') is not False:
                raise BackupError('Backup destination must be private')
            bucket_limit = settings.get('file_size_limit')
            if bucket_limit is None:
                return 40_000_000
            if type(bucket_limit) is not int or bucket_limit <= 0:
                raise BackupError('Unsupported bucket file size limit')
            return min(40_000_000, bucket_limit)

    def inventory(self):
        entries = {}
        for offset in range(0, 1500, 250):
            query = json.dumps({'limit': 250, 'offset': offset, 'prefix': '',
                                'sortBy': {'column': 'name', 'order': 'asc'}}).encode()
            with self.request('POST', f'object/list/{self.bucket}', query,
                              {'Content-Type': 'application/json'}) as response:
                batch = json.load(response)
            for row in batch:
                name, size = row['name'], (row.get('metadata') or {}).get('size')
                if (not re.fullmatch(r'[a-f0-9]{32}-[A-Za-z0-9.-]{1,80}', name)
                        or name in entries or type(size) is not int or size <= 0):
                    raise BackupError('Unexpected source object')
                entries[name] = {'size': size, 'etag': row['metadata'].get('eTag'),
                                 'updated_at': row.get('updated_at')}
            if len(batch) < 250:
                return entries
        raise BackupError('Source object limit exceeded')

    def download(self, name, size, output=None):
        digest = sha256()
        actual = 0
        with self.request('GET', f'object/authenticated/{self.bucket}/{quote(name, safe="")}') as response:
            for block in iter(lambda: response.read(256 * 1024), b''):
                actual += len(block)
                if actual > size:
                    raise BackupError('Object size changed')
                digest.update(block)
                if output:
                    output.write(block)
        if actual != size:
            raise BackupError('Object size mismatch')
        return digest.hexdigest()

    def save(self, name, encrypted):
        with encrypted.open('rb') as data, self.request(
                'POST', f'object/{self.bucket}/{name}', data,
                {'Content-Type': 'application/octet-stream', 'Content-Length': str(encrypted.stat().st_size),
                 'x-upsert': 'false'}):
            pass


def verify_case_state(objects, case_id, photo_count, seal, default_order, default_main):
    selection_path = objects / f'{case_id}-selection.json'
    selected = json.loads(selection_path.read_bytes()) if selection_path.is_file() else {}
    order = selected.get('photo_order', default_order)
    main = selected.get('main_photo', default_main)
    if (not isinstance(order, list) or any(type(number) is not int for number in order)
            or sorted(order) != list(range(1, photo_count + 1))
            or type(main) is not int or main not in order):
        raise BackupError('Invalid restored HOLD selection')
    card = objects / f'{case_id}-commercial.json'
    if card.is_file():
        content = json.loads(card.read_bytes())
        if not isinstance(content, dict) or content.get('hold_archive_sha256', seal) != seal:
            raise BackupError('Restored commercial card belongs to another HOLD')


def verify_hold_parts(objects):
    completed = 0
    for final_path in sorted(objects.glob('*-final.json')):
        case_id = final_path.name.removesuffix('-final.json')
        final = json.loads(final_path.read_bytes())
        draft = json.loads((objects / f'{case_id}-draft.json').read_bytes())
        photos = draft['files']
        if (not isinstance(photos, list) or not 1 <= len(photos) <= 48
                or type(final['main_photo']) is not int or not 1 <= final['main_photo'] <= len(photos)
                or not re.fullmatch('[a-f0-9]{64}', final['archive_sha256'])):
            raise BackupError('Invalid finalized HOLD')
        for index, photo in enumerate(photos):
            remaining = photo['size']
            if type(remaining) is not int or not 0 < remaining <= 10 * MIB:
                raise BackupError('Invalid original size')
            digest = sha256()
            part = 0
            while remaining:
                expected = min(2 * MIB, remaining)
                with (objects / f'{case_id}-{index:02d}-{part}.part').open('rb') as stream:
                    data = stream.read(expected + 1)
                if len(data) != expected:
                    raise BackupError('Incomplete HOLD upload part')
                digest.update(data)
                remaining -= expected
                part += 1
            if digest.hexdigest() != photo['sha256']:
                raise BackupError('Reassembled photo digest mismatch')
        verify_case_state(objects, case_id, len(photos), final['archive_sha256'],
                          list(range(1, len(photos) + 1)), final['main_photo'])
        completed += 1
    for original in sorted(objects.glob('*-originals.zip')):
        case_id = original.name.removesuffix('-originals.zip')
        case = json.loads((objects / f'{case_id}-case.json').read_bytes())
        with original.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != case['archive_sha256']:
                raise BackupError('Legacy HOLD digest mismatch')
        expected = case['photo_sha256']
        if not isinstance(expected, list) or not 1 <= len(expected) <= 48:
            raise BackupError('Invalid legacy HOLD photo count')
        with ZipFile(original) as package:
            content = package.infolist()
            if len(content) != len(expected) + 1 or len({row.filename for row in content}) != len(content):
                raise BackupError('Unexpected legacy ZIP members')
            if package.getinfo('lot.json').file_size > 65536:
                raise BackupError('Oversized legacy HOLD manifest')
            sealed = json.loads(package.read('lot.json'))
            names = sealed['photos']
            if (sealed['lot'] != case['lot'] or not isinstance(names, list)
                    or len(names) != len(expected) or len(set(names)) != len(names)):
                raise BackupError('Invalid legacy HOLD manifest')
            if [row['sha256'] for row in sealed['originals']] != expected:
                raise BackupError('Legacy manifest disagrees with case')
            for name, checksum in zip(names, expected):
                if not re.fullmatch(r'photos/[0-9]{2}\.(?:jpg|jpeg|png|webp)', name):
                    raise BackupError('Invalid legacy ZIP photo path')
                if not 0 < package.getinfo(name).file_size <= 10 * MIB:
                    raise BackupError('Invalid legacy ZIP photo size')
                with package.open(name) as stream:
                    if file_digest(stream, 'sha256').hexdigest() != checksum:
                        raise BackupError('Legacy photo digest mismatch')
        count = len(expected)
        verify_case_state(objects, case_id, count, case['archive_sha256'],
                          case['photo_order'], case['main_photo'])
        completed += 1
    if not completed:
        raise BackupError('No completed HOLD found in restored storage')
    return completed


def source_environment():
    uri = urlsplit(need('P116_SOURCE_DATABASE_URL'))
    host = uri.hostname or ''
    target = host == f'db.{SOURCE}.supabase.co' or (
        host.endswith('.pooler.supabase.com') and (uri.username or '').endswith('.' + SOURCE))
    if (uri.scheme not in {'postgres', 'postgresql'} or not target or uri.port not in (None, 5432)
            or uri.path != '/postgres' or parse_qs(uri.query).get('sslmode') != ['verify-full']):
        raise BackupError('P116_SOURCE_DATABASE_URL must target the P115 database with verified TLS')
    login = 'p116_backup_reader' if host == f'db.{SOURCE}.supabase.co' else f'p116_backup_reader.{SOURCE}'
    if unquote(uri.username or '') != login or not uri.password:
        raise BackupError('P116_SOURCE_DATABASE_URL requires the p116_backup_reader account')
    env = {key: value for key, value in os.environ.items() if not key.startswith('PG')}
    return env | {'PGDATABASE': 'postgres', 'PGHOST': host, 'PGPORT': str(uri.port or 5432),
                  'PGUSER': unquote(uri.username), 'PGPASSWORD': unquote(uri.password),
                  'PGSSLMODE': 'verify-full', 'PGSSLROOTCERT': need('P116_SOURCE_CA'),
                  'PGCONNECT_TIMEOUT': '10', 'PGOPTIONS': '-c default_transaction_read_only=on'}


def row_receipt(psql, env):
    include_traffic = command([psql, '-XAtq', '-v', 'ON_ERROR_STOP=1'], env=env,
                              data=b"SELECT to_regclass('lotnexo_analysis.storage_traffic') IS NOT NULL;") == b't\n'
    queries = []
    for table in TABLES + (('storage_traffic',) if include_traffic else ()):
        queries.append(f"""SELECT '{table}', count(*), encode(sha256(convert_to(
            coalesce(string_agg(encode(sha256(convert_to(to_jsonb(t)::text, 'UTF8')), 'hex'), ''
            ORDER BY to_jsonb(t)::text COLLATE "C"), ''), 'UTF8')), 'hex')
            FROM lotnexo_analysis.{table} t;""")
    queries.append("""SELECT 'rls_policies', count(*), encode(sha256(convert_to(coalesce(
        string_agg(to_jsonb(p)::text, '' ORDER BY tablename COLLATE "C", policyname COLLATE "C"), ''),
        'UTF8')), 'hex') FROM pg_policies p WHERE schemaname='lotnexo_analysis';""")
    sql = 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL TIME ZONE \'UTC\';' + ''.join(queries) + 'COMMIT;'
    return command([psql, '-XAtq', '-v', 'ON_ERROR_STOP=1'], env=env, data=sql.encode())


@contextmanager
def local_database(bin_dir, work):
    cluster, sockets = work / 'pg', work / 'socket'
    sockets.mkdir(mode=0o700)
    env = {key: value for key, value in os.environ.items() if not key.startswith('PG')}
    env |= {'PGHOST': str(sockets), 'PGPORT': '5432', 'PGDATABASE': 'postgres', 'PGUSER': 'postgres'}
    command([bin_dir / 'initdb', '-D', cluster, '-A', 'trust', '--no-locale', '-E', 'UTF8', '-U', 'postgres'], env=env)
    command([bin_dir / 'pg_ctl', '-D', cluster, '-l', work / 'pg.log', '-w',
             '-o', f"-c listen_addresses='' -k {sockets}", 'start'], env=env)
    try:
        yield env
    finally:
        command([bin_dir / 'pg_ctl', '-D', cluster, '-w', '-m', 'immediate', 'stop'], env=env)


def split_archive(archive, directory, run, part_size):
    if not re.fullmatch('[0-9]{1,24}', run):
        raise BackupError('Invalid GitHub run identifier')
    if not 1 <= part_size <= 40_000_000:
        raise BackupError('Invalid part size')
    digest = sha256()
    parts = []
    total = 0
    with archive.open('rb') as source:
        while data := source.read(part_size):
            if len(parts) == 9999:
                raise BackupError('Backup part count exceeded')
            index = len(parts) + 1
            name = f'p116-{run}.part{index:04d}'
            with (directory / name).open('xb') as output:
                output.write(data)
            parts.append({'index': index, 'name': name, 'bytes': len(data),
                          'sha256': sha256(data).hexdigest()})
            digest.update(data)
            total += len(data)
    if not parts:
        raise BackupError('Empty encrypted archive')
    return {'version': 1, 'run': run, 'parts': parts, 'archive_bytes': total,
            'archive_sha256': digest.hexdigest()}


def assemble_parts(manifest, output, read_part):
    run, parts = manifest['run'], manifest['parts']
    if (manifest['version'] != 1 or not re.fullmatch('[0-9]{1,24}', run)
            or not isinstance(parts, list) or not 1 <= len(parts) <= 9999
            or type(manifest['archive_bytes']) is not int or not 0 < manifest['archive_bytes'] <= 256 * MIB):
        raise BackupError('Invalid backup manifest')
    for index, row in enumerate(parts, 1):
        if (row['index'] != index or row['name'] != f'p116-{run}.part{index:04d}'
                or type(row['bytes']) is not int or not 1 <= row['bytes'] <= 40_000_000
                or not re.fullmatch('[a-f0-9]{64}', row['sha256'])):
            raise BackupError('Invalid backup part entry')
    if sum(row['bytes'] for row in parts) != manifest['archive_bytes']:
        raise BackupError('Archive size in manifest does not match parts')

    try:
        with output.open('xb') as stream:
            for row in parts:
                if read_part(row, stream) != row['sha256']:
                    raise BackupError('Backup part digest mismatch')
        with output.open('rb') as stream:
            if (output.stat().st_size != manifest['archive_bytes']
                    or file_digest(stream, 'sha256').hexdigest() != manifest['archive_sha256']):
                raise BackupError('Backup archive digest mismatch')
    except FileExistsError:
        raise
    except Exception:
        output.unlink(missing_ok=True)
        raise


def private_key():
    key = need('P116_BACKUP_PASSPHRASE')
    if len(key) < 24 or '\n' in key or '\r' in key:
        raise BackupError('Invalid backup passphrase')
    return key.encode()


def gpg_command(work):
    return ['gpg', '--no-options', '--homedir', str(work), '--batch', '--pinentry-mode',
            'loopback', '--passphrase-fd', '0']


def inventory_fingerprint(entries):
    if not entries or any(not row.get('etag') or not row.get('updated_at') for row in entries.values()):
        return None
    return sha256(json.dumps(entries, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def photo_base_index(target, run, digest, fingerprint, incremental):
    if not re.fullmatch('[0-9]{1,24}', run) or not re.fullmatch('[a-f0-9]{64}', digest) or not fingerprint:
        raise BackupError('Backup requires a trusted photo base and versioned inventory')
    name = f'p116-{run}.manifest.json'
    with target.request('GET', f'object/authenticated/{target.bucket}/{name}') as response:
        raw = response.read(MIB + 1)
    if len(raw) > MIB or sha256(raw).hexdigest() != digest:
        raise BackupError('Photo base manifest digest mismatch')
    base = json.loads(raw)
    if base.get('version') != 1 or base.get('run') != run:
        raise BackupError('Invalid photo base')
    if incremental:
        if (base.get('mode') not in ('full', 'incremental') or not isinstance(base.get('source_versions'), dict)
                or type(base.get('depth', 0)) is not int or not 0 <= base.get('depth', 0) < 7):
            raise BackupError('Incremental mode requires a versioned Storage base')
    elif base.get('mode') != 'full' or base.get('source_inventory_sha256') != fingerprint:
        raise BackupError('Photo base does not match current versioned Storage')
    return {'manifest': name, 'sha256': digest, 'source_inventory_sha256': fingerprint}, base


def checked_photo_base(target, run, digest, fingerprint):
    return photo_base_index(target, run, digest, fingerprint, False)[0]


def changed_objects(current, previous):
    return {name: row for name, row in current.items()
            if not row.get('etag') or not row.get('updated_at') or previous.get(name) != row}


def verify_storage_payload(objects, manifest):
    if set(manifest) != {path.name for path in objects.iterdir()}:
        raise BackupError('Restored object inventory mismatch')
    for name, row in manifest.items():
        if not re.fullmatch(r'[a-f0-9]{32}-[A-Za-z0-9.-]{1,80}', name):
            raise BackupError('Invalid restored object name')
        with (objects / name).open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != row['sha256']:
                raise BackupError('Restored object digest mismatch')


def unpack_ciphertext(ciphertext, work, key):
    decoded = work / 'decoded.tar'
    command([*gpg_command(work), '--decrypt', '-o', decoded, ciphertext], data=key)
    restored = work / 'restored'
    restored.mkdir()
    with tarfile.open(decoded) as archive:
        if any(not (entry.isfile() or entry.isdir()) for entry in archive.getmembers()):
            raise BackupError('Unexpected link or special file in backup')
        archive.extractall(restored, filter='data')
    return restored


def restore_database(bin_dir, env, dump, receipt):
    psql = [bin_dir / 'psql', '-XAtq', '-v', 'ON_ERROR_STOP=1']
    roles = b"""CREATE ROLE anon NOLOGIN;
CREATE ROLE authenticated NOLOGIN;
CREATE ROLE service_role NOLOGIN;
CREATE ROLE p116_backup_reader NOLOGIN NOINHERIT NOBYPASSRLS;
"""
    command(psql, env=env, data=roles)
    command([bin_dir / 'pg_restore', '--exit-on-error', '--no-owner',
             '-d', 'postgres', dump], env=env)
    if row_receipt(bin_dir / 'psql', env) != receipt:
        raise BackupError('Restored schema receipt mismatch')
    checked = command(psql, env=env, data=b"""
SELECT coalesce(bool_and(c.relrowsecurity
    AND has_table_privilege('p116_backup_reader',c.oid,'SELECT')
    AND NOT has_table_privilege('p116_backup_reader',c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
    AND NOT has_any_column_privilege('p116_backup_reader',c.oid,'INSERT,UPDATE,REFERENCES')),false)
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='lotnexo_analysis' AND c.relkind='r';
""")
    if checked != b't\n':
        raise BackupError('Restored reader privileges or RLS do not match policy')
    if row_receipt(bin_dir / 'psql', env | {'PGOPTIONS': '-c role=p116_backup_reader'}) != receipt:
        raise BackupError('Restored reader cannot see the complete snapshot')


def verify_restore(ciphertext, work, key, bin_dir, *, local_index=None, chain_dir=None):
    restored = unpack_ciphertext(ciphertext, work, key)
    objects = restored / 'objects'
    manifest = json.loads((restored / 'storage.json').read_bytes())
    objects = restored / 'objects'
    verify_storage_payload(objects, manifest)
    base_file = restored / 'photo-base.json'
    if base_file.is_file():
        base = json.loads(base_file.read_bytes())
        if not re.fullmatch(r'p116-[0-9]{1,24}\.manifest\.json', base['manifest']) or not re.fullmatch(
                '[a-f0-9]{64}', base['sha256']):
            raise BackupError('Invalid photo base reference')
        holds = 0
        if local_index is not None and chain_dir is not None:
            effective = restore_chain(local_index, restored, work, key, chain_dir)
            merged = work / 'merged-objects'
            merged.mkdir()
            for name, path in effective.items():
                os.link(path, merged / name)
            holds = verify_hold_parts(merged)
    else:
        holds = verify_hold_parts(objects)
    with local_database(bin_dir, work) as restore_env:
        restore_database(bin_dir, restore_env, restored / 'schema.dump',
                         (restored / 'schema-receipt.txt').read_bytes())
    return len(manifest), holds


def read_local_manifest(path, expected):
    if path.stat().st_size > MIB or not re.fullmatch('[a-f0-9]{64}', expected):
        raise BackupError('Invalid manifest size or SHA-256')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise BackupError('Manifest SHA-256 mismatch')
    return json.loads(raw)


def assemble_local(index, directory, encrypted):
    def read_part(row, destination):
        digest = sha256()
        actual = 0
        with (directory / row['name']).open('rb') as source:
            for block in iter(lambda: source.read(MIB), b''):
                actual += len(block)
                if actual > row['bytes']:
                    raise BackupError('Backup part too large')
                digest.update(block)
                destination.write(block)
        if actual != row['bytes']:
            raise BackupError('Backup part incomplete')
        return digest.hexdigest()

    assemble_parts(index, encrypted, read_part)


def restore_chain(index, content, work, key, chain_dir, level=0):
    if level >= 8:
        raise BackupError('Photo base chain is too long')
    mode = index.get('mode')
    manifest = json.loads((content / 'storage.json').read_bytes())
    objects = content / 'objects'
    verify_storage_payload(objects, manifest)
    if mode == 'full':
        return {name: objects / name for name in manifest}
    if mode not in ('incremental', 'database-only'):
        raise BackupError('Invalid chained backup mode')
    link = index['base']
    if (not re.fullmatch(r'p116-[0-9]{1,24}\.manifest\.json', link['manifest'])
            or link['manifest'] == f"p116-{index['run']}.manifest.json"):
        raise BackupError('Invalid base manifest link')
    embedded = json.loads((content / 'photo-base.json').read_bytes())
    if any(embedded.get(key) != value for key, value in link.items()):
        raise BackupError('Encrypted base link does not match manifest')
    base = read_local_manifest(chain_dir / link['manifest'], link['sha256'])
    parent_dir = work / f'ancestor-{level}'
    parent_dir.mkdir()
    encrypted = parent_dir / 'ciphertext.gpg'
    assemble_local(base, chain_dir, encrypted)
    parent = unpack_ciphertext(encrypted, parent_dir, key)
    result = restore_chain(base, parent, work, key, chain_dir, level + 1)
    if mode == 'database-only':
        if manifest or base.get('source_inventory_sha256') != index.get('source_inventory_sha256'):
            raise BackupError('Database-only backup photo set changed')
        return result
    versions = index['source_versions']
    if inventory_fingerprint(versions) != index.get('source_inventory_sha256'):
        raise BackupError('Invalid versioned object inventory')
    expected_changes = changed_objects(versions, base['source_versions'])
    if set(expected_changes) != set(manifest):
        raise BackupError('Incremental backup does not cover changed objects')
    return {name: objects / name if name in manifest else result[name] for name in versions}


def verify_downloaded(path, manifest_sha256):
    index = read_local_manifest(path, manifest_sha256)
    with TemporaryDirectory(prefix='p116-restore-') as tmp:
        work = Path(tmp)
        encrypted = work / 'restored.gpg'
        assemble_local(index, path.parent, encrypted)
        objects, holds = verify_restore(encrypted, work, private_key(), Path(need('P116_PG_BIN')),
                                       local_index=index, chain_dir=path.parent)
        print(f'PASS isolated restore objects={objects} holds={holds}')


def scheduled_quota_allowance(source, destination, now):
    """Load a current, scope-bound decision from an authorized quota monitor."""
    try:
        allowance = json.loads(need('P117_QUOTA_ALLOWANCE'))
        checked = datetime.fromisoformat(allowance['checked_at'])
        expiry = datetime.fromisoformat(allowance['expires_at'])
        if (checked.tzinfo is None or expiry.tzinfo is None
                or not checked <= now <= expiry - timedelta(minutes=15)
                or expiry - checked > timedelta(hours=2)
                or allowance['source_project'] != source or allowance['destination_project'] != destination
                or allowance['both_free'] is not True or allowance['runner_free'] is not True):
            raise ValueError
        keys = ('source_egress', 'source_cached_egress', 'destination_egress',
                'destination_cached_egress', 'destination_storage')
        if any(type(allowance[key]) is not int or allowance[key] <= 0 for key in keys):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise BackupError('Missing, expired or invalid scheduled free quota allowance') from error
    return allowance


def require_scheduled_capacity(allowance, source_bytes, snapshot_limit, *, ancestor_bytes=0):
    source_read = 2 * source_bytes + 8 * MIB
    dest_read = snapshot_limit + ancestor_bytes + 8 * MIB
    dest_write = snapshot_limit + 2 * MIB
    if (min(allowance['source_egress'], allowance['source_cached_egress']) < source_read
            or min(allowance['destination_egress'], allowance['destination_cached_egress']) < dest_read
            or allowance['destination_storage'] < dest_write):
        raise BackupError('Scheduled backup exceeds verified free allowances')



def stage_restore_chain(target, link, directory, allowance, selected_bytes, limit):
    """Stage only a pinned ancestor chain with enough verified destination egress."""
    directory.mkdir()
    manifests = []
    seen = set()
    while link:
        name, checksum = link['manifest'], link['sha256']
        if (len(manifests) >= 7 or name in seen
                or not re.fullmatch(r'p116-[0-9]{1,24}\.manifest\.json', name)
                or not re.fullmatch(r'[a-f0-9]{64}', checksum)):
            raise BackupError('Invalid or cyclic restore chain')
        seen.add(name)
        with target.request('GET', f'object/authenticated/{target.bucket}/{name}') as reply:
            raw = reply.read(MIB + 1)
        if len(raw) > MIB or sha256(raw).hexdigest() != checksum:
            raise BackupError('Ancestor manifest SHA-256 mismatch')
        index = json.loads(raw)
        if index.get('version') != 1 or name != f"p116-{index.get('run')}.manifest.json":
            raise BackupError('Invalid restore-chain manifest')
        mode = index.get('mode')
        if mode not in ('full', 'incremental', 'database-only'):
            raise BackupError('Invalid restore-chain mode')
        if (type(index.get('archive_bytes')) is not int or not 0 < index['archive_bytes'] <= 256 * MIB
                or not isinstance(index.get('parts'), list)
                or not 1 <= len(index['parts']) <= 1024):
            raise BackupError('Ancestor archive limit exceeded')
        (directory / name).write_bytes(raw)
        manifests.append(index)
        link = None if mode == 'full' else index['base']

    require_scheduled_capacity(allowance, selected_bytes, limit,
                               ancestor_bytes=sum(index['archive_bytes'] for index in manifests))
    for index in manifests:
        parts = index['parts']
        run = index['run']
        if (any(type(row.get('bytes')) is not int or not 0 < row['bytes'] <= 40_000_000
                or row.get('name') != f'p116-{run}.part{number:04d}'
                or not re.fullmatch(r'[a-f0-9]{64}', row.get('sha256') or '')
                for number, row in enumerate(parts, 1))
                or sum(row['bytes'] for row in parts) != index['archive_bytes']):
            raise BackupError('Ancestor part bounds are invalid')
        for row in parts:
            if datetime.now(timezone.utc) >= datetime.fromisoformat(allowance['expires_at']):
                raise BackupError('Quota allowance expired during restore staging')
            with (directory / row['name']).open('xb') as output:
                if target.download(row['name'], row['bytes'], output) != row['sha256']:
                    raise BackupError('Ancestor part SHA-256 mismatch')


def main():
    now = datetime.now(timezone.utc)
    if need('P116_FREE_QUOTA_CHECKED_ON') != now.date().isoformat():
        raise BackupError('Current free quota confirmation missing')
    limit = int(need('P116_MAX_BACKUP_MIB'))
    if not 1 <= limit <= 256:
        raise BackupError('Invalid backup size ceiling')
    limit *= MIB
    destination = need('P116_BACKUP_PROJECT')
    bucket = need('P116_BACKUP_BUCKET')
    if not re.fullmatch('[a-z0-9]{20}', destination) or destination == SOURCE or not re.fullmatch('[a-z0-9-]{3,63}', bucket):
        raise BackupError('Separate private backup project and bucket required')
    allowance = scheduled_quota_allowance(SOURCE, destination, now)
    require_scheduled_capacity(allowance, 0, limit)
    source = Storage(SOURCE, BUCKET, need('P116_SOURCE_STORAGE_KEY'),
                     api_key=os.environ.get('P116_SOURCE_STORAGE_API_KEY'))
    target = Storage(destination, bucket, need('P116_BACKUP_STORAGE_KEY'),
                     api_key=os.environ.get('P116_BACKUP_STORAGE_API_KEY'))
    key = private_key()
    source_env = source_environment()
    bin_dir = Path(need('P116_PG_BIN'))
    part_limit = target.private_bucket()
    before = source.inventory()
    fingerprint = inventory_fingerprint(before)
    base_run = os.environ.get('P116_PHOTO_BASE_RUN')
    base_hash = os.environ.get('P116_PHOTO_BASE_SHA256')
    if bool(base_run) != bool(base_hash):
        raise BackupError('Supply both photo base run and manifest SHA-256')
    incremental = os.environ.get('P116_INCREMENTAL') == 'yes'
    if incremental and not base_run:
        raise BackupError('Incremental mode requires a prior manifest')
    base, base_index = photo_base_index(target, base_run, base_hash, fingerprint, incremental) if base_run else (None, {})
    selected = changed_objects(before, base_index['source_versions']) if incremental else {} if base else before
    selected_bytes = sum(row['size'] for row in selected.values())
    if allowance:
        require_scheduled_capacity(allowance, selected_bytes, limit)
    if not before or selected_bytes >= limit:
        raise BackupError('Source storage exceeds approved size or is empty')
    with TemporaryDirectory(prefix='p116-', dir=need('RUNNER_TEMP')) as tmp:
        work = Path(tmp)
        payload = work / 'payload'
        payload.mkdir()
        objects = payload / 'objects'
        objects.mkdir()
        manifest = {}
        if base:
            (payload / 'photo-base.json').write_text(json.dumps(base, sort_keys=True))
        for name, entry in selected.items():
            with (objects / name).open('xb') as output:
                manifest[name] = entry | {'sha256': source.download(name, entry['size'], output)}
        for name, row in manifest.items():
            if (not row.get('etag') or not row.get('updated_at')) and source.download(name, row['size']) != row['sha256']:
                raise BackupError('Unversioned source object changed')
        if before != source.inventory():
            raise BackupError('Source inventory changed')
        (payload / 'storage.json').write_text(json.dumps(manifest, sort_keys=True))
        dump = payload / 'schema.dump'
        receipt = row_receipt(bin_dir / 'psql', source_env)
        command([bin_dir / 'pg_dump', '--schema=lotnexo_analysis', '--format=custom', '--enable-row-security', '--inserts', '--file', dump], env=source_env)
        if receipt != row_receipt(bin_dir / 'psql', source_env) or before != source.inventory():
            raise BackupError('Source schema data changed')
        (payload / 'schema-receipt.txt').write_bytes(receipt)
        archive, encrypted = work / 'snapshot.tar', work / 'snapshot.gpg'
        command(['tar', '-cf', archive, '-C', payload, '.'])
        command([*gpg_command(work), '--symmetric', '--cipher-algo', 'AES256', '-o', encrypted, archive], data=key)
        if encrypted.stat().st_size > limit:
            raise BackupError('Encrypted backup exceeds approved size')
        split_dir = work / 'parts'
        split_dir.mkdir()
        run = need('GITHUB_RUN_ID')
        index = split_archive(encrypted, split_dir, run, part_limit)
        index.update(mode='incremental' if incremental else 'database-only' if base else 'full',
                     source_inventory_sha256=fingerprint)
        if not base or incremental:
            index['source_versions'] = before
        index['depth'] = base_index.get('depth', 0) + 1 if base else 0
        if base:
            index['base'] = {key: base[key] for key in ('manifest', 'sha256')}
        index_file = work / f'p116-{run}.manifest.json'
        index_file.write_text(json.dumps(index, sort_keys=True, separators=(',', ':')))
        if index_file.stat().st_size > min(part_limit, MIB):
            raise BackupError('Manifest exceeds bucket limit')
        if allowance and datetime.now(timezone.utc) >= datetime.fromisoformat(allowance['expires_at']):
            raise BackupError('Scheduled quota allowance expired before upload')
        chain_dir = work / 'restore-chain'
        if base:
            stage_restore_chain(target, index['base'], chain_dir, allowance, selected_bytes, limit)
        objects_count, holds = verify_restore(encrypted, work, key, bin_dir,
                                              local_index=index, chain_dir=chain_dir)
        if not holds:
            raise BackupError('Complete isolated HOLD restoration was not verified')
        if datetime.now(timezone.utc) >= datetime.fromisoformat(allowance['expires_at']):
            raise BackupError('Quota allowance expired before upload')
        for row in index['parts']:
            target.save(row['name'], split_dir / row['name'])
        downloaded = work / 'downloaded.gpg'
        # The downloaded bytes must match the already restored ciphertext exactly.
        assemble_parts(index, downloaded, lambda row, out: target.download(row['name'], row['bytes'], out))

        # Commit only after the private copy has passed the complete restore.
        manifest_hash = sha256(index_file.read_bytes()).hexdigest()
        target.save(index_file.name, index_file)
        if target.download(index_file.name, index_file.stat().st_size) != manifest_hash:
            raise BackupError('Stored manifest digest mismatch')
        verification = 'PASS backup'
        print(f"{verification} {index_file.name} mode={index['mode']} objects={objects_count} holds={holds} parts={len(index['parts'])} "
              f"bytes={index['archive_bytes']} sha256={index['archive_sha256']} manifest_sha256={manifest_hash}")


if __name__ == '__main__':
    os.umask(0o077)
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('--verify-manifest', type=Path)
        parser.add_argument('--manifest-sha256')
        args = parser.parse_args()
        if bool(args.verify_manifest) != bool(args.manifest_sha256):
            parser.error('Supply both manifest path and expected SHA-256')
        if args.verify_manifest:
            verify_downloaded(args.verify_manifest, args.manifest_sha256)
        else:
            main()
    except HTTPError as error:
        raise SystemExit(f'P116 backup refused: HTTP {error.code}') from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, BackupError) else type(error).__name__
        raise SystemExit(f'P116 backup stopped: {message}') from None
