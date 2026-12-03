"""Synthetic Supabase transport operator and protected GitHub runner."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_bytes, token_hex
from time import monotonic, time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import owner_photo_supabase as storage
from lot004_transport_only import create_fixture
from s1_acceptance import StopRun

PROJECT = 'ckkhsyljhwxodpucbomn'
REPO = 'olegivakh32-sudo/vintage-ua-ebay'
TAG = 'p094-lotnexo-supabase-e2e-01'
CASES = {'lot-size': (16926770, 'SMALL'), '24-max': (251660854, 'LARGE')}
# Reserve the nonce and authentication tag within the wire limit.
storage.PART_BYTES = 5 * 1024**2 - 28
storage.MAX_RESULT = 65536
storage.GET_SECONDS = 20 * 60


EXPECTED_MANIFESTS = {
    'lot-size': (3965, 'bd79f5fdebe834f820c4d7a7a3d9b8c04c8d6680a18b8f7f6149952d3b657afc', 'b5514236a2cc6c45ed947a13a8b8e820087b91c0f191e9078eac63b55c19963a'),
    '24-max': (29255, 'a1f93c0fafb31c78ee76e3bf2e6b16cdbce43b1ea2ead8c393e2288be3fc929e', '43f1dd3c55ea33c2993c2dc466e744f4b5ce8e6245df12bba3bc474bfc6f2024'),
}
MINIMUM_READ_SECONDS = 300


class Interrupted(Exception):
    pass


def fixture(directory, case):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    storage.require_operator_directory(directory)
    spec = create_fixture(directory / 'expected.zip', case)
    if spec.size != CASES[case][0]:
        raise StopRun('UNEXPECTED_SYNTHETIC_FIXTURE_SIZE')
    return spec


def seal(key, scope, report):
    nonce = token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, json.dumps(report).encode(), scope.encode())


def receive_report(key, scope, data):
    return json.loads(AESGCM(key).decrypt(data[:12], data[12:], scope.encode()))


def run_case(directory, case, plan, run_id, revision):
    spec = fixture(directory, case)
    key = storage.validate_plan(plan, spec, expect_input_fresh=True)
    storage.probe_output(plan, spec)
    original = storage.transfer_request
    calls = []
    first = plan['input'][0]['url']
    second = plan['input'][1]['url']

    def interrupt(method, url, **kwargs):
        if method == 'GET' and url == first:
            calls.append('first')
        if method == 'GET' and url == second and 'interrupted' not in calls:
            calls.append('interrupted')
            raise Interrupted
        return original(method, url, **kwargs)

    archive = directory / 'received.zip'
    begin = monotonic()
    storage.transfer_request = interrupt
    try:
        try:
            storage.fetch_input(plan, spec, archive)
        except Interrupted:
            pass
        offset = archive.with_name('supabase-input.part').stat().st_size
        if offset != storage.PART_BYTES:
            raise StopRun('CHECKPOINT_OFFSET_MISMATCH')
        storage.fetch_input(plan, spec, archive)
    finally:
        storage.transfer_request = original
    if calls != ['first', 'interrupted'] or not spec.matches(archive):
        raise StopRun('RESUME_VERIFICATION_FAILED')
    report = {'case': case, 'run_id': run_id, 'revision': revision,
              'bytes': spec.size, 'sha256': spec.sha256, 'resumed_offset': offset,
              'forced_interruptions': 1, 'seconds': round(monotonic() - begin, 3)}
    result = directory / 'report.enc'
    result.write_bytes(seal(key, plan['scope'], report))
    storage.deliver_result(plan, spec, result, run_id, revision)


def runner(directory):
    expected = {'GITHUB_ACTIONS':'true', 'GITHUB_REPOSITORY':REPO, 'GITHUB_EVENT_NAME':'push',
                'GITHUB_REF':f'refs/tags/{TAG}', 'GITHUB_RUN_ATTEMPT':'1'}
    if any(os.environ.get(name) != value for name, value in expected.items()) or 'LOTNEXO_SUPABASE_KEY' in os.environ:
        raise StopRun('UNEXPECTED_RUNNER_CONTEXT')
    run_id, revision = os.environ.get('GITHUB_RUN_ID',''), os.environ.get('GITHUB_SHA','')
    if not re.fullmatch(r'[0-9]{1,20}', run_id) or not re.fullmatch(r'[0-9a-f]{40}',revision):
        raise StopRun('INVALID_RUN_IDENTITY')
    directory.mkdir(mode=0o700)
    plans = {}
    for case, (archive_bytes, suffix) in CASES.items():
        raw = os.environ.pop('LOTNEXO_E2E_' + suffix, '').encode()
        size, digest, archive_digest = EXPECTED_MANIFESTS[case]
        try:
            if not raw:
                raise StopRun('SECRET_MISSING')
            if len(raw) != size:
                raise StopRun('BYTE_SIZE_MISMATCH')
            if sha256(raw).hexdigest() != digest:
                raise StopRun('SHA256_MISMATCH')
            plan = json.loads(raw)
            if plan['project'] != PROJECT:
                raise StopRun('UNEXPECTED_PROJECT')
            storage.validate_plan(plan, storage.ArchiveSpec(archive_bytes, archive_digest),
                                  expect_input_fresh=True)
            if plan['read_until'] - time() < MINIMUM_READ_SECONDS:
                raise StopRun('INSUFFICIENT_URL_LIFETIME')
        except StopRun as error:
            print(f'{suffix} preflight failed: {error}', flush=True)
            raise
        except (ValueError, KeyError, TypeError):
            print(f'{suffix} preflight failed: invalid JSON or structure', flush=True)
            raise
        plans[case] = plan
    print('Both secret manifests passed preflight.', flush=True)
    for case, plan in plans.items():
        run_case(directory / case, case, plan, run_id, revision)
        print(f'{case}: verified and returned', flush=True)

def prepare(directory, signer):
    directory.mkdir(mode=0o700)
    for case in CASES:
        local = directory / case
        spec = fixture(local, case)
        scope = token_hex(12)
        storage.durable_report(local / 'scope.json', {'scope': scope, 'parts': len(storage.part_sizes(spec.size))})
        storage.stage_inputs(signer, scope, token_bytes(32), local / 'expected.zip', spec, local)


def collect(directory, signer, run_id, revision):
    storage.require_operator_directory(directory)
    confirmation = directory / 'verified-results.json'
    if confirmation.exists():
        stored = json.loads(confirmation.read_bytes())
        if any(row['run_id'] != run_id or row['revision'] != revision for row in stored):
            raise StopRun('VERIFIED_RUN_IDENTITY_MISMATCH')
        cleanup(directory, signer)
        return
    verified = []
    for case in CASES:
        local = directory / case
        storage.require_operator_directory(local)
        plan = json.loads((local / 'github-transfer.json').read_bytes())
        scope = plan['scope']
        if scope != json.loads((local / 'scope.json').read_bytes())['scope']:
            raise StopRun('DIAGNOSTIC_SCOPE_MISMATCH')
        source = local / 'expected.zip'
        spec = storage.ArchiveSpec(CASES[case][0], storage.checksum(source))
        key = storage.validate_plan(plan, spec, expect_input_fresh=False)
        result, _ = storage.receive_result(signer, scope, key, local, run_id, revision)
        report = receive_report(key, scope, result.read_bytes())
        expected = {'case':case, 'run_id':run_id, 'revision':revision, 'bytes':spec.size,
                    'sha256':spec.sha256, 'resumed_offset':storage.PART_BYTES, 'forced_interruptions':1}
        if any(report.get(k) != v for k, v in expected.items()):
            raise StopRun('INVALID_RETURNED_REPORT')
        verified.append(report)
    storage.durable_report(confirmation, verified)
    cleanup(directory, signer)
    for report in verified:
        print(json.dumps(report), flush=True)


def cleanup(directory, signer):
    for case, (size, _) in CASES.items():
        local = directory / case
        state = json.loads((local / 'scope.json').read_bytes())
        scope, parts = state['scope'], state['parts']
        if not storage.SCOPE.fullmatch(scope) or parts != len(storage.part_sizes(size)):
            raise StopRun('INVALID_CLEANUP_SCOPE')
        prefix = 'lot004/' + scope
        names = [f'in-{i:02d}' for i in range(parts)] + ['probe','out-00','receipt']
        for offset in range(0, len(names), 10):
            signer.admin('DELETE', signer.base + '/object/' + storage.BUCKET,
                         json={'prefixes':[f'{prefix}/{name}' for name in names[offset:offset+10]]})
        remaining = signer.admin('POST', signer.base + '/object/list/' + storage.BUCKET,
                                 json={'prefix':prefix, 'limit':100})
        if remaining != []:
            raise StopRun('DIAGNOSTIC_PREFIX_NOT_EMPTY')
        (local / 'github-transfer.json').unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('runner','prepare','collect'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--run-id')
    parser.add_argument('--revision')
    parser.add_argument('--legacy-key', action='store_true')
    args = parser.parse_args()
    try:
        if args.mode == 'runner':
            runner(args.directory)
            return
        signer = storage.Signer(PROJECT, os.environ.get('LOTNEXO_SUPABASE_KEY',''), legacy=args.legacy_key)
        if args.mode == 'prepare':
            prepare(args.directory, signer)
        elif re.fullmatch(r'[0-9]{1,20}', args.run_id or '') and re.fullmatch(r'[0-9a-f]{40}', args.revision or ''):
            collect(args.directory, signer, args.run_id, args.revision)
        else:
            raise StopRun('INVALID_RUN_IDENTITY')
    except Exception as error:
        # Exceptions from HTTP and JSON may embed credentials or complete URLs.
        print(f'Transport step failed ({type(error).__name__})', flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
