"""One signed P109 analysis through the private P095 transport."""

import argparse
from base64 import b64decode, b64encode
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from secrets import token_bytes, token_hex
import subprocess
from time import time

import lotnexo_managed_transport as transport
from analysis_admission import verify_grant
from owner_photo_trial import verified_inputs
from owner_photo_trial_live import evidence_archive
from p109_count_worker import ARCHIVE_HASH, BYTES, check_input
from p109_economy import CAP, execute_private, require_rate_check, verified_lineage, COUNT_RECEIPT_SHA256
from hashlib import sha256
from s1_acceptance import StopRun

TAG = 'lotnexo-p109-real-v1'
REF = 'refs/tags/' + TAG
WORKFLOW = '.github/workflows/lotnexo-p109-real.yml'
JOB = '4fd11ee4-7927-4c7d-b187-b57d814bea39'
PROFILE = 'P109_REAL_V1'
REQUIRED = {'profile', 'grant', 'signature', 'lineage', 'receipt', 'rates'}


def authorization(envelope, public, revision):
    if set(envelope) != REQUIRED or envelope['profile'] != PROFILE:
        raise StopRun('P109_REAL_MANIFEST_INVALID')
    grant = b64decode(envelope['grant'], validate=True)
    signature = b64decode(envelope['signature'], validate=True)
    receipt = b64decode(envelope['receipt'], validate=True)
    now = datetime.now(timezone.utc)
    _, approved = verify_grant(grant, signature, public, lot='LOT-004',
                               archive_sha256=ARCHIVE_HASH, revision=revision, now=now)
    if approved != CAP or sha256(receipt).hexdigest() != COUNT_RECEIPT_SHA256:
        raise StopRun('P109_REAL_AUTHORIZATION_MISMATCH')
    require_rate_check(envelope['rates'], now)
    return grant, signature, receipt


def worker(project, directory):
    revision, run = os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID']
    if (os.environ.get('GITHUB_REPOSITORY') != transport.REPO or os.environ.get('GITHUB_REF') != REF
            or os.environ.get('GITHUB_WORKFLOW_REF') != transport.REPO + '/' + WORKFLOW + '@' + REF
            or os.environ.get('GITHUB_WORKFLOW_SHA') != revision or os.environ.get('GITHUB_EVENT_NAME') != 'push'
            or os.environ.get('GITHUB_RUN_ATTEMPT') != '1' or not transport.SHA.fullmatch(revision)
            or not transport.RUN_ID.fullmatch(run) or 'LOTNEXO_SUPABASE_KEY' in os.environ):
        raise StopRun('P109_REAL_CONTEXT_INVALID')
    endpoint = f'https://{project}.supabase.co/functions/v1/lotnexo-p109-real'
    data = transport.read_json('POST', endpoint, headers={
        'Authorization': 'Bearer ' + transport.oidc_token(), 'X-LOTNEXO-Job': JOB})
    if data.get('sha256') != ARCHIVE_HASH or data.get('bytes') != BYTES:
        raise StopRun('P109_REAL_INPUT_MISMATCH')
    spec = transport.ArchiveSpec(BYTES, ARCHIVE_HASH)
    plan = data['plan']
    key = transport.storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['project'] != project or transport.transfer_expiry(plan) - time() < 300:
        raise StopRun('P109_REAL_PLAN_INVALID')
    transport.private_directory(directory)
    archive = directory / 'input.zip'
    work = directory / 'execution'
    try:
        public = bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY'])
        envelope = data['grant']
        grant, signature, receipt = authorization(envelope, public, revision)
        transport.storage.fetch_input(plan, spec, archive)
        seal, _ = verified_inputs(archive)
        check_input(seal)
        if envelope['lineage']['candidate'] != seal:
            raise StopRun('P109_REAL_LINEAGE_MISMATCH')
        execute_private(work, archive, seal, envelope['lineage'], revision, public,
                        os.environ['P094_PILOT_OPENAI_API_KEY'], grant, signature, envelope['rates'], receipt)
        bundle = (work / 'analysis-evidence.zip').read_bytes()
    except Exception as error:
        failure = {'reason': str(error) if isinstance(error, StopRun) else type(error).__name__}
        for name in ('attempt.json', 'reservation.json'):
            path = work / name
            if path.is_file():
                failure[name.removesuffix('.json')] = transport.load(path)
        transport.durable_report(directory / 'stop.json', failure)
        bundle = evidence_archive(directory)
        raise
    finally:
        archive.unlink(missing_ok=True)
        if 'bundle' in locals():
            encrypted = directory / 'result.enc'
            transport.encrypt_analysis_result(encrypted, bundle, key, JOB, run, revision)
            transport.storage.deliver_result(plan, spec, encrypted, run, revision)


def stage(operator, directory, archive, source, mapping, revision, grant, signature, receipt, rates):
    if subprocess.check_output(['git', 'ls-remote', 'origin', REF], text=True).strip() or operator.row(JOB):
        raise StopRun('P109_REAL_ALREADY_STAGED_OR_STARTED')
    seal, lineage = verified_lineage(archive, source, transport.load(mapping))
    check_input(seal)
    if archive.stat().st_size != BYTES or not transport.SHA.fullmatch(revision):
        raise StopRun('P109_REAL_STAGE_INVALID')
    envelope = {'profile': PROFILE, 'lineage': lineage, 'rates': transport.load(rates)}
    for name, path in (('grant', grant), ('signature', signature), ('receipt', receipt)):
        envelope[name] = b64encode(path.read_bytes()).decode('ascii')
    authorization(envelope, bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY']), revision)
    directory.mkdir(mode=0o700, exist_ok=False)
    transport.private_directory(directory)
    transport.save(directory / 'job.json', {
        'id': JOB, 'scope': token_hex(12), 'key': token_bytes(32).hex(), 'revision': revision,
        'bytes': BYTES, 'sha256': ARCHIVE_HASH, 'grant': envelope,
    })
    transport.stage(operator, directory, archive, revision, grant=envelope)
    print(f'Staged privately. Create {REF} at {revision} once, within 10 minutes.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('worker', 'stage', 'collect'))
    parser.add_argument('directory', type=Path)
    for name in ('archive', 'source', 'mapping', 'grant', 'signature', 'receipt', 'rates'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--import-case')
    args = parser.parse_args()
    transport.configure_storage()
    project = transport.validated_project(os.environ['LOTNEXO_PROJECT'])
    if args.mode == 'worker':
        worker(project, args.directory)
        return
    operator = transport.Operator(project)
    if args.mode == 'stage':
        fields = (args.archive, args.source, args.mapping, args.revision, args.grant,
                  args.signature, args.receipt, args.rates)
        if not all(fields):
            parser.error('stage requires all private inputs and the protected revision')
        stage(operator, args.directory, *fields)
        return
    state = transport.load(args.directory / 'job.json')
    row = operator.row(JOB)
    if state['id'] != JOB or not row or not transport.RUN_ID.fullmatch(row.get('run_id') or ''):
        raise StopRun('P109_REAL_RUN_NOT_CLAIMED')
    run = json.loads(subprocess.check_output(
        ['gh', 'api', f"repos/{transport.REPO}/actions/runs/{row['run_id']}"], timeout=20))
    if (run['path'] != WORKFLOW or run['head_sha'] != state['revision'] or run['event'] != 'push'
            or run['run_attempt'] != 1 or run['status'] != 'completed'):
        raise StopRun('P109_REAL_RUN_NOT_VERIFIED')
    transport.collect(operator, args.directory, analysis=True)
    if args.import_case:
        if run['conclusion'] != 'success':
            raise StopRun('P109_REAL_IMPORT_BLOCKED_BY_RUN')
        import sys
        subprocess.run([sys.executable, str(Path(__file__).with_name('p108_render.py')),
                        '--economy', '--ingest', args.import_case,
                        str(args.directory / 'result/analysis-evidence.zip'), '--free-research'], check=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error, StopRun) else type(error).__name__) from None
