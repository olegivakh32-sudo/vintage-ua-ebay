"""Stage, dispatch, receive and acknowledge a private LOTNEXO transfer."""
import argparse
from fcntl import LOCK_EX, flock
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
import subprocess
from time import time
from urllib.parse import parse_qs, urlsplit
from base64 import urlsafe_b64decode
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import requests

import owner_photo_supabase as storage
from owner_photo_transfer import ArchiveSpec, atomic_file, checksum
from s1_acceptance import StopRun, durable_report

REPO = 'olegivakh32-sudo/vintage-ua-ebay'
WORKFLOW = 'lotnexo-managed-transport.yml'
ANALYSIS_WORKFLOW = 'lotnexo-managed-analysis.yml'
ANALYSIS_TAG = 'p096-lot004-managed-approved-r2'
SIGNED_TAG = 'lotnexo-analysis-stable-v1'
SIGNED_WORKFLOW = 'lotnexo-signed-analysis.yml'
AUDIENCE = 'lotnexo-transport'
PART_LIMIT = 5 * 1024**2
MAX_CONTROL = 64 * 1024
SHA = re.compile('[a-f0-9]{40}')
RUN_ID = re.compile('[0-9]{1,20}')


def configure_storage():
    storage.PART_BYTES = PART_LIMIT - 28
    storage.GET_SECONDS = 30 * 60


def read_json(method, url, *, headers=None, body=None, allowed=(200,)):
    with requests.request(method, url, headers=headers, json=body, stream=True,
                          allow_redirects=False, timeout=(5, 20)) as reply:
        if reply.status_code not in allowed:
            raise StopRun(f'TRANSPORT_CONTROL_HTTP_{reply.status_code}')
        data = bytearray()
        for chunk in reply.iter_content(4096):
            data.extend(chunk)
            if len(data) > MAX_CONTROL:
                raise StopRun('TRANSPORT_CONTROL_RESPONSE_TOO_LARGE')
        return json.loads(data) if data else None


def job_id(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise StopRun('TRANSPORT_JOB_ID_INVALID')
    return value


def validated_project(value):
    if not storage.REF.fullmatch(value):
        raise StopRun('TRANSPORT_PROJECT_INVALID')
    return value


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    storage.require_operator_directory(path)


def save(path, value):
    payload = json.dumps(value, separators=(',', ':')).encode()
    atomic_file(path, lambda target: target.write(payload), exclusive=True)


def load(path):
    return json.loads(path.read_bytes())


def url_expiry(url):
    token, = parse_qs(urlsplit(url).query)['token']
    _, claims, _ = token.split('.')
    value = json.loads(urlsafe_b64decode(claims + '=' * (-len(claims) % 4)))['exp']
    if type(value) is not int:
        raise StopRun('TRANSPORT_URL_EXPIRY_INVALID')
    return value


def plan_expirations(plan):
    return [url_expiry(part['url']) for part in plan['input']] + [
        url_expiry(url) for url in (*plan['result'], plan['probe'], plan['receipt'])
    ]


def transfer_expiry(plan):
    return min(plan['read_until'], *plan_expirations(plan))


class Operator:
    def __init__(self, project):
        key = os.environ.get('LOTNEXO_SUPABASE_KEY', '')
        self.storage = storage.Signer(project, key, legacy=True)
        self.registry = f'https://{project}.supabase.co/rest/v1/lotnexo_transport_jobs'
        self.registry_headers = self.storage.headers | {
            'Accept-Profile': 'lotnexo_transport', 'Content-Profile': 'lotnexo_transport',
        }

    def row(self, job):
        rows = read_json('GET', f'{self.registry}?id=eq.{job_id(job)}',
                         headers=self.registry_headers)
        if len(rows) > 1:
            raise StopRun('TRANSPORT_JOB_DUPLICATE')
        return rows[0] if rows else None

    def register(self, state, payload):
        expires = datetime.fromtimestamp(transfer_expiry(payload['plan']), timezone.utc)
        if expires.timestamp() - time() < 300:
            raise StopRun('TRANSPORT_PLAN_EXPIRED')
        plan = payload['plan']
        cleanup_after = datetime.fromtimestamp(max(plan_expirations(plan)), timezone.utc)
        row = {'id': state['id'], 'revision': state['revision'],
               'expires_at': expires.isoformat(), 'cleanup_after': cleanup_after.isoformat(),
               'storage_scope': state['scope'], 'input_parts': len(plan['input']),
               'output_parts': len(plan['result']), 'payload': payload}
        read_json('POST', self.registry, headers=self.registry_headers | {
            'Prefer': 'resolution=ignore-duplicates,return=minimal',
        }, body=row, allowed=(200, 201, 204))
        stored = self.row(state['id'])
        if not stored or stored['revision'] != state['revision'] or stored['payload'] != payload:
            raise StopRun('TRANSPORT_REGISTRATION_MISMATCH')

    def acknowledge(self, job, run_id):
        read_json('PATCH', f'{self.registry}?id=eq.{job_id(job)}&run_id=eq.{run_id}',
                  headers=self.registry_headers, body={
                      'acknowledged_at': datetime.now(timezone.utc).isoformat(), 'payload': None,
                  }, allowed=(204,))
        row = self.row(job)
        if not row or row['run_id'] != run_id or row['payload'] is not None:
            raise StopRun('TRANSPORT_ACKNOWLEDGMENT_FAILED')


def stage(operator, directory, archive, revision, *, grant=None):
    if not SHA.fullmatch(revision):
        raise StopRun('TRANSPORT_REVISION_INVALID')
    private_directory(directory)
    spec = ArchiveSpec(archive.stat().st_size, checksum(archive))
    state_path = directory / 'job.json'
    if not state_path.exists():
        save(state_path, {'id': str(uuid4()), 'scope': token_hex(12), 'key': token_bytes(32).hex(),
                          'revision': revision, 'bytes': spec.size, 'sha256': spec.sha256, **({'grant': grant} if grant else {})})
    state = load(state_path)
    if state.get('grant') != grant:
        raise StopRun('TRANSPORT_APPROVAL_CHANGED')
    if 'key' not in state:
        raise StopRun('TRANSPORT_JOB_ALREADY_ACKNOWLEDGED')
    if (state['revision'], state['bytes'], state['sha256']) != (revision, spec.size, spec.sha256):
        raise StopRun('TRANSPORT_JOB_INPUT_CHANGED')
    plan_path = directory / 'github-transfer.json'
    if not plan_path.exists():
        storage.stage_inputs(operator.storage, state['scope'], bytes.fromhex(state['key']),
                             archive, spec, directory)
    plan = load(plan_path)
    storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['scope'] != state['scope'] or plan['input_key'] != state['key']:
        raise StopRun('TRANSPORT_PLAN_IDENTITY_MISMATCH')
    operator.register(state, registered_payload(state, plan))
    print(f"Registered transport job {state['id']}.", flush=True)


def registered_payload(state, plan):
    payload = {'bytes': state['bytes'], 'sha256': state['sha256'], 'plan': plan}
    return payload | {'grant': state['grant']} if 'grant' in state else payload


def dispatch(operator, directory, ref, *, workflow=WORKFLOW, validation_only=None):
    storage.require_operator_directory(directory)
    state = load(directory/'job.json')
    row = operator.row(state['id'])
    if not row or row['revision'] != state['revision'] or row['run_id'] or not row['payload']:
        raise StopRun('TRANSPORT_JOB_NOT_DISPATCHABLE')
    # The dispatch marker prevents an automatic duplicate after a lost response.
    if transfer_expiry(row['payload']['plan'])-time() < 600:
        raise StopRun('TRANSPORT_DISPATCH_WINDOW_TOO_SHORT')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,127}', ref):
        raise StopRun('TRANSPORT_REF_INVALID')
    verified = subprocess.run(
        ['gh', 'api', f'repos/{REPO}/commits/{ref}', '--jq', '.sha'],
        check=True, capture_output=True, text=True, timeout=20,
    ).stdout.strip()
    if verified != state['revision']:
        raise StopRun('TRANSPORT_REF_REVISION_MISMATCH')
    if (directory/'dispatch.json').exists():
        raise StopRun('TRANSPORT_DISPATCH_ALREADY_ATTEMPTED')
    save(directory/'dispatch.json', {'ref': ref})
    command = ['gh', 'workflow', 'run', workflow, '--repo', REPO, '--ref', ref, '-f', f"job={state['id']}"]
    if validation_only is not None:
        command += ['-f', 'validation_only=' + str(validation_only).lower()]
    subprocess.run(
        command,
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25,
    )
    print('Transport workflow dispatch accepted.', flush=True)


def oidc_token():
    endpoint = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL']
    address = urlsplit(endpoint)
    if (address.scheme != 'https' or address.username or address.password or
            not address.hostname or not address.hostname.endswith('.actions.githubusercontent.com')):
        raise StopRun('TRANSPORT_OIDC_ENDPOINT_INVALID')
    separator = '&' if address.query else '?'
    claims = read_json('GET', endpoint + separator + 'audience=' + AUDIENCE,
                       headers={'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
    return claims['value']


def aad(job, run_id, revision):
    return f'LOTNEXO-TRANSPORT-1|{job}|{run_id}|{revision}'.encode()


def receive_archive(project, directory, *, analysis=False, authorize=None):
    job = job_id(os.environ['LOTNEXO_JOB'])
    run_id, revision = os.environ['GITHUB_RUN_ID'], os.environ['GITHUB_SHA']
    if (os.environ.get('GITHUB_REPOSITORY') != REPO or os.environ.get('GITHUB_RUN_ATTEMPT') != '1'
            or not RUN_ID.fullmatch(run_id) or not SHA.fullmatch(revision)
            or 'LOTNEXO_SUPABASE_KEY' in os.environ):
        raise StopRun('TRANSPORT_WORKER_CONTEXT_INVALID')
    endpoint = f'https://{project}.supabase.co/functions/v1/lotnexo-transport'
    if analysis:
        endpoint += '/analysis'
    payload = read_json('POST', endpoint,
                        headers={'Authorization': 'Bearer ' + oidc_token(), 'X-LOTNEXO-Job': job})
    if authorize is not None:
        authorize(payload, revision)
    spec = ArchiveSpec(payload['bytes'], payload['sha256'])
    plan = payload['plan']
    key = storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['project'] != project or transfer_expiry(plan)-time() < 300:
        raise StopRun('TRANSPORT_PLAN_SCOPE_OR_LIFETIME_INVALID')
    private_directory(directory)
    archive = directory/'input.zip'
    storage.fetch_input(plan, spec, archive)
    return job, run_id, revision, spec, plan, key, archive


def worker(project, directory):
    job, run_id, revision, spec, plan, key, archive = receive_archive(project, directory)
    result = directory/'verified.enc'
    nonce = token_bytes(12)
    report = json.dumps({'job': job, 'bytes': spec.size, 'sha256': checksum(archive)}).encode()
    result.write_bytes(nonce + AESGCM(key).encrypt(nonce, report, aad(job, run_id, revision)))
    storage.deliver_result(plan, spec, result, run_id, revision)
    print('Archive verified and encrypted receipt returned.', flush=True)


def analysis_aad(job, run_id, revision):
    return b'LOTNEXO-ANALYSIS-1|' + aad(job, run_id, revision)


def encrypt_analysis_result(destination, payload, key, job, run_id, revision):
    nonce = token_bytes(12)
    encrypted = AESGCM(key).encrypt(nonce, payload, analysis_aad(job, run_id, revision))
    atomic_file(destination, lambda stream: stream.write(nonce + encrypted))


def collect(operator, directory, *, analysis=False):
    storage.require_operator_directory(directory)
    state = load(directory/'job.json')
    row = operator.row(state['id'])
    if not row or row['revision'] != state['revision'] or not RUN_ID.fullmatch(row['run_id'] or ''):
        raise StopRun('TRANSPORT_JOB_NOT_CLAIMED')
    job, run_id, revision = state['id'], row['run_id'], state['revision']
    result_dir = directory/'result'
    expected = {'job': job, 'bytes': state['bytes'], 'sha256': state['sha256']}
    verified = directory/'verified.json'
    if not verified.exists():
        key = bytes.fromhex(state['key'])
        result, _ = storage.receive_result(operator.storage, state['scope'], key, result_dir, run_id, revision)
        if analysis:
            data = result.read_bytes()
            payload = AESGCM(key).decrypt(data[:12], data[12:], analysis_aad(job, run_id, revision))
            atomic_file(result_dir / 'analysis-evidence.zip', lambda stream: stream.write(payload))
            report = expected
        else:
            data = result.read_bytes()
            report = json.loads(AESGCM(key).decrypt(data[:12], data[12:], aad(job, run_id, revision)))
        if report != expected:
            raise StopRun('TRANSPORT_RESULT_MISMATCH')
        durable_report(verified, report)
    if load(verified) != expected:
        raise StopRun('TRANSPORT_RESULT_MISMATCH')
    if analysis and not (result_dir / 'analysis-evidence.zip').is_file():
        raise StopRun('TRANSPORT_ANALYSIS_EVIDENCE_MISSING')
    if row['payload'] is not None:
        operator.acknowledge(job, run_id)
    receipt = load(result_dir/'supabase-result.json')
    cleanup_storage(operator.storage, state, len(receipt['parts']))
    retire_local(directory, state)
    print('Receipt verified and temporary cloud payloads removed.', flush=True)


def cleanup_storage(signer, state, result_parts):
    scope = state['scope']
    if not storage.SCOPE.fullmatch(scope):
        raise StopRun('TRANSPORT_CLEANUP_SCOPE_INVALID')
    prefix = 'lot004/' + scope
    names = [f'in-{i:02d}' for i in range(len(storage.part_sizes(state['bytes'])))]
    names += [f'out-{i:02d}' for i in range(result_parts)] + ['receipt', 'probe']
    for offset in range(0, len(names), 10):
        signer.admin('DELETE', signer.base + '/object/' + storage.BUCKET,
                     json={'prefixes': [f'{prefix}/{name}' for name in names[offset:offset+10]]})
    remaining = signer.admin('POST', signer.base + '/object/list/' + storage.BUCKET,
                             json={'prefix': prefix, 'limit': 100})
    if remaining:
        raise StopRun('TRANSPORT_CLEANUP_INCOMPLETE')


def retire_local(directory, state):
    (directory/'github-transfer.json').unlink(missing_ok=True)
    for index in range(len(storage.part_sizes(state['bytes']))):
        for suffix in ('', '.uploaded'):
            (directory/f'in-{index:02d}{suffix}').unlink(missing_ok=True)
    state.pop('key', None)
    state.pop('grant', None)
    durable_report(directory/'job.json', state)



def expire(operator, directory):
    state = load(directory/'job.json')
    plan_path = directory/'github-transfer.json'
    if not plan_path.exists():
        if 'key' not in state:
            return
        raise StopRun('TRANSPORT_EXPIRATION_CANNOT_BE_PROVEN')
    plan = load(plan_path)
    storage.validate_plan(plan, ArchiveSpec(state['bytes'], state['sha256']), expect_input_fresh=False)
    if plan['scope'] != state['scope'] or plan['input_key'] != state['key']:
        raise StopRun('TRANSPORT_PLAN_IDENTITY_MISMATCH')
    # Wait for every write grant to expire before removing abandoned objects.
    if max(plan_expirations(plan)) >= time():
        raise StopRun('TRANSPORT_JOB_STILL_HAS_VALID_URLS')
    row = operator.row(state['id'])
    if row and (row['revision'] != state['revision'] or row['payload'] not in
                (None, registered_payload(state, plan))):
        raise StopRun('TRANSPORT_REGISTRATION_MISMATCH')
    cleanup_storage(operator.storage, state, len(plan['result']))
    if row:
        read_json('DELETE', f"{operator.registry}?id=eq.{job_id(state['id'])}",
                  headers=operator.registry_headers, allowed=(204,))
    retire_local(directory, state)
    print('Expired transport job and temporary objects removed.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('stage', 'dispatch', 'dispatch-analysis', 'worker', 'collect', 'collect-analysis', 'expire'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--ref')
    args = parser.parse_args()
    configure_storage()
    try:
        project = validated_project(os.environ.get('LOTNEXO_PROJECT', ''))
        if args.mode == 'worker':
            worker(project, args.directory)
            return
        operator = Operator(project)
        private_directory(args.directory)
        with (args.directory/'.operator.lock').open('a') as lock:
            flock(lock, LOCK_EX)
            if args.mode == 'stage':
                if not args.archive or not args.revision:
                    parser.error('stage requires --archive and --revision')
                stage(operator, args.directory, args.archive, args.revision)
            elif args.mode == 'dispatch':
                if not args.ref:
                    parser.error('dispatch requires --ref')
                dispatch(operator, args.directory, args.ref)
            elif args.mode == 'dispatch-analysis':
                dispatch(operator, args.directory, ANALYSIS_TAG, workflow=ANALYSIS_WORKFLOW)
            elif args.mode in ('collect', 'collect-analysis'):
                collect(operator, args.directory, analysis=args.mode == 'collect-analysis')
            else:
                expire(operator, args.directory)
    except Exception as error:
        # HTTP errors and parser exceptions can contain credentials or signed URLs.
        code = str(error) if isinstance(error, StopRun) else type(error).__name__
        print(f'Transport stopped: {code}.', flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
