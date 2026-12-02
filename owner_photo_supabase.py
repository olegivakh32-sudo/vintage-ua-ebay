"""Private LOT-004 object transfer. The worker receives only signed links."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import sleep
from urllib.parse import parse_qs, urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import requests

from owner_photo_transfer import ArchiveSpec, HEX64, atomic_file, checksum, write_block
from s1_acceptance import StopRun, durable_report


BUCKET = 'lotnexo-transfer'
PART_BYTES = 5 * 1024**2
MAX_RESULT = 64 * 1024**2
GET_SECONDS = 30 * 60
PLAN_LIMIT = 48 * 1024
PROBE = b'LOTNEXO private Storage probe'
REF = re.compile(r'[a-z0-9]{20}')
SCOPE = re.compile(r'[a-f0-9]{24}')
TRANSIENT = {408, 429, 500, 502, 503, 504}


def timestamp():
    return int(datetime.now(timezone.utc).timestamp())


def part_sizes(size):
    return [min(PART_BYTES, size - offset) for offset in range(0, size, PART_BYTES)]


def object_path(scope, name):
    return f'lot004/{scope}/{name}'


def endpoint(ref, scope, name, *, upload=False, public=False):
    path = 'public' if public else 'upload/sign' if upload else 'sign'
    return f'https://{ref}.supabase.co/storage/v1/object/{path}/{BUCKET}/{object_path(scope, name)}'


def check_link(url, base):
    if not isinstance(url, str):
        raise StopRun('SUPABASE_SIGNED_OBJECT_INVALID')
    address = urlsplit(url)
    params = parse_qs(address.query, keep_blank_values=True)
    token = params.get('token', [])
    if (url.partition('?')[0] != base or address.fragment or set(params) != {'token'}
            or len(token) != 1 or not re.fullmatch(r'[A-Za-z0-9._~-]+', token[0])):
        raise StopRun('SUPABASE_SIGNED_OBJECT_INVALID')


def validate_plan(plan, spec, *, expect_input_fresh):
    if not isinstance(plan, dict) or set(plan) != {
            'provider', 'project', 'scope', 'read_until', 'input_key', 'input', 'result', 'probe', 'receipt'}:
        raise StopRun('SUPABASE_PLAN_INVALID')
    ref, scope, key = plan['project'], plan['scope'], plan['input_key']
    expires = plan['read_until']
    if (plan['provider'] != 'supabase-v1' or not all(isinstance(v, str) for v in (ref, scope, key))
            or not REF.fullmatch(ref) or not SCOPE.fullmatch(scope)
            or not HEX64.fullmatch(key) or type(expires) is not int):
        raise StopRun('SUPABASE_PLAN_INVALID')
    if expect_input_fresh and not timestamp() < expires <= timestamp() + GET_SECONDS:
        raise StopRun('SUPABASE_INPUT_LINK_EXPIRED')
    if not isinstance(plan['input'], list) or len(plan['input']) != len(part_sizes(spec.size)):
        raise StopRun('SUPABASE_INPUT_PARTS_INVALID')
    if not isinstance(plan['result'], list) or len(plan['result']) != len(part_sizes(MAX_RESULT)):
        raise StopRun('SUPABASE_RESULT_PARTS_INVALID')
    for index, part in enumerate(plan['input']):
        if (not isinstance(part, dict) or set(part) != {'url', 'sha256'}
                or not isinstance(part['sha256'], str) or not HEX64.fullmatch(part['sha256'])):
            raise StopRun('SUPABASE_INPUT_PARTS_INVALID')
        check_link(part['url'], endpoint(ref, scope, f'in-{index:02d}'))
    for index, url in enumerate(plan['result']):
        check_link(url, endpoint(ref, scope, f'out-{index:02d}', upload=True))
    for name in ('probe', 'receipt'):
        check_link(plan[name], endpoint(ref, scope, name, upload=True))
    return bytes.fromhex(key)


def transfer_request(method, url, *, max_bytes=0, payload=None):
    """Signed requests are confined to a validated object and never log its URL."""
    for attempt in range(3):
        try:
            headers = {'Accept-Encoding': 'identity'}
            if method == 'PUT':
                headers |= {'Content-Type': 'application/octet-stream', 'x-upsert': 'true', 'Cache-Control': 'no-store'}
            with requests.request(method, url, headers=headers, data=payload, stream=True,
                                  timeout=(5, 25), allow_redirects=False) as reply:
                if method == 'PUT' and reply.status_code in (200, 201, 204):
                    return None
                if method == 'GET' and reply.status_code == 200:
                    body = bytearray()
                    for data in reply.iter_content(64 * 1024):
                        body.extend(data)
                        if len(body) > max_bytes:
                            raise StopRun('SUPABASE_OBJECT_TOO_LARGE')
                    return bytes(body)
                if reply.status_code not in TRANSIENT:
                    raise StopRun(f'SUPABASE_{method}_HTTP_{reply.status_code}')
        except requests.RequestException:
            pass
        if attempt < 2:
            sleep(attempt + 1)
    raise StopRun(f'SUPABASE_{method}_TRANSPORT_FAILED')


def require_private(plan, name):
    url = endpoint(plan['project'], plan['scope'], name, public=True)
    try:
        with requests.get(url, headers={'Range': 'bytes=0-0'}, stream=True,
                          timeout=(5, 10), allow_redirects=False) as reply:
            if reply.status_code not in (400, 401, 403, 404):
                raise StopRun('SUPABASE_ANONYMOUS_ACCESS_NOT_BLOCKED')
    except requests.RequestException:
        raise StopRun('SUPABASE_PRIVACY_CHECK_UNAVAILABLE') from None


def input_aad(plan, spec, index):
    return f'LOTNEXO-SUPABASE-1|{plan["scope"]}|{spec.sha256}|{index}'.encode()


def unpack_part(cipher, data, plan, spec, index):
    return cipher.decrypt(data[:12], data[12:], input_aad(plan, spec, index))


def valid_checkpoint(path, sizes):
    if not path.exists():
        return 0
    size = path.stat().st_size
    complete = 0
    for part_size in sizes:
        if complete + part_size > size:
            break
        complete += part_size
    if size > sum(sizes):
        raise StopRun('SUPABASE_CHECKPOINT_TOO_LARGE')
    if complete != size:
        with path.open('r+b') as partial:
            partial.truncate(complete)
    return complete


def fetch_input(plan, spec, archive):
    key = validate_plan(plan, spec, expect_input_fresh=True)
    if archive.exists():
        if not spec.matches(archive):
            raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')
        return
    require_private(plan, 'in-00')
    cipher = AESGCM(key)
    partial = archive.with_name('supabase-input.part')
    sizes = part_sizes(spec.size)
    received = valid_checkpoint(partial, sizes)
    offset = 0
    for index, (part, size) in enumerate(zip(plan['input'], sizes, strict=True)):
        if offset >= received:
            data = transfer_request('GET', part['url'], max_bytes=size + 28)
            if len(data) != size + 28 or sha256(data).hexdigest() != part['sha256']:
                raise StopRun(f'SUPABASE_INPUT_PART_CHECKSUM_MISMATCH_{index}')
            plain = unpack_part(cipher, data, plan, spec, index)
            write_block(partial, offset, plain)
            print(f'Supabase input verified {offset + size}/{spec.size} bytes', flush=True)
        offset += size
    if not spec.matches(partial):
        raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')
    os.replace(partial, archive)


def probe_output(plan, spec):
    validate_plan(plan, spec, expect_input_fresh=True)
    transfer_request('PUT', plan['probe'], payload=PROBE)
    require_private(plan, 'probe')


def receipt_tag(key, scope, payload):
    return hmac.new(key, b'LOTNEXO-SUPABASE-RECEIPT-1\0' + scope.encode() + b'\0' + payload, sha256).hexdigest()


def deliver_result(plan, spec, source, run_id, revision):
    key = validate_plan(plan, spec, expect_input_fresh=False)
    size = source.stat().st_size
    if not 0 < size <= MAX_RESULT:
        raise StopRun('SUPABASE_RESULT_SIZE_INVALID')
    rows = []
    outbound = source.parent / f'.supabase-out-{plan["scope"]}-{run_id}'
    outbound.mkdir(mode=0o700, exist_ok=True)
    with source.open('rb') as stream:
        for index, length in enumerate(part_sizes(size)):
            data = stream.read(length)
            if len(data) != length:
                raise StopRun('SUPABASE_RESULT_SIZE_INVALID')
            digest = sha256(data).hexdigest()
            marker = outbound / f'{index:02d}'
            if marker.exists() and marker.read_text() != digest:
                raise StopRun('SUPABASE_RESULT_CHECKPOINT_MISMATCH')
            if not marker.exists():
                transfer_request('PUT', plan['result'][index], payload=data)
                atomic_file(marker, lambda target: target.write(digest.encode()))
            rows.append(digest)
    require_private(plan, 'out-00')
    result = {'bytes': size, 'sha256': checksum(source), 'parts': rows, 'run_id': run_id, 'revision': revision}
    payload = json.dumps(result, sort_keys=True, separators=(',', ':')).encode()
    receipt = receipt_tag(key, plan['scope'], payload).encode() + b'\n' + payload
    transfer_request('PUT', plan['receipt'], payload=receipt)
    require_private(plan, 'receipt')


class Signer:
    def __init__(self, project, key, *, legacy=False):
        if not REF.fullmatch(project) or not key:
            raise StopRun('SUPABASE_OPERATOR_CONFIGURATION_MISSING')
        self.ref = project
        self.base = f'https://{project}.supabase.co/storage/v1'
        self.headers = {'apikey': key}
        if legacy:
            self.headers['Authorization'] = f'Bearer {key}'

    def admin(self, method, url, **kwargs):
        try:
            with requests.request(method, url, headers=self.headers | kwargs.pop('headers', {}),
                                  timeout=(5, 18), allow_redirects=False, **kwargs) as reply:
                if reply.status_code not in (200, 201):
                    raise StopRun(f'SUPABASE_SIGNER_HTTP_{reply.status_code}')
                return reply.json()
        except (requests.RequestException, ValueError):
            raise StopRun('SUPABASE_SIGNER_UNAVAILABLE') from None

    def check_bucket(self):
        data = self.admin('GET', f'{self.base}/bucket/{BUCKET}')
        if not isinstance(data, dict) or data.get('public') is not False:
            raise StopRun('SUPABASE_BUCKET_NOT_PRIVATE')

    def sign(self, scope, name, *, upload=False):
        target = endpoint(self.ref, scope, name, upload=upload)
        options = {'headers': {'x-upsert': 'true'}, 'json': {}} if upload else {'json': {'expiresIn': GET_SECONDS}}
        row = self.admin('POST', target, **options)
        suffix = row.get('url' if upload else 'signedURL') if isinstance(row, dict) else None
        if not isinstance(suffix, str) or not suffix.startswith('/object/'):
            raise StopRun('SUPABASE_SIGNER_INVALID_RESPONSE')
        result = self.base + suffix
        check_link(result, target)
        return result


def stage_inputs(signer, scope, key, source, spec, directory):
    if not SCOPE.fullmatch(scope) or len(key) != 32 or not spec.matches(source):
        raise StopRun('SUPABASE_STAGING_INPUT_INVALID')
    signer.check_bucket()
    directory.mkdir(mode=0o700, exist_ok=True)
    require_operator_directory(directory)
    plan = {'provider': 'supabase-v1', 'project': signer.ref, 'scope': scope, 'input_key': key.hex()}
    cipher = AESGCM(key)
    completed = []
    sizes = part_sizes(spec.size)
    with source.open('rb') as stream:
        for index, size in enumerate(sizes):
            name = f'in-{index:02d}'
            sealed = directory / name
            clear = stream.read(size)
            if not sealed.exists():
                nonce = os.urandom(12)
                data = nonce + cipher.encrypt(nonce, clear, input_aad(plan, spec, index))
                atomic_file(sealed, lambda target: target.write(data), exclusive=True)
            data = sealed.read_bytes()
            if unpack_part(cipher, data, plan, spec, index) != clear:
                raise StopRun('SUPABASE_STAGING_CHECKPOINT_MISMATCH')
            digest = sha256(data).hexdigest()
            marker = directory / f'{name}.uploaded'
            if marker.exists() and marker.read_text() != digest:
                raise StopRun('SUPABASE_STAGING_CHECKPOINT_MISMATCH')
            if not marker.exists():
                transfer_request('PUT', signer.sign(scope, name, upload=True), payload=data)
                atomic_file(marker, lambda target: target.write(digest.encode()))
            completed.append((name, digest))
            print(f'Supabase staged part {index + 1}/{len(sizes)}', flush=True)
    plan['result'] = [signer.sign(scope, f'out-{i:02d}', upload=True) for i, _ in enumerate(part_sizes(MAX_RESULT))]
    for name in ('probe', 'receipt'):
        plan[name] = signer.sign(scope, name, upload=True)
    plan['read_until'] = timestamp() + GET_SECONDS
    plan['input'] = [{'url': signer.sign(scope, name), 'sha256': digest} for name, digest in completed]
    validate_plan(plan, spec, expect_input_fresh=True)
    payload = json.dumps(plan, separators=(',', ':')).encode()
    if len(payload) > PLAN_LIMIT:
        raise StopRun('SUPABASE_PLAN_EXCEEDS_GITHUB_SECRET_LIMIT')
    atomic_file(directory / 'github-transfer.json', lambda target: target.write(payload))


def require_operator_directory(directory):
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise StopRun('SUPABASE_OPERATOR_DIRECTORY_MUST_BE_PRIVATE')


def receive_result(signer, scope, key, directory, run_id, revision):
    signer.check_bucket()
    wire = transfer_request('GET', signer.sign(scope, 'receipt'), max_bytes=4096)
    signature, _, payload = wire.partition(b'\n')
    if not hmac.compare_digest(signature, receipt_tag(key, scope, payload).encode()):
        raise StopRun('SUPABASE_RESULT_RECEIPT_INVALID')
    report = json.loads(payload)
    size, digest, parts = report['bytes'], report['sha256'], report['parts']
    if (report['run_id'] != run_id or report['revision'] != revision or type(size) is not int
            or not 0 < size <= MAX_RESULT or not HEX64.fullmatch(digest)
            or len(parts) != len(part_sizes(size)) or any(not HEX64.fullmatch(part) for part in parts)):
        raise StopRun('SUPABASE_RESULT_RECEIPT_INVALID')
    directory.mkdir(mode=0o700, exist_ok=True)
    require_operator_directory(directory)
    receipt = directory / 'supabase-result.json'
    if receipt.exists():
        if json.loads(receipt.read_bytes()) != report:
            raise StopRun('SUPABASE_RESULT_RECEIPT_CHANGED')
    else:
        durable_report(receipt, report)
    destination = directory / 'evidence.enc'
    if destination.exists():
        if destination.stat().st_size != size or checksum(destination) != digest:
            raise StopRun('SUPABASE_RESULT_CHECKSUM_MISMATCH')
        return destination, report
    partial = directory / 'supabase-result.part'
    sizes = part_sizes(size)
    received = valid_checkpoint(partial, sizes)
    offset = 0
    for index, (expected, length) in enumerate(zip(parts, sizes, strict=True)):
        if offset >= received:
            data = transfer_request('GET', signer.sign(scope, f'out-{index:02d}'), max_bytes=length)
            if len(data) != length or sha256(data).hexdigest() != expected:
                raise StopRun(f'SUPABASE_RESULT_PART_CHECKSUM_MISMATCH_{index}')
            write_block(partial, offset, data)
        offset += length
    if checksum(partial) != digest:
        raise StopRun('SUPABASE_RESULT_CHECKSUM_MISMATCH')
    os.replace(partial, destination)
    return destination, report


def main():
    from owner_photo_trial_live import ARCHIVE_BYTES, ARCHIVE_SHA, decrypt_evidence

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('prepare', 'receive'))
    parser.add_argument('--project', required=True)
    parser.add_argument('--scope', required=True)
    parser.add_argument('--transfer-key-file', type=Path, required=True)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--run-id')
    parser.add_argument('--revision')
    parser.add_argument('--evidence-key', type=Path)
    parser.add_argument('--legacy-key', action='store_true')
    args = parser.parse_args()
    try:
        signer = Signer(args.project, os.environ.get('LOTNEXO_SUPABASE_KEY', ''), legacy=args.legacy_key)
        key = args.transfer_key_file.read_bytes()
        if not SCOPE.fullmatch(args.scope) or len(key) != 32:
            raise StopRun('SUPABASE_OPERATOR_CONFIGURATION_MISSING')
        if args.mode == 'prepare':
            if args.archive is None:
                parser.error('prepare requires --archive')
            stage_inputs(signer, args.scope, key, args.archive, ArchiveSpec(ARCHIVE_BYTES, ARCHIVE_SHA), args.directory)
        else:
            if not all((args.run_id, args.revision, args.evidence_key)):
                parser.error('receive requires --run-id, --revision and --evidence-key')
            encrypted, report = receive_result(signer, args.scope, key, args.directory, args.run_id, args.revision)
            with TemporaryDirectory(dir=args.directory, prefix='.decoded-') as tmp:
                verified = Path(tmp) / 'evidence.zip'
                decrypt_evidence(encrypted, args.evidence_key, verified)
                final = args.directory / 'evidence.zip'
                if final.exists() and checksum(final) != checksum(verified):
                    raise StopRun('SUPABASE_RESULT_CHECKSUM_MISMATCH')
                if not final.exists():
                    os.replace(verified, final)
            durable_report(args.directory / 'result-ack.json', report)
            print('Supabase encrypted result verified, decrypted and acknowledged', flush=True)
    except (StopRun, OSError, ValueError, TypeError, KeyError, InvalidTag) as error:
        parser.exit(1, (str(error) if isinstance(error, StopRun) else 'SUPABASE_OPERATOR_TRANSFER_FAILED') + '\n')


if __name__ == '__main__':
    main()
