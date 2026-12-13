"""Execute the sealed P118.9 cohort with a fail-closed three-lot validation gate."""

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re

from cryptography.hazmat.primitives.serialization import load_pem_public_key

from p109_economy import OUTPUT_LIMIT, product_card, provider, require_rate_check
from p1186_intelligence import reconcile
from scripts.p1182_preflight import digest
from scripts.p1184_once import execute
from scripts.p1185_receipt_archive import ChecksArchive
from scripts.p1189_cohort import prepare

CONFIG = Path('deploy/p115')
COUNT_SHA = 'badf580214daa9dfd08342952cedcc45798ac6eddbd8e3d2d1fea0c5bb487748'
COUNT_RUN = '49075471696'
APPROVED = Decimal('0.158485')
STAGE_ONE = ('MV-901', 'MV-905', 'MV-909')
ALL = tuple(f'MV-{i}' for i in range(901, 911))


def preflight():
    receipt = CONFIG / 'p11810-count.json'
    if digest(receipt) != COUNT_SHA:
        raise ValueError('Count receipt changed')
    require_rate_check(json.loads((CONFIG / 'p1184-rate.json').read_bytes()), datetime.now(timezone.utc))
    data = json.loads(receipt.read_bytes())
    counted = {row['lot']: row for row in data['lots']}
    if (len(data['lots']) != 10 or tuple(counted) != ALL or str(data['run']) != COUNT_RUN
            or data['summary']['paid_requests'] != 0 or data['summary']['budget_reserved'] is not False
            or Decimal(data['summary']['maximum_usd']) != APPROVED):
        raise ValueError('Count receipt scope mismatch')
    ready, refs, seals = {}, {}, {}
    accepted, _ = prepare()
    for reference, prepared in accepted:
        lot = reference['lot']
        row = counted[lot]
        source = prepared.receipt
        tokens = row['input_tokens']
        if (source['payload_sha256'] != row['payload_sha256']
                or source['candidate_sha256'] != row['candidate_sha256']
                or source['vision_quality']['status'] != 'PHOTO_QUALITY_PASSED'
                or len(prepared.lineage['candidate']['photo_sha256']) != row['photos']
                or row['paid_requests'] != 0 or row['budget_reserved'] is not False
                or type(tokens) is not int or not 0 < tokens <= 18_000
                or row['maximum_micros'] != tokens + OUTPUT_LIMIT * 5):
            raise ValueError(f'{lot}: approval binding mismatch')
        ready[lot] = (prepared.payload, row, row['photos'])
        refs[lot], seals[lot] = reference, prepared.lineage['candidate']
    if tuple(ready) != ALL or budget(ready) != APPROVED:
        raise ValueError('Approved amount does not match the rebuilt cohort')
    return ready, refs, seals


def budget(pack):
    return Decimal(sum(row['maximum_micros'] for _, row, _ in pack.values())) / 1_000_000


def normalized(value):
    return ' '.join(re.findall(r'[a-z0-9]+', (value or '').casefold()))


def matches(value, reference):
    candidate = normalized(value)
    aliases = {normalized(alias) for alias in reference['identity']}
    return any(candidate == alias or candidate.endswith(' ' + alias) for alias in aliases if alias)


def read_type(row, seal):
    if row['status'] != 'COMPLETE':
        return None
    card, _ = product_card(row['response'], seal, {'metered_usd': row['receipt']['metered_usd']})
    evidence = card['review_card']['evidence']
    reconciled = reconcile(evidence, {'seal': seal, 'frames': []})
    return (reconciled.get('type') or {}).get('value')


def gated(ready, refs, seals, send, public, archive):
    first = {lot: ready[lot] for lot in STAGE_ONE}
    observed = execute(first, send, public, archive, approved=budget(first), count_run=COUNT_RUN)
    judgments = {lot: matches(read_type(observed[lot], seals[lot]), refs[lot]) for lot in STAGE_ONE}
    # execute returns only after every encrypted Check was retrieved and independently hashed.
    passed = all(judgments.values())
    print('::notice title=P118.10 stage gate::' + json.dumps({
        'stage_one': judgments, 'stage_two': 'OPEN' if passed else 'DENIED'}, separators=(',', ':')), flush=True)
    if passed:
        second = {lot: ready[lot] for lot in ALL if lot not in STAGE_ONE}
        if budget(first) + budget(second) != APPROVED:
            raise ValueError('Stage budgets disagree with owner approval')
        execute(second, send, public, archive, approved=budget(second), count_run=COUNT_RUN)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    ready, refs, seals = preflight()
    if not args.execute:
        print('10 payloads verified. Stage 1:', ', '.join(STAGE_ONE), 'USD',
              budget({lot: ready[lot] for lot in STAGE_ONE}), 'total USD', APPROVED)
        return
    required = {'GITHUB_REPOSITORY_ID': '1360288723', 'GITHUB_ACTOR_ID': '326086844',
                'GITHUB_REF': 'refs/heads/p115-permanent-automation', 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_EVENT_NAME': 'workflow_dispatch'}
    run = os.environ.get('GITHUB_RUN_ID', '')
    if (any(os.environ.get(key) != value for key, value in required.items())
            or not run.isdigit() or run != os.environ.get('P11810_RESERVATION_RUN')):
        raise ValueError('Missing this run reservation')
    secret = os.environ.get('P094_PILOT_OPENAI_API_KEY', '')
    if not secret.strip():
        raise ValueError('Missing protected provider credential')
    public = load_pem_public_key((CONFIG / 'p1184-receipt-public.pem').read_bytes())
    archive = ChecksArchive(os.environ['GH_TOKEN'], os.environ['GITHUB_SHA'], run)
    gated(ready, refs, seals, provider(secret), public, archive)


if __name__ == '__main__':
    main()
