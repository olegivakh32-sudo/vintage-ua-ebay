"""Single-run GitHub OIDC transport for the three signed P114 economy requests."""
import argparse
from base64 import b64decode, b64encode
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
from secrets import token_bytes, token_hex
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import time
from zipfile import ZipFile

from analysis_admission import verify_grant
import lotnexo_managed_transport as t
from p109_economy import verified_lineage
from p114_batch_count_worker import ARCHIVE_HASH, BYTES, INPUTS
from p114_batch_real import approved_plan, grant_id, payload_checked, run_ready, scope_for
from s1_acceptance import StopRun

TAG = 'lotnexo-p114-batch-real-v2'
REF = 'refs/tags/' + TAG
WORKFLOW = '.github/workflows/lotnexo-p114-batch-real.yml'
JOB = 'ffdd5b6b-8f39-4856-8158-af7ee4f07567'
PROFILE = 'P114_BATCH_REAL_V2'


def authorization(envelope, revision, receipt, public):
    if set(envelope) != {'profile', 'receipt', 'rates', 'lots'} or envelope['profile'] != PROFILE:
        raise StopRun('P114_INVALID_ENVELOPE')
    plan = approved_plan(receipt, envelope['rates'])
    if set(envelope['lots']) != set(INPUTS):
        raise StopRun('P114_INVALID_LOT_SET')
    ready = []
    for row in plan['lots']:
        lot = row['lot']
        entry = envelope['lots'][lot]
        grant = b64decode(entry['grant'], validate=True)
        signature = b64decode(entry['signature'], validate=True)
        scope = scope_for(row, revision)
        identifier, maximum = verify_grant(grant, signature, public, **scope, now=datetime.now(timezone.utc))
        if identifier != grant_id(row) or maximum != Decimal(row['maximum_usd']):
            raise StopRun('P114_GRANT_MISMATCH')
        lineage = entry['lineage']
        if lineage['candidate'] != row['seal'] or lineage['source']['lot'] != lot:
            raise StopRun('P114_LINEAGE_MISMATCH')
        ready.append((row, None, None, lineage, scope, grant, signature, maximum))
    return ready


def worker(project, directory):
    revision, run = os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID']
    expected = {'GITHUB_REPOSITORY': t.REPO, 'GITHUB_REF': REF, 'GITHUB_WORKFLOW_REF': t.REPO+'/'+WORKFLOW+'@'+REF,
                'GITHUB_WORKFLOW_SHA': revision, 'GITHUB_EVENT_NAME': 'push', 'GITHUB_RUN_ATTEMPT': '1'}
    if (any(os.environ.get(k) != v for k, v in expected.items()) or not t.SHA.fullmatch(revision)
            or not t.RUN_ID.fullmatch(run) or 'LOTNEXO_SUPABASE_KEY' in os.environ):
        raise StopRun('P114_INVALID_CONTEXT')
    secret = os.environ['P094_PILOT_OPENAI_API_KEY']
    public = bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY'])
    if not secret or len(public) != 32:
        raise StopRun('P114_CREDENTIALS_UNAVAILABLE')
    endpoint = f'https://{project}.supabase.co/functions/v1/lotnexo-p114-batch-real-v2'
    data = t.read_json('POST', endpoint, headers={'Authorization': 'Bearer '+t.oidc_token(), 'X-LOTNEXO-Job': JOB})
    if data.get('sha256') != ARCHIVE_HASH or data.get('bytes') != BYTES:
        raise StopRun('P114_BATCH_MISMATCH')
    spec = t.ArchiveSpec(BYTES, ARCHIVE_HASH)
    plan = data['plan']
    key = t.storage.validate_plan(plan, spec, expect_input_fresh=True)
    if plan['project'] != project or t.transfer_expiry(plan)-time() < 300:
        raise StopRun('P114_PLAN_EXPIRED')
    t.private_directory(directory)
    envelope = data['grant']
    run_stage(directory, envelope, revision, public, secret, plan, spec, key, run)


def run_stage(directory, envelope, revision, public, secret, plan, spec, key, run):
    bundle = directory/'return.zip'
    try:
        with TemporaryDirectory(dir=directory) as scratch:
            scratch = Path(scratch)
            receipt = scratch/'receipt.zip'
            receipt.write_bytes(b64decode(envelope['receipt'], validate=True))
            ready = authorization(envelope, revision, receipt, public)
            archive = scratch/'input.zip'
            t.storage.fetch_input(plan, spec, archive)
            with ZipFile(archive) as zip_input:
                if zip_input.namelist() != [lot+'.zip' for lot in INPUTS]:
                    raise StopRun('P114_INVALID_BATCH_MEMBERS')
                checked = []
                for row, case, _, lineage, scope, grant, signature, maximum in ready:
                    candidate = scratch/(row['lot']+'.zip')
                    candidate.write_bytes(zip_input.read(candidate.name))
                    with TemporaryDirectory(dir=scratch) as photos:
                        payload_checked(candidate, Path(photos), row)
                    checked.append((row, case, candidate, lineage, scope, grant, signature, maximum))
            run_ready(checked, directory, revision, public, secret, envelope['rates'])
    except Exception as error:
        t.durable_report(directory/'stop.json', {'reason': str(error) if isinstance(error, StopRun) else type(error).__name__})
        raise
    finally:
        with ZipFile(bundle, 'w') as output:
            paths = [*directory.glob('*.json'), *directory.glob('LOT-*/attempt.json'),
                     *directory.glob('LOT-*/analysis-evidence.zip')]
            for path in sorted(paths):
                output.write(path, path.relative_to(directory).as_posix())
        encrypted = directory/'result.enc'
        t.encrypt_analysis_result(encrypted, bundle.read_bytes(), key, JOB, run, revision)
        t.storage.deliver_result(plan, spec, encrypted, run, revision)


def stage(operator, args):
    revision = args.revision
    if (not t.SHA.fullmatch(revision) or subprocess.check_output(['git','ls-remote','origin',REF], text=True).strip()
            or operator.row(JOB) or not t.ArchiveSpec(BYTES,ARCHIVE_HASH).matches(args.archive)):
        raise StopRun('P114_STAGE_NOT_PERMITTED')
    indexed = {}
    for f in args.cases.glob('*/case.json'):
        data = t.load(f)
        if data['lot'] in indexed:
            raise StopRun('P114_DUPLICATE_CASE')
        indexed[data['lot']] = (f.parent, data)
    envelope = {'profile': PROFILE, 'receipt': b64encode(args.receipt.read_bytes()).decode(),
                'rates': t.load(args.rates), 'lots': {}}
    case_map = {}
    for lot in INPUTS:
        directory = args.packages/lot
        case, meta = indexed[lot]
        _, lineage = verified_lineage(directory/'candidate.zip', case/'originals.zip', t.load(directory/'lineage-map.json'))
        original = lineage['source']
        if (original['lot'] != lot or original['archive_sha256'] != meta['archive_sha256']
                or original['photo_sha256'] != meta['photo_sha256']
                or len(set(meta['photo_sha256'])) != len(meta['photo_sha256'])):
            raise StopRun('P114_CASE_MISMATCH')
        envelope['lots'][lot] = {'lineage': lineage} | {
            key: b64encode((args.signed/(lot+suffix)).read_bytes()).decode()
            for key,suffix in (('grant','.grant.json'),('signature','.grant.json.sig'))}
        case_map[lot] = case.name
    authorization(envelope, revision, args.receipt, bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY']))
    args.directory.mkdir(mode=0o700, exist_ok=False)
    t.save(args.directory/'job.json', {'id':JOB,'scope':token_hex(12),'key':token_bytes(32).hex(),
                                       'revision':revision,'bytes':BYTES,'sha256':ARCHIVE_HASH,'grant':envelope})
    t.save(args.directory/'cases.json', case_map)
    t.stage(operator,args.directory,args.archive,revision,grant=envelope)


def collect(operator, directory, import_results):
    state = t.load(directory/'job.json')
    row = operator.row(JOB)
    if not row or not t.RUN_ID.fullmatch(row['run_id'] or ''):
        raise StopRun('P114_RUN_NOT_CLAIMED')
    run = json.loads(subprocess.check_output(['gh','api',f"repos/{t.REPO}/actions/runs/{row['run_id']}"], timeout=20))
    if (run['path'] != WORKFLOW or run['head_sha'] != state['revision'] or run['head_branch'] != TAG
            or run['event'] != 'push' or run['run_attempt'] != 1 or run['status'] != 'completed'):
        raise StopRun('P114_RUN_MISMATCH')
    t.collect(operator,directory,analysis=True)
    if not import_results:
        return
    if run['conclusion'] != 'success':
        raise StopRun('P114_IMPORT_REQUIRES_SUCCESS')
    case_map = t.load(directory/'cases.json')
    with ZipFile(directory/'result'/'analysis-evidence.zip') as bundle:
        with TemporaryDirectory(dir=directory) as temp:
            for lot in INPUTS:
                path = Path(temp)/(lot+'.zip')
                path.write_bytes(bundle.read(lot+'/analysis-evidence.zip'))
                subprocess.run([sys.executable, str(Path(__file__).with_name('p108_render.py')),
                                '--economy','--ingest',case_map[lot],str(path),'--free-research'],check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('worker','stage','collect'))
    parser.add_argument('directory',type=Path)
    for key in ('archive','packages','cases','signed','rates','receipt'):
        parser.add_argument('--'+key,type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--import-results',action='store_true')
    args=parser.parse_args()
    os.umask(0o077)
    t.configure_storage()
    project=t.validated_project(os.environ['LOTNEXO_PROJECT'])
    if args.mode=='worker':
        worker(project,args.directory)
    elif args.mode=='stage':
        if not all((args.archive,args.packages,args.cases,args.signed,args.rates,args.receipt,args.revision)):
            parser.error('Private staging inputs required')
        stage(t.Operator(project),args)
    else:
        collect(t.Operator(project),args.directory,args.import_results)


if __name__=='__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error,StopRun) else type(error).__name__) from None
