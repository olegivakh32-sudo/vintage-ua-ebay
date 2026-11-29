"""Run the frozen D3 diagnostic in its isolated, single-use Actions job."""
import argparse
from base64 import b64decode
from binascii import Error as Base64Error
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import BadZipFile

import requests

from acceptance_stage import sha
from diagnostic_three import MAX_CALLS, STAGE, DiagnosticBudget, run_diagnostic, verified_inputs
from ebay_sandbox_probe import production_taxonomy, production_taxonomy_token
from holdout10_acceptance import authorized_revision, preflight
from s1_acceptance import StopRun, durable_report
from terra_live_plan import RATES, billable_input, cost, taxonomy_ready


ROOT = Path(__file__).resolve().parent
INPUTS = Path('test_artifacts/recognition')
MANIFEST = INPUTS / 'lotnexo-d3-plan.json'
CONTROL = INPUTS / 'lotnexo-d3-execution.json'
TAG = 'refs/tags/p094-lotnexo-d3-160'
WORKFLOW = '.github/workflows/lotnexo-d3-160.yml'
ALGORITHM = 'e2c9e068b8fb476437dc8eed2fa30212cabea185'
CAP = Decimal('1.60')
RESERVATION = 'LOTNEXO_D3_RESERVED'
URL_SECRET = 'LOTNEXO_D3_BLIND_URL'
MAX_ARCHIVE_BYTES = 10_000_000
D3_SECRET_GROUPS = ('blind-01.b64', 'blind-02.b64', 'blind-03.b64')
D3_MAX_SECRET_GROUP_BYTES = 598_000


def sealed_runtime(root=ROOT):
    plan = json.loads((root / CONTROL).read_bytes())
    files = plan['runtime_files']
    if (plan['stage'] != STAGE or plan['authorization_tag'] != TAG.removeprefix('refs/tags/')
            or plan['algorithm_revision'] != ALGORITHM or plan['budget_usd'] != str(CAP)
            or plan['max_paid_requests'] != sum(MAX_CALLS.values())
            or plan['publication_disabled'] is not True
            or not {str(MANIFEST), 'diagnostic_three.py', 'diagnostic_three_live.py',
                    'app.py', 'requirements.txt'} <= files.keys()):
        raise StopRun('D3_EXECUTION_PLAN_MISMATCH')
    allowed = {root / name for name in files} | {root / CONTROL}
    actual = {file for file in root.rglob('*') if file.is_file() or file.is_symlink()}
    if actual != allowed or any(file.is_symlink() for file in actual):
        raise StopRun('D3_BLIND_ISOLATION_FAILED')
    if any((root / name).resolve() != root / name or sha(root / name) != digest
           for name, digest in files.items()):
        raise StopRun('D3_FROZEN_RUNTIME_CHANGED')
    manifest = json.loads((root / MANIFEST).read_bytes())
    if manifest['reference_input_to_recognizer'] is not False or manifest['publication_disabled'] is not True:
        raise StopRun('D3_BLIND_MANIFEST_MISMATCH')
    return manifest


def fetch_archive(manifest, signed_url, output):
    address = urlsplit(signed_url)
    if address.scheme != 'https' or not address.hostname or address.username is not None or address.fragment:
        raise StopRun('D3_PRIVATE_PACKAGE_URL_MISSING_OR_INVALID')
    with requests.get(signed_url, timeout=(5, 15), allow_redirects=False, stream=True) as reply:
        if reply.status_code != 200:
            raise StopRun('D3_PRIVATE_PACKAGE_DOWNLOAD_FAILED')
        content = bytearray()
        for chunk in reply.iter_content(65536):
            content.extend(chunk)
            if len(content) > MAX_ARCHIVE_BYTES:
                raise StopRun('D3_PRIVATE_PACKAGE_TOO_LARGE')
    save_archive(manifest, content, output)


def save_archive(manifest, content, output):
    if sha256(content).hexdigest() != manifest['blind']['sha256']:
        raise StopRun('D3_PRIVATE_PACKAGE_CHECKSUM_MISMATCH')
    with output.open('xb') as target:
        target.write(content)


def assemble_archive(manifest, directory, output):
    content = bytearray()
    for name in D3_SECRET_GROUPS:
        with (directory / name).open('rb') as source:
            part = source.read(D3_MAX_SECRET_GROUP_BYTES + 1)
        if not 0 < len(part) <= D3_MAX_SECRET_GROUP_BYTES:
            raise StopRun('D3_PRIVATE_PACKAGE_SECRET_GROUP_MISSING_OR_OVERSIZE')
        try:
            content.extend(b64decode(part, validate=True))
        except Base64Error:
            raise StopRun('D3_PRIVATE_PACKAGE_SECRET_GROUP_INVALID') from None
    save_archive(manifest, content, output)


class ProtectedD3Budget(DiagnosticBudget):
    total_cap = new_spend_limit = CAP

    def progress(self):
        decision = super().progress()
        if decision.get('stop') == 'APPROVED_BUDGET_EXCEEDED':
            lot, step = self.sequence[len(self.attempts)]
            model, _, _, output, searches = self.steps[step]
            count = self.state['free_input_count']['input_tokens']
            spent = sum((Decimal(row.get('metered_usd', '0')) for row in self.attempts), Decimal(0))
            self.state['denied_reservation'] = {
                'lot': lot, 'step': step, 'reserve_usd': str(cost(model, billable_input(count, output, searches),
                                                               output, searches)),
                'remaining_usd': str(self.cap - spent),
            }
        if 'next' in decision:
            step = self.sequence[len(self.attempts)][1]
            paid = [row for row in self.attempts if 'reserved_usd' in row]
            if len(paid) >= sum(MAX_CALLS.values()) or sum(row['step'] == step for row in paid) >= MAX_CALLS[step]:
                return {'stop': 'D3_PAID_REQUEST_LIMIT_REACHED'}
        return decision


def binding(revision):
    return {'revision': revision, 'recognition_revision': ALGORITHM, 'plan_sha256': sha(ROOT / CONTROL),
            'budget_usd': str(CAP), 'max_paid_requests': sum(MAX_CALLS.values()),
            'github_run_id': os.environ.get('GITHUB_RUN_ID'), 'publication_disabled': True}


def execute(secret, output, revision, lots, manifest):
    receipt = json.loads((output.parent / 'preflight.json').read_bytes())
    fields = binding(revision)
    counts = receipt.get('token_count', {})
    if (any(receipt.get(key) != value for key, value in fields.items())
            or receipt.get('status') != 'AUTHORIZED_UNMETERED' or set(counts) != set(RATES)
            or any(type(value) is not int or value <= 0 for value in counts.values())
            or not taxonomy_ready(receipt.get('taxonomy'))):
        raise StopRun('D3_PREFLIGHT_RECEIPT_MISMATCH')
    token = production_taxonomy_token(os.environ)
    tree = production_taxonomy(connect=True, config={'VINTAGE_EBAY_TAXONOMY_TOKEN': token})
    if not token or not taxonomy_ready(tree):
        raise StopRun('D3_EBAY_TAXONOMY_RECHECK_FAILED')

    import app

    app.OPENAI_API_KEY = secret
    budget = ProtectedD3Budget(output, ALGORITHM, manifest, token)
    budget.state.update(preflight=fields, taxonomy=tree, max_paid_requests=sum(MAX_CALLS.values()))
    budget.save()
    # The frozen route receives an explicit transport. The budget guard still wraps every generation call.
    run_diagnostic(budget, lots, output, app, offline_transport=requests.Session.request)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--fetch', type=Path)
    mode.add_argument('--assemble', type=Path)
    mode.add_argument('--validate', type=Path)
    mode.add_argument('--preflight', type=Path)
    mode.add_argument('--execute', type=Path)
    parser.add_argument('--archive', type=Path)
    args = parser.parse_args()
    report = args.fetch or args.assemble or args.preflight or args.execute
    try:
        manifest = sealed_runtime()
        if args.fetch:
            fetch_archive(manifest, os.environ.pop(URL_SECRET, ''), args.fetch)
            return 0
        if args.assemble:
            assemble_archive(manifest, args.assemble.parent, args.assemble)
            return 0
        archive = args.validate or args.archive
        if archive is None:
            raise StopRun('D3_BLIND_PACKAGE_MISSING')
        with TemporaryDirectory(prefix='lotnexo-d3-photos-') as photos:
            lots = verified_inputs(archive, manifest, Path(photos))
            if args.validate:
                print(json.dumps({'stage': STAGE, 'lots': len(lots), 'photos': sum(map(len, lots.values())),
                                  'cap_usd': str(CAP), 'max_paid_requests': sum(MAX_CALLS.values())}))
                return 0
            revision, secret = authorized_revision(bool(args.execute), tag=TAG, workflow=WORKFLOW,
                                                   reservation=RESERVATION, stage=STAGE)
            if args.preflight:
                preflight(secret, args.preflight, revision, receipt_fields=binding, stage=STAGE)
            else:
                execute(secret, args.execute, revision, lots, manifest)
    except (StopRun, OSError, ValueError, KeyError, TypeError, BadZipFile, requests.RequestException) as error:
        reason = str(error) if isinstance(error, StopRun) else type(error).__name__
        if report:
            durable_report(report.parent / 'stop.json', {'stage': STAGE, 'reason': reason})
        print(json.dumps({'stage': STAGE, 'stop': reason}))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
