"""P114 sealed three-lot count-only worker and private transport operator."""
import argparse
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_bytes, token_hex
import subprocess
from tempfile import TemporaryDirectory
from time import time
from zipfile import ZipFile

import lotnexo_managed_transport as transport
from owner_photo_trial import verified_inputs
from p109_count_worker import count_receipt
from p109_economy import OUTPUT_LIMIT, TERRA, cost, payload_for
from p114_economy_prep import INPUT_TARGET
from s1_acceptance import COUNT_FIELDS, StopRun

TAG = 'lotnexo-p114-batch-count-v1'
REF = 'refs/tags/' + TAG
WORKFLOW = '.github/workflows/lotnexo-p114-batch-count.yml'
JOB = 'ae2e8931-19a1-42ac-80d1-b0ef49cf4e62'
ARCHIVE_HASH = '2a081d5e18bcc42e232e5497b194afd67a6d29ec1c653bcb44da5103054c03dd'
BYTES = 10765441
INPUTS = {
    'LOT-001': (
        'd4823037f6a2c877c4273c6625137fdb4b8f9ed8c2305d1d238715a224de86d7',
        '765d7611f9d35f9e8836556790a1dd61252292b0118385f32af38ff8e3b0b166', 3671040),
    'LOT-002': (
        '709d58b59ee4bf9bcef4b96b0fb40e395ad4b1550d3367dbaca93f1d57763b42',
        'bc618ca78df77dc132779fcd172796008eb58f981182ea5a5cf3ace26640bc16', 4400001),
    'LOT-003': (
        '031a9db02e0a2846674b7494c3b2a6c6a9b4a3d5ecb4630673adb81564197f80',
        '0c42746bdb8165290542047fe5506b3bf64f796605356054515dfd6f216006ad', 2694084),
}


def count_batch(archive, secret):
    rows = []
    with ZipFile(archive) as batch, TemporaryDirectory() as work:
        if batch.namelist() != [lot + '.zip' for lot in INPUTS]:
            raise StopRun('P114_BATCH_MEMBERS_INVALID')
        for lot, (archive_hash, request_hash, size) in INPUTS.items():
            name = lot + '.zip'
            if batch.getinfo(name).file_size != size:
                raise StopRun('P114_BATCH_SIZE_MISMATCH')
            data = batch.read(name)
            if sha256(data).hexdigest() != archive_hash:
                raise StopRun('P114_BATCH_HASH_MISMATCH')
            path = Path(work) / name
            path.write_bytes(data)
            with TemporaryDirectory(dir=work) as extracted:
                seal, photos = verified_inputs(path, Path(extracted))
                if seal['lot'] != lot or len(photos) != 8:
                    raise StopRun('P114_BATCH_LOT_MISMATCH')
                payload = payload_for(photos)
                wire = {key: payload[key] for key in COUNT_FIELDS if key in payload}
                if sha256(json.dumps(wire, sort_keys=True, separators=(',', ':')).encode()).hexdigest() != request_hash:
                    raise StopRun('P114_BATCH_REQUEST_MISMATCH')
                tokens = count_receipt(payload, secret)['input_tokens']
            rows.append({'lot': lot, 'seal': seal, 'count_payload_sha256': request_hash, 'input_tokens': tokens})
    return {'status': 'COUNTED_WITHOUT_GENERATION', 'lots': rows, 'paid_requests': 0, 'budget_reserved': False}


def quote(result, revision, run_id, rates, *, as_of=None):
    from datetime import datetime, timezone
    from p109_economy import require_rate_check

    require_rate_check(rates, as_of or datetime.now(timezone.utc))
    rows = result['lots']
    if (result['status'] != 'COUNTED_WITHOUT_GENERATION' or result['revision'] != revision
            or result['run_id'] != run_id or result['paid_requests'] != 0 or result['budget_reserved'] is not False
            or [row['lot'] for row in rows] != list(INPUTS)):
        raise StopRun('P114_BATCH_RECEIPT_MISMATCH')
    for row in rows:
        archive_hash, request_hash, _ = INPUTS[row['lot']]
        tokens = row['input_tokens']
        if (row['seal']['lot'] != row['lot'] or row['seal']['archive_sha256'] != archive_hash
                or row['count_payload_sha256'] != request_hash or type(tokens) is not int or tokens < 1):
            raise StopRun('P114_BATCH_RECEIPT_MISMATCH')
        row['status'] = 'COUNTED_FITS' if tokens <= INPUT_TARGET else 'COUNTED_OVER_LIMIT'
        row['maximum_usd'] = str(cost(TERRA, tokens, OUTPUT_LIMIT, 0))
    fits = all(row['status'] == 'COUNTED_FITS' for row in rows)
    result['exact_batch_maximum_usd'] = (str(sum((Decimal(row['maximum_usd']) for row in rows), Decimal(0)))
                                         if fits else None)
    return result


def worker(project, directory):
    revision = os.environ['GITHUB_SHA']
    run = os.environ['GITHUB_RUN_ID']
    if (os.environ.get('GITHUB_REPOSITORY') != transport.REPO or os.environ.get('GITHUB_REF') != REF
            or os.environ.get('GITHUB_WORKFLOW_REF') != transport.REPO + '/' + WORKFLOW + '@' + REF
            or os.environ.get('GITHUB_WORKFLOW_SHA') != revision or os.environ.get('GITHUB_EVENT_NAME') != 'push'
            or os.environ.get('GITHUB_RUN_ATTEMPT') != '1' or not transport.SHA.fullmatch(revision)
            or not transport.RUN_ID.fullmatch(run) or 'LOTNEXO_SUPABASE_KEY' in os.environ):
        raise StopRun('P114_COUNT_CONTEXT_INVALID')
    endpoint = f'https://{project}.supabase.co/functions/v1/lotnexo-p114-batch-count'
    data = transport.read_json('POST', endpoint, headers={
        'Authorization': 'Bearer ' + transport.oidc_token(), 'X-LOTNEXO-Job': JOB})
    if data.get('sha256') != ARCHIVE_HASH or data.get('bytes') != BYTES or 'grant' in data:
        raise StopRun('P114_COUNT_MANIFEST_INVALID')
    spec = transport.ArchiveSpec(BYTES, ARCHIVE_HASH)
    plan = data['plan']
    key = transport.storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['project'] != project or transport.transfer_expiry(plan) - time() < 300:
        raise StopRun('P114_COUNT_PLAN_INVALID')
    transport.private_directory(directory)
    archive = directory / 'input.zip'
    try:
        transport.storage.fetch_input(plan, spec, archive)
        result = count_batch(archive, os.environ['P094_PILOT_OPENAI_API_KEY'])
        transport.durable_report(directory / 'count.json', result | {'run_id': run, 'revision': revision})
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
        raise StopRun('P114_COUNT_TAG_ALREADY_EXISTS')
    if archive.stat().st_size != BYTES or transport.checksum(archive) != ARCHIVE_HASH or not transport.SHA.fullmatch(revision):
        raise StopRun('P114_COUNT_STAGE_INVALID')
    if operator.row(JOB):
        raise StopRun('P114_COUNT_JOB_ALREADY_EXISTS')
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
    parser.add_argument('--rate-check', type=Path)
    parser.add_argument('--prepare-signing', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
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
    with ZipFile(args.directory / 'result/analysis-evidence.zip') as bundle:
        result = json.loads(bundle.read('count.json'))
    state = transport.load(args.directory / 'job.json')
    row = operator.row(JOB)
    if result.get('status') == 'COUNTED_WITHOUT_GENERATION':
        if not args.rate_check:
            if args.prepare_signing:
                parser.error('signing requires a current reviewed rate record')
        else:
            result = quote(result, state['revision'], row['run_id'], json.loads(args.rate_check.read_bytes()))
            if args.prepare_signing:
                from p114_quality_batch import prepare_signing

                prepare_signing(result, args.prepare_signing)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error, StopRun) else type(error).__name__) from None
