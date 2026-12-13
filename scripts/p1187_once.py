"""The separately approved six-lot benchmark. Preflight has no API access."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_public_key

from p109_economy import OUTPUT_LIMIT, provider, require_rate_check
from p115_hybrid import payload_digest
from scripts.p1182_preflight import digest
from scripts.p1184_once import execute
from scripts.p1185_receipt_archive import ChecksArchive
from scripts.p1186_cohorts import quote_set

SAMPLE = '1eb6014507077be03631b2b51e9cfd1e25cc99ec4b7e5e4f428267ccc7a30a79'
COUNT_SHA = '14cf99c152ed7108acdffd770eedd55402abbc30d9d4e3b9fda2663df8b1c514'
RUN = '49071148504'
APPROVED = Decimal('0.079869')
LOTS = tuple(f'MV-{n}' for n in range(601, 607))
CONFIG = Path('deploy/p115')


def preflight(blind):
    receipt_file = CONFIG / 'p1187-count.json'
    if digest(receipt_file) != COUNT_SHA:
        raise ValueError('Count receipt SHA-256 changed')
    require_rate_check(json.loads((CONFIG / 'p1184-rate.json').read_bytes()), datetime.now(timezone.utc))
    receipt = json.loads(receipt_file.read_bytes())
    if (str(receipt['github_run']) != RUN or tuple(row['lot'] for row in receipt['lots']) != LOTS
            or receipt['paid_requests'] != 0 or receipt['reserved_micros'] != 0
            or receipt['output_cap_per_lot'] != OUTPUT_LIMIT
            or Decimal(receipt['counted_maximum_micros']) / 1_000_000 != APPROVED):
        raise ValueError('Wrong receipt or scope')
    expected = {row['lot']: row for row in receipt['lots']}
    ready = {}

    def verify(label, payload, derived, count):
        row = expected[label]
        tokens = row['input_tokens']
        if (label in ready or count != row['photos'] or payload_digest(payload) != row['payload_sha256']
                or derived['archive_sha256'] != row['candidate_sha256']
                or type(tokens) is not int or not 0 < tokens <= 18_000
                or row['maximum_micros'] != tokens + OUTPUT_LIMIT * 5):
            raise ValueError(f'{label}: counted request changed')
        ready[label] = (payload, row, count)

    quote_set(blind, expected=SAMPLE, on_payload=verify)
    if tuple(ready) != LOTS or sum(row['maximum_micros'] for _, row, _ in ready.values()) != APPROVED * 1_000_000:
        raise ValueError('Wrong cohort total')
    return ready


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blind', type=Path)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    ready = preflight(args.blind)
    if not args.execute:
        print('Verified six requests, maximum USD 0.079869')
        return
    required = {'GITHUB_REPOSITORY_ID': '1360288723', 'GITHUB_ACTOR_ID': '326086844',
                'GITHUB_REF': 'refs/heads/p115-permanent-automation', 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_EVENT_NAME': 'workflow_dispatch'}
    run = os.environ.get('GITHUB_RUN_ID', '')
    if (any(os.environ.get(key) != value for key, value in required.items())
            or not run.isdigit() or run != os.environ.get('P1187_RESERVATION_RUN')):
        raise ValueError('Missing this run reservation')
    key = os.environ.get('P094_PILOT_OPENAI_API_KEY', '')
    if not key.strip():
        raise ValueError('Missing protected provider credential')
    public = load_pem_public_key((CONFIG / 'p1184-receipt-public.pem').read_bytes())
    archive = ChecksArchive(os.environ['GH_TOKEN'], os.environ['GITHUB_SHA'], run)
    execute(ready, provider(key), public, archive, approved=APPROVED, count_run=RUN)


if __name__ == '__main__':
    main()
