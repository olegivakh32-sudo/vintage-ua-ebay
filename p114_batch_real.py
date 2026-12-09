"""Protected private operator for P114. Preparation is offline and never generates."""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

from analysis_admission import AUDIENCE, reserve_grant, verify_grant
from lotnexo_managed_transport import private_directory
from owner_photo_trial import verified_inputs
from owner_photo_trial_live import APPROVAL, evidence_archive
from p109_economy import COUNT_FIELDS, OUTPUT_LIMIT, one_request, payload_for, product_card
from p109_economy import provider, verified_lineage
from p114_batch_count_worker import quote
from s1_acceptance import StopRun, durable_report

COUNT_RUN = '48108567418'
COUNT_REVISION = '5ed184b43637f9f82ece7450b5c8b06308441e9f'
BUNDLE_SHA256 = 'f1c040bea871563e4c8f464b48042c29b547df69d4952a94afe1722a27aaa3f9'
RECEIPT_SHA256 = '8e0d24593717bac72cf1172f394e4832303e55ee4a84b7392a5770d74acd157f'
PER_LOT = Decimal('.03')
BATCH_CAP = Decimal('.09')
PROVENANCE = {'count_run_id': COUNT_RUN, 'count_receipt_sha256': RECEIPT_SHA256}


def approved_plan(bundle, rates, *, as_of=None):
    raw = bundle.read_bytes()
    if sha256(raw).hexdigest() != BUNDLE_SHA256:
        raise StopRun('P114_COUNT_BUNDLE_CHANGED')
    with ZipFile(BytesIO(raw)) as archive:
        receipt = archive.read('count.json')
    if sha256(receipt).hexdigest() != RECEIPT_SHA256:
        raise StopRun('P114_COUNT_RECEIPT_CHANGED')
    plan = quote(json.loads(receipt), COUNT_REVISION, COUNT_RUN, rates, as_of=as_of)
    if (not plan['exact_batch_maximum_usd'] or Decimal(plan['exact_batch_maximum_usd']) > BATCH_CAP
            or any(Decimal(row['maximum_usd']) > PER_LOT for row in plan['lots'])):
        raise StopRun('P114_PAID_BUDGET_EXCEEDED')
    return plan


def scope_for(row, revision):
    return {'lot': row['lot'], 'archive_sha256': row['seal']['archive_sha256'], 'revision': revision}


def grant_id(row):
    return str(uuid5(NAMESPACE_URL, f'lotnexo:p114:count:{COUNT_RUN}:{row["lot"]}:{row["seal"]["archive_sha256"]}'))


def prepare(plan, revision, directory):
    directory.mkdir(mode=0o700, exist_ok=False)
    expiry = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec='seconds')
    for row in plan['lots']:
        durable_report(directory / f'{row["lot"]}.grant.json',
                       scope_for(row, revision) | {'audience': AUDIENCE, 'id': grant_id(row),
                                                   'maximum_usd': row['maximum_usd'], 'expires_at': expiry})


def payload_checked(candidate, temporary, row):
    seal, photos = verified_inputs(candidate, temporary)
    if seal != row['seal']:
        raise StopRun('P114_PAID_SEAL_CHANGED')
    payload = payload_for(photos)
    wire = {key: payload[key] for key in COUNT_FIELDS if key in payload}
    if sha256(json.dumps(wire, sort_keys=True, separators=(',', ':')).encode()).hexdigest() != row['count_payload_sha256']:
        raise StopRun('P114_PAID_REQUEST_CHANGED')
    return payload


def execute(plan, args, revision, rates):
    if (os.environ.get('RENDER') or
            os.environ.get('LOTNEXO_P114_OWNER_APPROVED_USD') != str(BATCH_CAP)):
        raise StopRun('P114_SEPARATE_BUDGET_APPROVAL_REQUIRED')
    secret = os.environ.get('P094_PILOT_OPENAI_API_KEY')
    public = bytes.fromhex(os.environ.get('LOTNEXO_GRANT_PUBLIC_KEY', ''))
    if not secret or len(public) != 32:
        raise StopRun('P114_PRIVATE_OPERATOR_CREDENTIALS_REQUIRED')
    args.work.mkdir(mode=0o700, exist_ok=False)
    private_directory(args.work)
    indexed = {}
    for file in args.cases.glob('*/case.json'):
        metadata = json.loads(file.read_bytes())
        if metadata['lot'] in indexed:
            raise StopRun('P114_DUPLICATE_CASE')
        indexed[metadata['lot']] = (file.parent, metadata)
    ready = []
    for row in plan['lots']:
        lot = row['lot']
        directory = args.packages / lot
        candidate = directory / 'candidate.zip'
        case, metadata = indexed[lot]
        originals = case / 'originals.zip'
        seal, lineage = verified_lineage(candidate, originals, json.loads((directory / 'lineage-map.json').read_bytes()))
        if (seal != row['seal'] or metadata['lot'] != lot
                or metadata['archive_sha256'] != lineage['source']['archive_sha256']
                or metadata['photo_sha256'] != lineage['source']['photo_sha256']
                or len(set(metadata['photo_sha256'])) != len(metadata['photo_sha256'])):
            raise StopRun('P114_PAID_LINEAGE_MISMATCH')
        with TemporaryDirectory(dir=args.work) as temp:
            payload_checked(candidate, Path(temp), row)
        file = args.signed / f'{lot}.grant.json'
        grant, signature = file.read_bytes(), file.with_suffix('.json.sig').read_bytes()
        scope = scope_for(row, revision)
        identifier, maximum = verify_grant(grant, signature, public, **scope, now=datetime.now(timezone.utc))
        if identifier != grant_id(row) or maximum != Decimal(row['maximum_usd']):
            raise StopRun('P114_PAID_GRANT_MISMATCH')
        ready.append((row, case, candidate, lineage, scope, grant, signature, maximum))
    run_ready(ready, args.work, revision, public, secret, rates)


def run_ready(ready, workspace, revision, public, secret, rates):
    # Claim all three immutable, deterministic grants before any provider call.
    for row, case, candidate, lineage, scope, grant, signature, maximum in ready:
        reserve_grant(grant, signature, public, **scope, maximum_plan_usd=maximum)
        durable_report(workspace / f'{row["lot"]}.reservation.json',
                       row['seal'] | {'revision': revision, 'grant_id': grant_id(row),
                                      'maximum_reserve_usd': str(maximum)})
    post = provider(secret)
    for row, case, candidate, lineage, scope, grant, signature, maximum in ready:
        from p109_economy import require_rate_check

        require_rate_check(rates, datetime.now(timezone.utc))
        lot = row['lot']
        work = workspace / lot
        work.mkdir(mode=0o700)
        with TemporaryDirectory(dir=work) as temp:
            payload = payload_checked(candidate, Path(temp), row)
            def confirm_reservation(amount):
                if amount != maximum:
                    raise StopRun('P114_RESERVATION_AMOUNT_MISMATCH')
            result, receipt = one_request(
                payload, post, confirm_reservation, lambda entry: durable_report(work / 'attempt.json', entry),
                maximum, photo_count=len(row['seal']['photo_sha256']), prior_count=row['input_tokens'],
                input_ceiling=row['input_tokens'], count_provenance=PROVENANCE)
        ledger = {'blind_sha256': row['seal']['archive_sha256'], 'status': 'AWAIT_INDEPENDENT_REVIEW',
                  'attempts': [receipt], 'metered_usd': receipt['metered_usd'], 'profile': 'P109_ECONOMY'}
        product, review = product_card(result, row['seal'], ledger)
        base = work / APPROVAL
        evidence = base / 'evidence'
        evidence.mkdir(parents=True)
        durable_report(base / 'lineage.json', lineage)
        durable_report(base / 'reservation.json', json.loads((workspace / f'{lot}.reservation.json').read_bytes()))
        durable_report(evidence / 'run.json', ledger)
        durable_report(evidence / f'{lot}-card.json', product)
        durable_report(evidence / 'commercial-review.json', review)
        (work / 'analysis-evidence.zip').write_bytes(evidence_archive(work))
        from lotnexo_p105 import ingest

        if case is not None:
            ingest(case, work / 'analysis-evidence.zip', economy=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('rates', type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--prepare', type=Path)
    modes.add_argument('--execute-approved', action='store_true')
    parser.add_argument('--packages', type=Path)
    parser.add_argument('--cases', type=Path)
    parser.add_argument('--signed', type=Path)
    parser.add_argument('--work', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    git = ['git', '-C', str(Path(__file__).parent)]
    revision = subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip()
    if subprocess.check_output(git + ['status', '--porcelain', '--untracked-files=no']):
        raise StopRun('P114_CLEAN_PINNED_REVISION_REQUIRED')
    rates = json.loads(args.rates.read_bytes())
    plan = approved_plan(args.receipt, rates)
    if args.prepare:
        prepare(plan, revision, args.prepare)
    elif all((args.packages, args.cases, args.signed, args.work)):
        execute(plan, args, revision, rates)
    else:
        parser.error('Execution needs private packages, cases, signatures and work directories.')


if __name__ == '__main__':
    main()
