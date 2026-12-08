"""Verify the three private P114 inputs and perform count-only when authorized."""

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from analysis_admission import AUDIENCE
from owner_photo_trial import verified_inputs
from p109_count_worker import count_receipt
from p109_economy import COUNT_FIELDS, OUTPUT_LIMIT, TERRA, cost, payload_for, require_rate_check, verified_lineage
from p114_economy_prep import INPUT_TARGET, TARGET
from s1_acceptance import StopRun, durable_report

LOTS = ('LOT-001', 'LOT-002', 'LOT-003')


def plan(packages, cases, *, rates=None, count=False):
    revised = subprocess.check_output(
        ['git', '-C', str(Path(__file__).parent), 'rev-parse', 'HEAD'], text=True).strip()
    if count:
        if not rates or os.environ.get('RENDER'):
            raise StopRun('P114_PRIVATE_OPERATOR_AND_FRESH_RATES_REQUIRED')
        require_rate_check(rates, datetime.now(timezone.utc))
        if not os.environ.get('P094_PILOT_OPENAI_API_KEY'):
            raise StopRun('P109_COUNT_CREDENTIAL_UNAVAILABLE')
    by_lot = {}
    for record in cases.glob('*/case.json'):
        lot = json.loads(record.read_bytes())['lot']
        if lot in LOTS:
            if lot in by_lot:
                raise StopRun('P114_DUPLICATE_CASE')
            by_lot[lot] = record.parent
    if set(by_lot) != set(LOTS):
        raise StopRun('P114_REQUIRED_CASE_NOT_FOUND')
    rows = []
    for lot in LOTS:
        directory = packages / lot
        candidate = directory / 'candidate.zip'
        case = by_lot[lot]
        mapping = json.loads((directory / 'lineage-map.json').read_bytes())
        seal, lineage = verified_lineage(candidate, case / 'originals.zip', mapping)
        case_record = json.loads((case / 'case.json').read_bytes())
        if (seal['lot'] != lot or seal['archive_sha256'] != mapping['candidate']['archive_sha256']
                or case_record['archive_sha256'] != lineage['source']['archive_sha256']
                or case_record['photo_sha256'] != lineage['source']['photo_sha256']):
            raise StopRun('P114_WRONG_CASE_OR_PACKAGE')
        with TemporaryDirectory() as scratch:
            checked, photos = verified_inputs(candidate, Path(scratch))
            if checked != seal:
                raise StopRun('P114_PACKAGE_CHANGED')
            payload = payload_for(photos)
            wire = {key: payload[key] for key in COUNT_FIELDS if key in payload}
            digest = sha256(json.dumps(wire, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            received = count_receipt(payload, os.environ['P094_PILOT_OPENAI_API_KEY']) if count else None
        tokens = received['input_tokens'] if received else None
        fits = tokens is not None and tokens <= INPUT_TARGET
        rows.append({'lot': lot, 'case_id': case.name, 'seal': seal,
                     'hold_sha256': lineage['source']['archive_sha256'], 'count_payload_sha256': digest,
                     'input_tokens': tokens, 'output_limit': OUTPUT_LIMIT, 'paid_requests': 0,
                     'candidate_bytes': candidate.stat().st_size,
                     'status': 'COUNTED_FITS' if fits else 'COUNTED_OVER_LIMIT' if count else 'COUNT_REQUIRED',
                     'maximum_usd': str(cost(TERRA, tokens, OUTPUT_LIMIT, 0)) if fits else None})
    ready = all(row['maximum_usd'] is not None for row in rows)
    return {'revision': revised, 'model': TERRA, 'lots': rows, 'per_lot_limit_usd': str(TARGET),
            'batch_limit_usd': str(TARGET * len(LOTS)), 'input_ceiling': INPUT_TARGET,
            'exact_batch_maximum_usd': str(sum((Decimal(row['maximum_usd']) for row in rows), Decimal(0))) if ready else None,
            'paid_requests': 0, 'budget_reserved': False}


def prepare_signing(result, destination):
    """Prepare independent grants only after all three exact counts fit."""
    if (not all(row['status'] == 'COUNTED_FITS' for row in result['lots'])
            or not result['exact_batch_maximum_usd']):
        raise StopRun('P114_EXACT_COUNTS_REQUIRED')
    destination.mkdir(mode=0o700, exist_ok=False)
    expiry = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(timespec='seconds')
    for row in result['lots']:
        grant = {'audience': AUDIENCE, 'id': str(uuid4()), 'lot': row['lot'],
                 'archive_sha256': row['seal']['archive_sha256'], 'revision': result['revision'],
                 'maximum_usd': row['maximum_usd'], 'expires_at': expiry}
        durable_report(destination / f"{row['lot']}.grant.json", grant)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packages', type=Path)
    parser.add_argument('cases', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--count-only', action='store_true')
    parser.add_argument('--rate-check', type=Path)
    parser.add_argument('--prepare-signing', type=Path)
    args = parser.parse_args()
    if args.prepare_signing and not args.count_only:
        parser.error('--prepare-signing requires fresh exact counts')
    os.umask(0o077)
    result = plan(args.packages, args.cases,
                  rates=json.loads(args.rate_check.read_bytes()) if args.rate_check else None, count=args.count_only)
    durable_report(args.report, result)
    if args.prepare_signing:
        prepare_signing(result, args.prepare_signing)
    print(json.dumps({key: value for key, value in result.items() if key != 'lots'}, ensure_ascii=False))
