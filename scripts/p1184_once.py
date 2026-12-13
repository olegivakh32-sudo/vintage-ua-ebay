"""Execute the explicitly approved P118.4 request set exactly once per reservation."""

import argparse
from base64 import b64encode
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
from time import perf_counter
from zlib import compress

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from p109_economy import one_request, provider, require_rate_check
from scripts.p1182_preflight import COHORT, PAYLOAD_DIGESTS, budget, digest
from s1_acceptance import StopRun

CONFIG = Path('deploy/p115')
APPROVED = Decimal('0.155221')
COUNT_RUN = '49046800194'
COUNT_SHA = '8c041f7e5269a0db6aece2c1e80ab5d7ff59caeac6e89455f0158bfe9ce79a68'
OAEP = padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def preflight(root):
    path = CONFIG / 'p1184-count.json'
    if digest(path) != COUNT_SHA:
        raise ValueError('Sealed count receipt changed')
    rates = json.loads((CONFIG / 'p1184-rate.json').read_bytes())
    require_rate_check(rates, datetime.now(timezone.utc))
    receipt = json.loads(path.read_bytes())
    rows = {row['benchmark_id']: row for row in receipt['receipts']}
    if (len(receipt['receipts']) != len(COHORT) or set(rows) != set(COHORT)
            or receipt['paid_requests'] != 0 or receipt['budget_reserved'] is not False):
        raise ValueError('Count receipt scope changed')
    pricing = budget({label: row['input_tokens'] for label, row in rows.items()})
    if (pricing['status'] != 'OWNER_APPROVAL_REQUIRED'
            or Decimal(pricing['maximum_micros']) / 1_000_000 != APPROVED):
        raise ValueError('Approved batch ceiling mismatch')
    prepared = {}
    for label in COHORT:
        row = rows[label]
        directory = root / label
        payload_file = directory / 'payload.json'
        if (row['payload_sha256'] != PAYLOAD_DIGESTS[label] or digest(payload_file) != row['payload_sha256']
                or digest(directory / 'candidate.zip') != row['candidate_sha256']
                or row['paid_requests'] != 0 or row['budget_reserved'] is not False):
            raise ValueError(f'{label}: count or candidate scope mismatch')
        lineage = json.loads((directory / 'lineage-map.json').read_bytes())
        prepared[label] = (json.loads(payload_file.read_bytes()), row, len(lineage['frames']))
    return prepared


def envelope(public, body):
    key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(12)
    sealed = public.encrypt(key, OAEP) + nonce + AESGCM(key).encrypt(
        nonce, compress(json.dumps(body, separators=(',', ':')).encode()), b'LOTNEXO-P118.4',
    )
    return b64encode(sealed).decode('ascii')


def execute(prepared, post, public, archive, *, approved=APPROVED, count_run=COUNT_RUN):
    reserved = Decimal(0)
    completed = {}
    for label, (payload, counted, photos) in prepared.items():
        tokens = counted['input_tokens']
        limit = Decimal(tokens + 12_000) / 1_000_000
        attempt = {'lot': label, 'count': counted, 'status': 'UNSENT'}
        started = perf_counter()

        def reserve(amount):
            nonlocal reserved
            if attempt['status'] != 'UNSENT' or amount != limit or reserved + amount > approved:
                raise StopRun('P1184_RESERVATION_DENIED')
            reserved += amount
            attempt.update(status='IN_FLIGHT', reserved_usd=str(amount))

        def send(path, request):
            if path != '/responses' or 'response' in attempt or attempt.get('sent'):
                raise StopRun('P1184_ONE_PROVIDER_REQUEST_ONLY')
            attempt['sent'] = True
            reply = post(path, request)
            attempt['response'] = reply
            archive.save(label, 'received', envelope(public, attempt))
            return reply

        def record(row):
            attempt['receipt'] = dict(row)

        fatal = False
        try:
            one_request(payload, send, reserve, record, limit, photo_count=photos, prior_count=tokens,
                        input_ceiling=tokens, count_provenance={'count_run_id': count_run})
            attempt['status'] = 'COMPLETE'
        except Exception as exc:
            attempt['error_class'] = type(exc).__name__
            if isinstance(exc, StopRun):
                attempt['error_code'] = str(exc)
            settled = 'metered_usd' in attempt.get('receipt', {})
            attempt['status'] = 'BILLED_REVIEW' if settled else 'UNRESOLVED'
            fatal = not settled
        finally:
            attempt['elapsed_ms'] = round((perf_counter() - started) * 1000)
            archive.save(label, 'final', envelope(public, attempt))
        if fatal:
            raise StopRun('P1184_STOPPED_PENDING_RECONCILIATION')
        completed[label] = attempt
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    prepared = preflight(args.input)
    if not args.execute:
        print('Verified 10 payloads and USD 0.155221 ceiling')
        return
    if not (os.environ.get('GITHUB_REPOSITORY_ID') == '1360288723'
            and os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
            and os.environ.get('GITHUB_ACTOR_ID') == '326086844'
            and os.environ.get('GITHUB_RUN_ATTEMPT') == '1'
            and os.environ.get('GITHUB_REF') == 'refs/heads/p115-permanent-automation'
            and os.environ.get('P1184_RESERVATION_RUN') == os.environ.get('GITHUB_RUN_ID')
            and (os.environ.get('GITHUB_RUN_ID') or '').isdigit()):
        raise SystemExit('P118.4 reservation authorization missing')
    key = os.environ['P094_PILOT_OPENAI_API_KEY']
    if not key.strip():
        raise SystemExit('P094 unavailable')
    public = serialization.load_pem_public_key((CONFIG / 'p1184-receipt-public.pem').read_bytes())
    from scripts.p1185_receipt_archive import ChecksArchive

    archive = ChecksArchive(os.environ['GH_TOKEN'], os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID'])
    execute(prepared, provider(key), public, archive)


if __name__ == '__main__':
    main()
