"""P116 private backup. Run once on the protected GitHub runner."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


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
    def __init__(self, project, bucket, token):
        self.root = f'https://{project}.supabase.co/storage/v1/'
        self.bucket = bucket
        self.headers = {'Authorization': f'Bearer {token}', 'apikey': token}
        self.opener = build_opener(NoRedirect())

    def request(self, method, path, data=None, headers=None):
        return self.opener.open(Request(self.root + path, data=data, method=method,
                                       headers=self.headers | (headers or {})), timeout=30)

    def private_bucket(self):
        with self.request('GET', f'bucket/{self.bucket}') as response:
            if json.load(response).get('public') is not False:
                raise BackupError('Backup destination must be private')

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
        completed += 1
    for original in sorted(objects.glob('*-originals.zip')):
        case_id = original.name.removesuffix('-originals.zip')
        case = json.loads((objects / f'{case_id}-case.json').read_bytes())
        with original.open('rb') as stream:
            if file_digest(stream, 'sha256').hexdigest() != case['archive_sha256']:
                raise BackupError('Legacy HOLD digest mismatch')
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
    if not uri.username or not uri.password:
        raise BackupError('P116_SOURCE_DATABASE_URL requires a scoped database account')
    env = {key: value for key, value in os.environ.items() if not key.startswith('PG')}
    return env | {'PGDATABASE': 'postgres', 'PGHOST': host, 'PGPORT': str(uri.port or 5432),
                  'PGUSER': unquote(uri.username), 'PGPASSWORD': unquote(uri.password),
                  'PGSSLMODE': 'verify-full', 'PGSSLROOTCERT': need('P116_SOURCE_CA'),
                  'PGCONNECT_TIMEOUT': '10', 'PGOPTIONS': '-c default_transaction_read_only=on'}


def row_receipt(psql, env):
    queries = []
    for table in TABLES:
        queries.append(f"""SELECT '{table}', count(*), encode(sha256(convert_to(
            coalesce(string_agg(encode(sha256(convert_to(to_jsonb(t)::text, 'UTF8')), 'hex'), ''
            ORDER BY to_jsonb(t)::text COLLATE "C"), ''), 'UTF8')), 'hex')
            FROM lotnexo_analysis.{table} t;""")
    sql = 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY; SET LOCAL TIME ZONE \'UTC\';' + ''.join(queries) + 'COMMIT;'
    return command([psql, '-XAtq', '-v', 'ON_ERROR_STOP=1'], env=env, data=sql.encode())


@contextmanager
def local_database(bin_dir, work):
    cluster, sockets = work / 'pg', work / 'socket'
    sockets.mkdir(mode=0o700)
    env = {key: value for key, value in os.environ.items() if not key.startswith('PG')}
    env |= {'PGHOST': str(sockets), 'PGPORT': '5432', 'PGDATABASE': 'postgres'}
    command([bin_dir / 'initdb', '-D', cluster, '-A', 'trust', '--no-locale', '-E', 'UTF8'], env=env)
    command([bin_dir / 'pg_ctl', '-D', cluster, '-l', work / 'pg.log', '-w',
             '-o', f"-c listen_addresses='' -k {sockets}", 'start'], env=env)
    try:
        yield env
    finally:
        command([bin_dir / 'pg_ctl', '-D', cluster, '-w', '-m', 'immediate', 'stop'], env=env)


def main():
    if need('P116_FREE_QUOTA_CHECKED_ON') != datetime.now(timezone.utc).date().isoformat():
        raise BackupError('Current free quota confirmation missing')
    limit = int(need('P116_MAX_BACKUP_MIB'))
    if not 1 <= limit <= 256:
        raise BackupError('Invalid backup size ceiling')
    limit *= MIB
    destination = need('P116_BACKUP_PROJECT')
    bucket = need('P116_BACKUP_BUCKET')
    if not re.fullmatch('[a-z0-9]{20}', destination) or destination == SOURCE or not re.fullmatch('[a-z0-9-]{3,63}', bucket):
        raise BackupError('Separate private backup project and bucket required')
    source = Storage(SOURCE, BUCKET, need('P116_SOURCE_STORAGE_KEY'))
    target = Storage(destination, bucket, need('P116_BACKUP_STORAGE_KEY'))
    key = need('P116_BACKUP_PASSPHRASE')
    if len(key) < 24 or '\n' in key or '\r' in key:
        raise BackupError('Invalid backup passphrase')
    source_env = source_environment()
    bin_dir = Path(need('P116_PG_BIN'))
    target.private_bucket()
    before = source.inventory()
    if not before or sum(row['size'] for row in before.values()) >= limit:
        raise BackupError('Source storage exceeds approved size or is empty')
    with TemporaryDirectory(prefix='p116-', dir=need('RUNNER_TEMP')) as tmp:
        work = Path(tmp)
        payload = work / 'payload'
        payload.mkdir()
        objects = payload / 'objects'
        objects.mkdir()
        manifest = {}
        for name, entry in before.items():
            with (objects / name).open('xb') as output:
                manifest[name] = entry | {'sha256': source.download(name, entry['size'], output)}
        for name, row in manifest.items():
            if source.download(name, row['size']) != row['sha256']:
                raise BackupError('Source object changed')
        if before != source.inventory():
            raise BackupError('Source inventory changed')
        (payload / 'storage.json').write_text(json.dumps(manifest, sort_keys=True))
        dump = payload / 'schema.dump'
        receipt = row_receipt(bin_dir / 'psql', source_env)
        command([bin_dir / 'pg_dump', '--schema=lotnexo_analysis', '--format=custom', '--file', dump], env=source_env)
        if receipt != row_receipt(bin_dir / 'psql', source_env) or before != source.inventory():
            raise BackupError('Source schema data changed')
        (payload / 'schema-receipt.txt').write_bytes(receipt)
        archive, encrypted, decoded = (work / name for name in ('snapshot.tar', 'snapshot.gpg', 'decoded.tar'))
        command(['tar', '-cf', archive, '-C', payload, '.'])
        gpg = ['gpg', '--no-options', '--homedir', str(work), '--batch', '--pinentry-mode', 'loopback', '--passphrase-fd', '0']
        command([*gpg, '--symmetric', '--cipher-algo', 'AES256', '-o', encrypted, archive], data=key.encode())
        if encrypted.stat().st_size > limit:
            raise BackupError('Encrypted backup exceeds approved size')
        command([*gpg, '--decrypt', '-o', decoded, encrypted], data=key.encode())
        with archive.open('rb') as left, decoded.open('rb') as right:
            if file_digest(left, 'sha256').digest() != file_digest(right, 'sha256').digest():
                raise BackupError('Encrypted round trip mismatch')
        restored = work / 'restored'
        restored.mkdir()
        command(['tar', '-xf', decoded, '-C', restored])
        for name, row in manifest.items():
            with (restored / 'objects' / name).open('rb') as stream:
                if file_digest(stream, 'sha256').hexdigest() != row['sha256']:
                    raise BackupError('Restored object digest mismatch')
        holds = verify_hold_parts(restored / 'objects')
        with local_database(bin_dir, work) as restore_env:
            command([bin_dir / 'pg_restore', '--exit-on-error', '--no-owner', '--no-acl',
                     '-d', 'postgres', restored / 'schema.dump'], env=restore_env)
            if row_receipt(bin_dir / 'psql', restore_env) != receipt:
                raise BackupError('Restored schema receipt mismatch')
        run = need('GITHUB_RUN_ID')
        if not re.fullmatch('[0-9]{1,24}', run):
            raise BackupError('Invalid GitHub run identifier')
        name = f'p116-{run}.tar.gpg'
        with encrypted.open('rb') as stream:
            digest = file_digest(stream, 'sha256').hexdigest()
        target.save(name, encrypted)
        if target.download(name, encrypted.stat().st_size) != digest:
            raise BackupError('Stored backup digest mismatch')
        print(f'PASS backup {name} objects={len(manifest)} holds={holds} bytes={encrypted.stat().st_size} sha256={digest}')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
    except HTTPError as error:
        raise SystemExit(f'P116 backup refused: HTTP {error.code}') from None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        message = str(error) if isinstance(error, BackupError) else type(error).__name__
        raise SystemExit(f'P116 backup stopped: {message}') from None
