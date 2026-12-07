"""Fixed-input free token count and private P095 receipt. No generation route."""

import argparse
import json
import os
from pathlib import Path
from secrets import token_bytes, token_hex
import subprocess
from tempfile import TemporaryDirectory
from time import time
from zipfile import ZipFile

import requests

import lotnexo_managed_transport as transport
from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT, TERRA, cost, payload_for
from decimal import Decimal
from s1_acceptance import COUNT_FIELDS, StopRun

TAG = 'lotnexo-p109-count-v1'
REF = 'refs/tags/' + TAG
WORKFLOW = '.github/workflows/lotnexo-p109-count.yml'
JOB = '303e5ea6-865d-40d6-bb8a-c8806a329ceb'
ARCHIVE_HASH = 'd4f3a4fb7e88b77845ea0b943e2f016f1494db420e13fccffd6adb1e886007b7'
BYTES = 24259733
COUNT_URL = 'https://api.openai.com/v1/responses/input_tokens'
INPUT_LIMIT = 12000
CAP = Decimal('0.10')
MAXIMUM = cost(TERRA, INPUT_LIMIT, OUTPUT_LIMIT, 0)


def check_input(seal):
    if seal['lot'] != 'LOT-004' or seal['archive_sha256'] != ARCHIVE_HASH or len(seal['photo_sha256']) != 11:
        raise StopRun('P109_COUNT_INPUT_MISMATCH')


def count_receipt(payload, secret, *, send=requests.post):
    if not secret:
        raise StopRun('P109_COUNT_CREDENTIAL_UNAVAILABLE')
    if payload.get('model') != TERRA or any(key in payload for key in ('tools', 'tool_choice')):
        raise StopRun('P109_COUNT_PAYLOAD_INVALID')
    wire = {key: payload[key] for key in COUNT_FIELDS if key in payload}
    with send(COUNT_URL, headers={'Authorization': 'Bearer ' + secret}, json=wire,
              timeout=(5, 60), allow_redirects=False) as response:
        if response.status_code != 200:
            raise StopRun(f'P109_COUNT_HTTP_{response.status_code}')
        number = response.json().get('input_tokens')
    if type(number) is not int or not 0 < number <= 2_000_000:
        raise StopRun('P109_COUNT_INVALID')
    fits = number <= INPUT_LIMIT
    return {'status': 'COUNTED_WITHOUT_GENERATION', 'model': TERRA, 'input_tokens': number,
            'photo_limit': INPUT_LIMIT, 'output_limit': OUTPUT_LIMIT, 'fits': fits,
            'max_quote_usd': str(cost(TERRA, number, OUTPUT_LIMIT, 0)) if fits else None,
            'profile_ceiling_usd': str(MAXIMUM), 'hard_cap_usd': str(CAP),
            'paid_requests': 0, 'budget_reserved': False}


def worker(project, directory):
    revision = os.environ['GITHUB_SHA']
    run = os.environ['GITHUB_RUN_ID']
    if (os.environ.get('GITHUB_REPOSITORY') != transport.REPO or os.environ.get('GITHUB_REF') != REF
            or os.environ.get('GITHUB_WORKFLOW_REF') != transport.REPO + '/' + WORKFLOW + '@' + REF
            or os.environ.get('GITHUB_WORKFLOW_SHA') != revision or os.environ.get('GITHUB_EVENT_NAME') != 'push'
            or os.environ.get('GITHUB_RUN_ATTEMPT') != '1' or not transport.SHA.fullmatch(revision)
            or not transport.RUN_ID.fullmatch(run) or 'LOTNEXO_SUPABASE_KEY' in os.environ):
        raise StopRun('P109_COUNT_CONTEXT_INVALID')
    endpoint = f'https://{project}.supabase.co/functions/v1/lotnexo-p109-count'
    data = transport.read_json('POST', endpoint, headers={
        'Authorization': 'Bearer ' + transport.oidc_token(), 'X-LOTNEXO-Job': JOB})
    if data.get('sha256') != ARCHIVE_HASH or data.get('bytes') != BYTES or 'grant' in data:
        raise StopRun('P109_COUNT_MANIFEST_INVALID')
    spec = transport.ArchiveSpec(BYTES, ARCHIVE_HASH)
    plan = data['plan']
    key = transport.storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['project'] != project or transport.transfer_expiry(plan) - time() < 300:
        raise StopRun('P109_COUNT_PLAN_INVALID')
    transport.private_directory(directory)
    archive = directory / 'input.zip'
    try:
        transport.storage.fetch_input(plan, spec, archive)
        with TemporaryDirectory(dir=directory) as temporary:
            seal, photos = verified_inputs(archive, Path(temporary))
            check_input(seal)
            receipt = count_receipt(payload_for(photos), os.environ['P094_PILOT_OPENAI_API_KEY'])
        transport.durable_report(directory / 'count.json', receipt | {'seal': seal, 'run_id': run, 'revision': revision})
    except Exception as error:
        transport.durable_report(directory / 'count.json', {'status': 'COUNT_FAILED',
                                 'reason': str(error) if isinstance(error, StopRun) else type(error).__name__,
                                 'paid_requests': 0, 'budget_reserved': False})
        raise
    finally:
        archive.unlink(missing_ok=True)
        bundle = directory / 'receipt.zip'
        with ZipFile(bundle, 'w') as output:
            output.write(directory / 'count.json', 'count.json')
        encrypted = directory / 'count.enc'
        transport.encrypt_analysis_result(encrypted, bundle.read_bytes(), key, JOB, run, revision)
        transport.storage.deliver_result(plan, spec, encrypted, run, revision)


def stage(operator, directory, archive, revision):
    if subprocess.check_output(['git', 'ls-remote', 'origin', REF], text=True).strip():
        raise StopRun('P109_COUNT_TAG_ALREADY_EXISTS')
    seal, _ = verified_inputs(archive)
    check_input(seal)
    if archive.stat().st_size != BYTES or not transport.SHA.fullmatch(revision):
        raise StopRun('P109_COUNT_STAGE_INVALID')
    if operator.row(JOB):
        raise StopRun('P109_COUNT_JOB_ALREADY_EXISTS')
    directory.mkdir(mode=0o700, exist_ok=False)
    transport.private_directory(directory)
    transport.save(directory / 'job.json', {
        'id': JOB, 'scope': token_hex(12), 'key': token_bytes(32).hex(), 'revision': revision,
        'bytes': BYTES, 'sha256': ARCHIVE_HASH,
    })
    transport.stage(operator, directory, archive, revision)
    print(f'Staged privately. Create {REF} at {revision} once, within 10 minutes.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('worker', 'stage', 'collect'))
    parser.add_argument('directory', type=Path)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--revision')
    args = parser.parse_args()
    transport.configure_storage()
    project = transport.validated_project(os.environ['LOTNEXO_PROJECT'])
    if args.mode == 'worker':
        worker(project, args.directory)
        return
    operator = transport.Operator(project)
    if args.mode == 'stage':
        if not args.archive or not args.revision:
            parser.error('stage requires the archive and reviewed revision')
        stage(operator, args.directory, args.archive, args.revision)
        return
    transport.collect(operator, args.directory, analysis=True)
    with ZipFile(args.directory / 'result/analysis-evidence.zip') as receipt:
        result = json.loads(receipt.read('count.json'))
    if result['status'] == 'COUNTED_WITHOUT_GENERATION':
        check_input(result['seal'])
        state = transport.load(args.directory / 'job.json')
        row = operator.row(JOB)
        if result['revision'] != state['revision'] or result['run_id'] != row['run_id']:
            raise StopRun('P109_COUNT_RECEIPT_MISMATCH')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error, StopRun) else type(error).__name__) from None
