"""Validate and run only the protected, once-reserved H10 cohort."""
import argparse
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import requests

from acceptance_stage import sha
from ebay_sandbox_probe import production_taxonomy, production_taxonomy_token
from multiview_acceptance import ARTIFACTS, blind_inputs
from s1_acceptance import RATES_EXPIRE, StopRun, durable_report, run_lots
from terra_live_plan import REPOSITORY, RATES, Live6Budget, STEPS, quote, taxonomy_ready, unmetered_access


ROOT = Path(__file__).resolve().parent
ARCHIVE = ARTIFACTS / 'lotnexo-holdout10-blind.zip'
PLAN = ARTIFACTS / 'lotnexo-holdout10-plan.json'
REFERENCE = ARTIFACTS / 'lotnexo-holdout10-reference.json'
DOCUMENTS = ARTIFACTS / 'lotnexo-live6-approved-primary-text.json'
DOCUMENTS_SHA = '9783d5b26a351205e9178359bf511af21ff453fee70870a24460b4c58dc090db'
BLIND_SHA = 'ab62e95ed1f482b789a4a84beb87a3614c6940a94a97b05d317cc2e20e893de0'
REFERENCE_SHA = 'd13cab04ada116c2309efcf3b50ce6d1bc0c12a6d90358b6f7c0b0df00cf3259'
CAP = Decimal('1.60')
TAG = 'refs/tags/p094-lotnexo-h10-160'
WORKFLOW = '.github/workflows/lotnexo-h10-160.yml'
STAGE = 'HOLDOUT10'
PHOTO_COUNTS = {f'H10-{i:02}': 2 if i in {2, 6} else 1 for i in range(1, 11)}


def sealed_plan(*, isolated=False, verify_runtime=True):
    plan = json.loads(PLAN.read_bytes())
    if (plan.get('stage') != STAGE or plan.get('status') != 'APPROVED_GUARDED' or plan.get('lots') != list(PHOTO_COUNTS)
            or plan.get('photo_counts') != PHOTO_COUNTS or plan.get('blind_sha256') != BLIND_SHA
            or plan.get('reference_sha256') != REFERENCE_SHA or plan.get('execution_cap_usd') != str(CAP)
            or plan.get('authorization_tag') != TAG.removeprefix('refs/tags/')
            or plan.get('minimum_correct') != 9 or plan.get('publish') is not False
            or plan.get('paid_approval_required') is not True):
        raise StopRun('H10_PLAN_MISMATCH')
    if verify_runtime:
        if sha(ARCHIVE) != BLIND_SHA or sha(DOCUMENTS) != DOCUMENTS_SHA:
            raise StopRun('H10_BLIND_INPUT_CHANGED')
        files = plan['algorithm_files']
        if (not {'app.py', 'ai_pilot.py', 's1_acceptance.py', 'terra_live_plan.py'} <= files.keys()
                or any(not re.fullmatch(r'[a-z0-9_]+\.py', name) or sha(ROOT / name) != digest
                       for name, digest in files.items())):
            raise StopRun('H10_ALGORITHM_CHANGED')
    limits = quote()['steps']
    for step in STEPS:
        sealed = plan['limits'][step]
        expected = {key: limits[step][key] for key in ('model', 'effort', 'max_base_input_tokens',
                    'max_output_tokens', 'max_tool_calls', 'reserve_per_request_usd')}
        if (any(sealed.get(key) != value for key, value in expected.items())
                or sealed.get('max_requests') != (2 if step == 'details' else len(PHOTO_COUNTS))):
            raise StopRun('H10_BUDGET_PROFILE_CHANGED')
    if isolated:
        allowed = {ARCHIVE, PLAN, DOCUMENTS}
        files = {file for file in (ROOT / 'test_artifacts').rglob('*') if file.is_file()}
        if (files != allowed or any(file.is_symlink() for file in files)
                or (ROOT / '.git').exists() or REFERENCE.exists()):
            raise StopRun('H10_BLIND_ISOLATION_FAILED')
    return plan


class Holdout10Budget(Live6Budget):
    cohort = PHOTO_COUNTS
    stage_name = STAGE
    blind_sha = BLIND_SHA
    reference_sha = REFERENCE_SHA
    total_cap = new_spend_limit = CAP

    def live_environment(self):
        return super().live_environment() | {'VINTAGE_PRIMARY_DOCUMENTS_FILE': str(DOCUMENTS)}


def authorized_revision(execute, *, tag=TAG, workflow=WORKFLOW, reservation='LOTNEXO_H10_RESERVED',
                        stage='H10'):
    revision = os.environ.get('GITHUB_SHA', '')
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('GITHUB_EVENT_NAME') != 'push'
            or os.environ.get('GITHUB_REPOSITORY') != REPOSITORY or os.environ.get('GITHUB_REF') != tag
            or os.environ.get('GITHUB_WORKFLOW_REF') != f'{REPOSITORY}/{workflow}@{tag}'
            or os.environ.get('GITHUB_RUN_ATTEMPT') != '1' or not re.fullmatch(r'[a-f0-9]{40}', revision)
            or os.environ.get('ALLOW_PAID_AI') != '0' or os.environ.get('ENABLE_LIVE_PUBLISH') != '0'
            or date.today() >= RATES_EXPIRE
            or (execute and os.environ.get(reservation) != revision)):
        raise StopRun(f'{stage}_PROTECTED_TAG_OR_RESERVATION_MISSING')
    secret = os.environ.get('P094_PILOT_OPENAI_API_KEY', '')
    if not secret or any(char.isspace() for char in secret):
        raise StopRun(f'{stage}_PROJECT_KEY_UNAVAILABLE')
    return revision, secret


def binding(revision):
    return {'revision': revision, 'blind_sha256': BLIND_SHA, 'plan_sha256': sha(PLAN),
            'budget_usd': str(CAP), 'github_run_id': os.environ.get('GITHUB_RUN_ID'),
            'publication_disabled': True}


def preflight(secret, output, revision, *, receipt_fields=binding, stage='H10'):
    report = receipt_fields(revision) | {'token_count': {}, 'status': 'UNAVAILABLE'}
    try:
        unmetered_access(secret, report)
        report['status'] = 'AUTHORIZED_UNMETERED'
    except StopRun as error:
        report['reason'] = str(error)
        raise
    except (requests.RequestException, ValueError, TypeError) as error:
        report['reason'] = f'{stage}_PREFLIGHT_TRANSPORT_OR_SCHEMA'
        raise StopRun(report['reason']) from error
    finally:
        durable_report(output, report)


def execute(secret, output, revision, lots, *, receipt_fields=binding, budget_type=Holdout10Budget, stage='H10'):
    receipt = json.loads((output.parent / 'preflight.json').read_bytes())
    counts = receipt.get('token_count', {})
    if (any(receipt.get(key) != value for key, value in receipt_fields(revision).items())
            or receipt.get('status') != 'AUTHORIZED_UNMETERED' or set(counts) != set(RATES)
            or any(type(value) is not int or value <= 0 for value in counts.values())
            or not taxonomy_ready(receipt.get('taxonomy'))):
        raise StopRun(f'{stage}_PREFLIGHT_RECEIPT_MISMATCH')
    token = production_taxonomy_token(os.environ)
    tree = production_taxonomy(connect=True, config={'VINTAGE_EBAY_TAXONOMY_TOKEN': token})
    if not token or not taxonomy_ready(tree):
        raise StopRun(f'{stage}_EBAY_TAXONOMY_RECHECK_FAILED')

    import app

    app.OPENAI_API_KEY = secret
    budget = budget_type(output, revision, token)
    budget.state['preflight'] = receipt_fields(revision)
    budget.state['taxonomy'] = tree
    budget.save()
    run_lots(budget, lots, output)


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
        with TemporaryDirectory(prefix='lotnexo-h10-photos-') as folder:
            lots = blind_inputs(ARCHIVE, plan, Path(folder))
            if not live:
                print(json.dumps({'stage': STAGE, 'lots': len(lots), 'photos': sum(map(len, lots.values())),
                                  'cap_usd': str(CAP), 'paid_requests': 0}))
                return 0
            revision, secret = authorized_revision(bool(args.execute))
            if args.preflight:
                preflight(secret, args.preflight, revision)
            else:
                execute(secret, args.execute, revision, lots)
    except (StopRun, OSError, ValueError, TypeError, KeyError, requests.RequestException) as error:
        # Reports and log output must never include headers, credentials or provider bodies.
        reason = str(error) if isinstance(error, StopRun) else type(error).__name__
        if live:
            durable_report(live.parent / 'stop.json', {'stage': STAGE, 'reason': reason})
        print(json.dumps({'stage': STAGE, 'stop': reason}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
