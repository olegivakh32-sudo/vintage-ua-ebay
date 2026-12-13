"""One protected, tool-free photo analysis with a deterministic commercial review."""

import argparse
from base64 import b64encode
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from zoneinfo import ZoneInfo

import requests

from analysis_admission import AUDIENCE, reserve_grant, verify_grant
from lotnexo_managed_transport import private_directory
from owner_photo_trial import verified_inputs
from owner_photo_trial_live import APPROVAL, evidence_archive
from s1_acceptance import COUNT_FIELDS, StopRun, durable_report, response_issue
from terra_live_plan import API, TERRA, cost
from visual_protocol import EVIDENCE_FIRST_VISUAL_PROMPT, VISUAL_PROMPT, VISUAL_TEXT, machine_object, normalize_visual_analysis

CAP = TARGET = Decimal('0.05')
INPUT_LIMIT = 36000
COUNT_RUN = '47912802621'
COUNT_REVISION = '548a00f987b94c997b8812f2e0199a0f9848a43e'
COUNT_RECEIPT_SHA256 = 'bdffd2ce77c2c1ca7732a65f75d4d7c39993a5caebd23bad16aa9729a10a98ff'
COUNT_PAYLOAD_SHA256 = '9d83659b025c62789fca2be9147fb1eb89009c7c9c7f1ce0d34a58e894bc61a4'
OUTPUT_LIMIT = 2400
MAXIMUM = cost(TERRA, INPUT_LIMIT, OUTPUT_LIMIT, 0)
PRICING = 'https://openai.com/api/pricing/'
MODEL_PRICING = 'https://developers.openai.com/api/docs/models/gpt-6.1-terra'
MIME = {'.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp'}


def require_rate_check(record, now):
    """Require today's reviewed standard rates, which the code also pins."""
    try:
        if 'checked_at' in record:
            reviewed = datetime.fromisoformat(record['checked_at'])
            fresh = reviewed.tzinfo is not None and timedelta(0) <= now - reviewed <= timedelta(hours=24)
        else:
            fresh = date.fromisoformat(record['checked_on']) == now.astimezone(ZoneInfo('Europe/Kyiv')).date()
        valid = (fresh and record['source'] in {PRICING, MODEL_PRICING} and record['model'] == TERRA
                 and record['tier'] == 'default' and record['input_per_million_usd'] == '1.00'
                 and record['output_per_million_usd'] == '5.00')
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid or not 0 < MAXIMUM <= TARGET <= CAP:
        raise StopRun('P109_CURRENT_PRICE_NOT_VERIFIED')


def verified_lineage(archive, source, mapping, *, source_max_frames=None):
    seal, _ = verified_inputs(archive)
    original, _ = verified_inputs(source, **({"max_frames": source_max_frames} if source_max_frames is not None else {}))
    return verify_lineage_records(seal, original, mapping)


def verify_lineage_records(seal, original, mapping):
    if (mapping['candidate'] != seal or mapping['source_sha256'] != original['archive_sha256']
            or original['lot'] != seal['lot'] or len(mapping['frames']) != len(seal['photo_sha256'])):
        raise StopRun('P109_LINEAGE_MISMATCH')
    seen = set()
    for index, frame in enumerate(mapping['frames'], 1):
        source_index = frame['source_index']
        if (type(source_index) is not int or not 1 <= source_index <= len(original['photo_sha256'])
                or source_index in seen or frame['analysis_index'] != index
                or frame['original_sha256'] != original['photo_sha256'][source_index - 1]
                or frame['analysis_sha256'] != seal['photo_sha256'][index - 1]
                or (frame['original_bytes_preserved'] is True and frame['original_sha256'] != frame['analysis_sha256'])):
            raise StopRun('P109_LINEAGE_MISMATCH')
        seen.add(source_index)
    return seal, {'source': original, 'candidate': seal, 'frames': mapping['frames']}


def payload_for(photos, *, evidence_first=False):
    prompt = EVIDENCE_FIRST_VISUAL_PROMPT if evidence_first else VISUAL_PROMPT
    content = [{'type': 'input_text', 'text': prompt}]
    for index, path in enumerate(photos, 1):
        content.append({'type': 'input_text', 'text': f'SOURCE PHOTO #{index}'})
        uri = 'data:' + MIME[path.suffix] + ';base64,' + b64encode(path.read_bytes()).decode('ascii')
        content.append({'type': 'input_image', 'image_url': uri, 'detail': 'high'})
    return {'model': TERRA, 'input': [{'role': 'user', 'content': content}], 'text': VISUAL_TEXT,
            'max_output_tokens': OUTPUT_LIMIT, 'reasoning': {'effort': 'low'}, 'store': False,
            'truncation': 'disabled', 'service_tier': 'default'}


def token_count(payload, post):
    counted = post('/responses/input_tokens', {k: payload[k] for k in COUNT_FIELDS if k in payload})
    tokens = counted.get('input_tokens')
    if type(tokens) is not int or not 1 <= tokens <= INPUT_LIMIT:
        raise StopRun('P109_INPUT_LIMIT')
    return tokens


def provider(secret):
    def post(path, payload):
        with requests.post(API + path, json=payload, headers={'Authorization': 'Bearer ' + secret},
                           allow_redirects=False, timeout=(5, 120)) as response:
            if response.status_code != 200:
                raise StopRun('P109_PROVIDER_HTTP_' + str(response.status_code))
            return response.json()
    return post


def verified_prior_count(payload, seal, receipt_bytes):
    if sha256(receipt_bytes).hexdigest() != COUNT_RECEIPT_SHA256:
        raise StopRun('P109_COUNT_RECEIPT_DIGEST_MISMATCH')
    receipt = json.loads(receipt_bytes)
    wire = {key: payload[key] for key in COUNT_FIELDS if key in payload}
    digest = sha256(json.dumps(wire, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if (digest != COUNT_PAYLOAD_SHA256 or receipt['seal'] != seal
            or receipt['status'] != 'COUNTED_WITHOUT_GENERATION'
            or receipt['run_id'] != COUNT_RUN or receipt['revision'] != COUNT_REVISION
            or receipt['model'] != TERRA or receipt['paid_requests'] != 0
            or receipt['budget_reserved'] is not False
            or type(receipt['input_tokens']) is not int or not 1 <= receipt['input_tokens'] <= INPUT_LIMIT):
        raise StopRun('P109_PRIOR_COUNT_MISMATCH')
    return receipt['input_tokens']


def one_request(payload, post, reserve, record, approved, *, photo_count, prior_count=None,
                input_ceiling=INPUT_LIMIT, count_provenance=None):
    if (set(payload) != {'model', 'input', 'text', 'max_output_tokens', 'reasoning', 'store',
                         'truncation', 'service_tier'} or payload['model'] != TERRA
            or payload['max_output_tokens'] != OUTPUT_LIMIT or payload['service_tier'] != 'default'
            or type(input_ceiling) is not int or not 1 <= input_ceiling <= INPUT_LIMIT
            or not cost(TERRA, input_ceiling, OUTPUT_LIMIT, 0) <= approved <= CAP):
        raise StopRun('P109_PROFILE_OR_CAP_INVALID')
    tokens = token_count(payload, post) if prior_count is None else prior_count
    if type(tokens) is not int or not 1 <= tokens <= input_ceiling:
        raise StopRun('P109_INPUT_LIMIT')
    amount = cost(TERRA, tokens, OUTPUT_LIMIT, 0)
    if amount > approved:
        raise StopRun('P109_PRICE_CAP')
    reserve(amount)
    row = {'step': 'photos', 'status': 'IN_FLIGHT', 'reserved_usd': str(amount), 'input_tokens_counted': tokens,
           'request_sha256': sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()}
    if prior_count is not None:
        row.update(count_provenance or {'count_run_id': COUNT_RUN, 'count_receipt_sha256': COUNT_RECEIPT_SHA256})
    record(row)
    result = post('/responses', payload)
    usage = result.get('usage') or {}
    used_in, used_out = usage.get('input_tokens'), usage.get('output_tokens')
    if (result.get('model') != TERRA or result.get('service_tier') != 'default'
            or any(item.get('type') not in {'message', 'reasoning'} for item in result.get('output', []))
            or type(used_in) is not int or not 0 < used_in <= tokens
            or type(used_out) is not int or not 0 <= used_out <= OUTPUT_LIMIT):
        raise StopRun('P109_USAGE_UNVERIFIED_DO_NOT_RETRY')
    row.update(input_tokens=used_in, output_tokens=used_out, web_calls=0,
               metered_usd=str(cost(TERRA, used_in, used_out, 0)))
    issue = response_issue(result, 'photos', row, photo_count=photo_count)
    row.update(status='LOT_FAILED' if issue else 'COMPLETE')
    record(row)
    if issue:
        raise StopRun(issue)
    return result, row


def product_card(result, seal, ledger):
    from unittest.mock import patch
    import app
    from listing_review import export_review, hold_seo_preview
    from owner_lot_pipeline import review
    from product_evidence import build_product_evidence

    count = len(seal['photo_sha256'])
    normalized = normalize_visual_analysis(app.extract_openai_text(result), count)
    roles = {int(index): role for index, role in machine_object(normalized, 'PHOTO_ROLES_JSON')['roles'].items()}
    with patch.dict(app.PHOTO_ROLE_CACHE, {'p109-local': roles}):
        measures = app._first_pass_measurements('p109-local', [None] * count, normalized)
    observations = machine_object(normalized, 'PRODUCT_OBSERVATIONS_JSON')['fields']
    evidence = build_product_evidence(observations, [], {}, measures, count)
    reviewed = export_review(evidence)
    draft = (hold_seo_preview(reviewed) or {}) | {'hold_preview': True}
    card = {'lot': seal['lot'], 'identity': reviewed['type'], 'stage_http': {'visual': 200},
            'measurement': measures, 'draft': draft,
            'review_card': {'evidence': evidence, 'draft_status': 'HOLD'}}
    scope = app._scope_from_analysis(normalized)
    if scope and scope.get('confidence', 0) >= 90 and scope.get('components'):
        card['sellable_scope'] = scope
    return card, review(card, ledger)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('source', type=Path)
    parser.add_argument('mapping', type=Path)
    parser.add_argument('--prepare-grant', type=Path)
    parser.add_argument('--job', type=Path)
    parser.add_argument('--grant', type=Path)
    parser.add_argument('--signature', type=Path)
    parser.add_argument('--count-receipt', type=Path)
    parser.add_argument('--rate-check', type=Path)
    parser.add_argument('--count-only', action='store_true')
    parser.add_argument('--execute-approved', action='store_true')
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).parent, text=True).strip()
    if subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'],
                               cwd=Path(__file__).parent):
        parser.error('Tracked checkout must be clean.')
    os.umask(0o077)
    now = datetime.now(timezone.utc)
    seal, lineage = verified_lineage(args.archive, args.source, json.loads(args.mapping.read_bytes()))
    if sum(bool(action) for action in (args.prepare_grant, args.count_only, args.execute_approved)) > 1:
        parser.error('Choose one action.')
    if args.count_only:
        if os.environ.get('RENDER'):
            raise StopRun('P109_PRIVATE_OPERATOR_REQUIRED')
        with TemporaryDirectory() as temporary:
            check, photos = verified_inputs(args.archive, Path(temporary))
            if check != seal:
                raise StopRun('P109_ARCHIVE_CHANGED')
            count = token_count(payload_for(photos), provider(os.environ['P094_PILOT_OPENAI_API_KEY']))
        print(json.dumps({'input_tokens': count, 'paid_requests': 0}))
        return
    if args.prepare_grant:
        grant = {'audience': AUDIENCE, 'id': str(uuid4()), 'lot': seal['lot'],
                 'archive_sha256': seal['archive_sha256'], 'revision': revision, 'maximum_usd': str(CAP),
                 'expires_at': (now + timedelta(days=2)).isoformat(timespec='seconds')}
        with args.prepare_grant.open('x') as output:
            json.dump(grant, output, separators=(',', ':'))
            output.write('\n')
        return
    if not args.execute_approved:
        print(json.dumps({'seal': seal, 'revision': revision, 'profile_ceiling_usd': str(MAXIMUM),
                          'hard_cap_usd': str(CAP), 'paid_requests': 0}, indent=2))
        return
    if not all((args.job, args.grant, args.signature, args.rate_check, args.count_receipt)):
        parser.error('Execution requires a private job, signed grant, pinned count receipt, and fresh rate check.')
    require_rate_check(json.loads(args.rate_check.read_bytes()), now)
    if os.environ.get('RENDER'):
        raise StopRun('P109_PRIVATE_OPERATOR_REQUIRED')
    public = bytes.fromhex(os.environ['LOTNEXO_GRANT_PUBLIC_KEY'])
    secret = os.environ['P094_PILOT_OPENAI_API_KEY']
    grant, signature = args.grant.read_bytes(), args.signature.read_bytes()
    args.job.mkdir(mode=0o700, exist_ok=False)
    execute_private(args.job, args.archive, seal, lineage, revision, public, secret, grant, signature,
                    json.loads(args.rate_check.read_bytes()), args.count_receipt.read_bytes())


def execute_private(job, archive, seal, lineage, revision, public, secret, grant, signature, rates, receipt_bytes):
    now = datetime.now(timezone.utc)
    require_rate_check(rates, now)
    if not secret:
        raise StopRun('P109_PROVIDER_CREDENTIAL_UNAVAILABLE')
    scope = dict(lot=seal['lot'], archive_sha256=seal['archive_sha256'], revision=revision)
    grant_id, approved = verify_grant(grant, signature, public, **scope, now=now)
    private_directory(job)
    durable_report(job / 'lineage.json', lineage)

    def reserve(maximum):
        require_rate_check(rates, datetime.now(timezone.utc))
        reserve_grant(grant, signature, public, **scope, maximum_plan_usd=maximum)
        durable_report(job / 'reservation.json', seal | {'revision': revision, 'grant_id': grant_id,
                                                               'maximum_reserve_usd': str(maximum)})

    with TemporaryDirectory(dir=job) as temporary:
        check, photos = verified_inputs(archive, Path(temporary))
        if check != seal:
            raise StopRun('P109_ARCHIVE_CHANGED')
        payload = payload_for(photos)
        prior = verified_prior_count(payload, seal, receipt_bytes)
        result, row = one_request(payload, provider(secret), reserve,
                                  lambda entry: durable_report(job / 'attempt.json', entry),
                                  approved, photo_count=len(photos), prior_count=prior)
    # Use the existing P108 evidence format for import. Keep the P109 original
    # journal and provenance as well as the interoperable bundle.
    work = job / APPROVAL
    evidence = work / 'evidence'
    evidence.mkdir(parents=True)
    ledger = {'blind_sha256': seal['archive_sha256'], 'status': 'AWAIT_INDEPENDENT_REVIEW',
              'attempts': [row], 'metered_usd': row['metered_usd'], 'profile': 'P109_ECONOMY'}
    card, checks = product_card(result, seal, ledger)
    durable_report(work / 'reservation.json', json.loads((job / 'reservation.json').read_bytes()))
    durable_report(work / 'lineage.json', lineage)
    durable_report(evidence / 'run.json', ledger)
    durable_report(evidence / f"{seal['lot']}-card.json", card)
    durable_report(evidence / 'commercial-review.json', checks)
    (job / 'analysis-evidence.zip').write_bytes(evidence_archive(job))


if __name__ == '__main__':
    main()
