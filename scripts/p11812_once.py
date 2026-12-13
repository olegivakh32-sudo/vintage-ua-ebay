"""Run the seven sealed remaining requests in order and stop on the first failed gate."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import html
import json
import os
import re
from time import perf_counter

import requests
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from p109_economy import OUTPUT_LIMIT, TERRA, provider
from s1_acceptance import response_issue
from scripts.p1184_once import envelope
from scripts.p1185_receipt_archive import ChecksArchive
from scripts.p11810_once import CONFIG, COUNT_RUN, STAGE_ONE, preflight
from scripts.p11810_review import review
from scripts.p1189_cohort import prepare

CAP = Decimal('0.11767625')
MICRO = Decimal(1_000_000)
RATES = (Decimal('1'), Decimal('0.05'), Decimal('1.25'), Decimal('5'))
MODEL_DOC = 'https://developers.openai.com/api/docs/models/gpt-6.1-terra'


def get_public(url, params=None):
    with requests.get(url, params=params, timeout=(5, 12), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError('Public endpoint redirected')
        body = bytearray()
        for chunk in response.iter_content(8192):
            body.extend(chunk)
            if len(body) > 3_000_000:
                raise ValueError('Public response exceeds limit')
        return body.decode('utf-8')


def verify_public():
    page = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', get_public(MODEL_DOC))).split())
    rates = re.search(r'Input \$1\.00\s+Cached input \$0\.05\s+Cache writes \$1\.25\s+Output \$5\.00', page, re.I)
    if not rates or '30-minute retention' not in page or 'GPT-6.1 Terra' not in page:
        raise ValueError('Published model tariff did not match')
    sources = (
        ('https://archive.org/advancedsearch.php', {'q': 'title:(camera)', 'rows': 1, 'output': 'json'},
         lambda data: data['response']['docs']),
        ('https://www.wikidata.org/w/api.php', {'action': 'wbsearchentities', 'search': 'Canon', 'language': 'en',
                                                'format': 'json', 'limit': 1}, lambda data: data['search']),
        ('https://openaccess-api.clevelandart.org/api/artworks/', {'q': 'camera', 'limit': 1}, lambda data: data['data']),
    )
    available = []
    for url, parameters, extract in sources:
        try:
            if extract(json.loads(get_public(url, parameters))):
                available.append(url)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            continue
    if len(available) < 2:
        raise ValueError('Multisource search unavailable')
    print(f'Public standard tariff verified and {len(available)} research sources returned records', flush=True)


def metered(response, counted):
    usage = response['usage']
    inputs, outputs = usage['input_tokens'], usage['output_tokens']
    details = usage['input_tokens_details']
    reads, writes = details['cached_tokens'], details.get('cache_write_tokens', 0)
    retention = details.get('cache_write_tokens_details') or {}
    if (response.get('model') != TERRA or response.get('service_tier') != 'default'
            or any(row.get('type') not in {'message', 'reasoning'} for row in response['output'])
            or any(type(value) is not int or value < 0 for value in (inputs, outputs, reads, writes))
            or not reads + writes <= inputs <= counted or outputs > OUTPUT_LIMIT
            or (writes and (retention.get('ttl_30m_tokens') != writes or retention.get('ttl_12h_tokens', 0)))):
        raise ValueError('Unrecognized provider usage')
    return sum(value * rate for value, rate in zip((inputs - reads - writes, reads, writes, outputs), RATES)) / MICRO


def upper(row):
    return (RATES[2] * row['input_tokens'] + RATES[3] * OUTPUT_LIMIT) / MICRO


def run(remaining, send, save, evaluate, *, scope=None, cap=CAP, gate_key='multisource_correct',
        notice='P118.12 lot gate'):
    if scope is None:
        scope = tuple(f'MV-{i}' for i in range(901, 911) if f'MV-{i}' not in STAGE_ONE)
    if tuple(remaining) != scope or sum(upper(row) for _, row, _ in remaining.values()) != cap:
        raise ValueError('Unexpected authorization scope')
    spend = Decimal(0)
    for lot, (payload, count, photos) in remaining.items():
        reserved = upper(count)
        if spend + reserved > cap:
            raise ValueError('Budget exhausted before request')
        request_sha = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        state = {'lot': lot, 'count': count, 'reserved_usd': str(reserved), 'status': 'IN_FLIGHT', 'sent': False,
                 'receipt': {'status': 'IN_FLIGHT', 'request_sha256': request_sha, 'count_run_id': COUNT_RUN}}
        save(lot, 'admitted', state)
        started = perf_counter()
        try:
            state['sent'] = True
            response = state['response'] = send('/responses', payload)
            state['elapsed_ms'] = round((perf_counter() - started) * 1000)
            save(lot, 'received', state)
            amount = metered(response, count['input_tokens'])
            if amount > reserved:
                raise ValueError('Usage exceeded reservation')
            spend += amount
            state['receipt'].update(metered_usd=str(amount), status='BILLED_PENDING_VALIDATION')
            issue = response_issue(response, 'photos', state['receipt'], photo_count=photos)
            state['status'] = 'BILLED_REVIEW' if issue else 'COMPLETE'
            state['receipt'].update(status=state['status'], issue=issue)
        except Exception as exc:
            state['error_class'] = type(exc).__name__
            state['status'] = 'UNRESOLVED'
            raise
        finally:
            save(lot, 'final', state)
        if issue:
            return False
        assessed = evaluate(lot, state, count)
        save(lot, 'review', assessed)
        sources = {row['host'] for row in assessed['public_requests']
                   if row['status'] == 200 and row['host'] in {
                       'archive.org', 'www.wikidata.org', 'openaccess-api.clevelandart.org',
                       'collectionapi.metmuseum.org', 'www.olx.ua'}}
        passed = assessed[gate_key] and len(sources) >= 2
        print(f'::notice title={notice}::' + json.dumps({
            'lot': lot, 'passed': passed, 'identification_correct': assessed[gate_key],
            'sources': sorted(sources), 'usage_usd': str(amount)}), flush=True)
        if not passed:
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    ready, _, _ = preflight()
    remaining = {lot: value for lot, value in ready.items() if lot not in STAGE_ONE}
    if len(remaining) != 7 or sum(upper(row) for _, row, _ in remaining.values()) != CAP:
        raise ValueError('Seven-lot approved ceiling mismatch')
    verify_public()
    if not args.execute:
        return
    required = {'GITHUB_REPOSITORY_ID': '1360288723', 'GITHUB_ACTOR_ID': '326086844',
                'GITHUB_REF': 'refs/heads/p115-permanent-automation', 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_EVENT_NAME': 'workflow_dispatch'}
    run_id = os.environ.get('GITHUB_RUN_ID', '')
    if (any(os.environ.get(key) != value for key, value in required.items())
            or not run_id.isdigit() or run_id != os.environ.get('P11812_RESERVATION_RUN')):
        raise ValueError('Missing this run reservation')
    secret = os.environ['P094_PILOT_OPENAI_API_KEY']
    if not secret.strip():
        raise ValueError('Missing provider credential')
    public = load_pem_public_key((CONFIG / 'p1184-receipt-public.pem').read_bytes())
    archive = ChecksArchive(os.environ['GH_TOKEN'], os.environ['GITHUB_SHA'], run_id)
    rebuilt, _ = prepare()

    def save(lot, phase, state):
        archive.save(lot, phase, envelope(public, state))

    def evaluate(lot, state, count):
        return review({lot: state}, {lot: count}, rebuilt=rebuilt)['lots'][lot]

    if not run(remaining, provider(secret), save, evaluate):
        raise SystemExit('Controlled stop: next request was not sent')


if __name__ == '__main__':
    main()
