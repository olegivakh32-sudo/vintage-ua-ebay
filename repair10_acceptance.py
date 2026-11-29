"""Run the sealed R10 cohort through the one-use H10 financial guard."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import requests

from acceptance_stage import sha
from holdout10_acceptance import CAP, DOCUMENTS, DOCUMENTS_SHA, Holdout10Budget
from holdout10_acceptance import authorized_revision, execute, preflight
from multiview_acceptance import ARTIFACTS, ROOT, blind_inputs
from s1_acceptance import StopRun, durable_report
from terra_live_plan import STEPS, quote

STAGE = 'R10'
TAG = 'refs/tags/p094-lotnexo-r10-160'
WORKFLOW = '.github/workflows/lotnexo-r10-160.yml'
RESERVATION = 'LOTNEXO_R10_RESERVED'
ALGORITHM = '261910db16f63012e1f07a2830821d57d45bc4c5'
ALGORITHM_FILES_SHA = 'c41671dec5716f5cfc766e02c0000d2a7d45b65b08320ae2acefb0a396dd6df6'
PLAN = ARTIFACTS / 'lotnexo-repair10-plan.json'
ARCHIVE = ARTIFACTS / 'lotnexo-repair10-blind.zip'
BLIND_SHA = 'ab9a0da9a83b5df8574b72f2b96c1cf63a361efa1c528ca336b3e028ccbb5b0e'
REFERENCE_SHA = '8f2033c290ecd756998572146d883c435fcd718ed3f7c01228b6c46fc82fd367'
PHOTO_COUNTS = {f'R10-{i:02}': 2 for i in range(1, 11)}
CONTROLS = {'holdout10_acceptance.py', 'repair10_acceptance.py'}
BLIND_FILES = {ARCHIVE, PLAN, DOCUMENTS}
MINIMUM_CORRECT = 9
MINIMUM_REOPENED = 10


def read_frozen_plan():
    plan = json.loads(PLAN.read_bytes())
    expected = {'stage': STAGE, 'status': 'PREPARED_ONLY', 'algorithm_revision': ALGORITHM,
                'lots': list(PHOTO_COUNTS), 'photo_counts': PHOTO_COUNTS, 'blind_sha256': BLIND_SHA,
                'reference_sha256': REFERENCE_SHA, 'approved_documents_sha256': DOCUMENTS_SHA,
                'execution_cap_usd': str(CAP), 'authorization_tag': TAG.removeprefix('refs/tags/'),
                'minimum_correct': MINIMUM_CORRECT, 'minimum_reopened': MINIMUM_REOPENED,
                'publication_disabled': True, 'paid_approval_required': True}
    if any(plan.get(key) != value for key, value in expected.items()):
        raise StopRun('R10_PLAN_MISMATCH')
    if sha(ARCHIVE) != BLIND_SHA or sha(DOCUMENTS) != DOCUMENTS_SHA:
        raise StopRun('R10_BLIND_INPUT_CHANGED')

    limits = quote()['steps']
    for step in STEPS:
        sealed = plan['limits'][step]
        expected = {key: limits[step][key] for key in ('model', 'effort', 'max_base_input_tokens',
                    'max_output_tokens', 'max_tool_calls', 'reserve_per_request_usd')}
        if (any(sealed.get(key) != value for key, value in expected.items())
                or sealed.get('max_requests') != (2 if step == 'details' else len(PHOTO_COUNTS))):
            raise StopRun('R10_BUDGET_PROFILE_CHANGED')

    algorithm = plan['algorithm_files']
    controls = plan['control_files']
    manifest = json.dumps(algorithm, sort_keys=True, separators=(',', ':')).encode()
    if set(controls) != CONTROLS or sha256(manifest).hexdigest() != ALGORITHM_FILES_SHA:
        raise StopRun('R10_RUNTIME_MANIFEST_MISMATCH')
    return plan


def verify_runtime_isolation(plan):
    paths = {ROOT / name for name in plan['algorithm_files'] | plan['control_files']}
    files = {file for file in ROOT.rglob('*') if file.is_file() or file.is_symlink()}
    if files != paths | BLIND_FILES or any(file.is_symlink() for file in files):
        raise StopRun('R10_BLIND_ISOLATION_FAILED')


def sealed_plan(*, isolated=False):
    plan = read_frozen_plan()
    if any((ROOT / name).resolve() != ROOT / name or sha(ROOT / name) != digest
           for name, digest in (plan['algorithm_files'] | plan['control_files']).items()):
        raise StopRun('R10_RUNTIME_CHANGED')
    if isolated:
        verify_runtime_isolation(plan)
    return plan


class Repair10Budget(Holdout10Budget):
    cohort = PHOTO_COUNTS
    stage_name = STAGE
    blind_sha = BLIND_SHA
    reference_sha = REFERENCE_SHA


def binding(revision):
    return {'revision': revision, 'recognition_revision': ALGORITHM, 'blind_sha256': BLIND_SHA,
            'plan_sha256': sha(PLAN), 'budget_usd': str(CAP), 'github_run_id': os.environ.get('GITHUB_RUN_ID'),
            'publication_disabled': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--preflight', type=Path)
    modes.add_argument('--execute', type=Path)
    modes.add_argument('--validate-isolated', action='store_true')
    args = parser.parse_args()
    live = args.preflight or args.execute
    try:
        plan = sealed_plan(isolated=bool(live or args.validate_isolated))
        with TemporaryDirectory(prefix='lotnexo-r10-photos-') as folder:
            lots = blind_inputs(ARCHIVE, plan, Path(folder))
            if not live:
                print(json.dumps({'stage': STAGE, 'lots': len(lots), 'photos': sum(map(len, lots.values())),
                                  'algorithm_revision': ALGORITHM, 'cap_usd': str(CAP), 'paid_requests': 0}))
                return 0
            revision, secret = authorized_revision(bool(args.execute), tag=TAG, workflow=WORKFLOW,
                                                   reservation=RESERVATION, stage=STAGE)
            if args.preflight:
                preflight(secret, args.preflight, revision, receipt_fields=binding, stage=STAGE)
            else:
                execute(secret, args.execute, revision, lots, receipt_fields=binding,
                        budget_type=Repair10Budget, stage=STAGE)
    except (StopRun, OSError, ValueError, TypeError, KeyError, BadZipFile, requests.RequestException) as error:
        reason = str(error) if isinstance(error, StopRun) else type(error).__name__
        if live:
            durable_report(live.parent / 'stop.json', {'stage': STAGE, 'reason': reason})
        print(json.dumps({'stage': STAGE, 'stop': reason}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
