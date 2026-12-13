"""Free P109 preflight using the canonical P115 album and saved evidence."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from owner_photo_trial import verified_inputs
from p108_analysis import INTAKE_LIMIT
from p109_economy import COUNT_FIELDS, OUTPUT_LIMIT, TERRA, payload_for, require_rate_check, verify_lineage_records
from p110_photo_evidence import scan
from p114_economy_prep import prepare
from s1_acceptance import StopRun
from terra_live_plan import API, cost


@dataclass(frozen=True)
class Prepared:
    payload: dict
    lineage: dict
    receipt: dict


ROLE_LABELS = {
    'product': 'Товар', 'markings': 'Маркування', 'scale': 'Ваги',
    'display': 'Дисплей', 'ruler': 'Лінійка', 'defect': 'Дефект',
    'service': 'Службовий кадр',
}


def prepare_hold(directory, plan, work, *, role_overrides=None, legacy_fixture=False):
    audit = scan(directory / 'originals.zip', ocr=False)
    roles = dict(plan['roles'])
    commercial = directory / 'commercial.json'
    if commercial.is_file():
        for lead in (json.loads(commercial.read_bytes()).get('research') or {}).get('marking_review', []):
            for slot in lead.get('photos', []):
                if slot in plan['worker'] and slot not in roles:
                    roles[slot] = 'markings'
    for frame in audit['frames']:
        slot = frame['photo']
        if slot not in roles and frame['instrument_hint']:
            roles[slot] = frame['instrument_hint']
    overrides = role_overrides or {}
    frame_count = len(audit['frames'])
    if any(not isinstance(index, str) or not index.isascii() or not index.isdecimal()
           or not 1 <= int(index) <= frame_count or str(int(index)) != index
           or role not in ROLE_LABELS for index, role in overrides.items()):
        raise ValueError('P115_HYBRID_INVALID_ROLE')
    for index, role in overrides.items():
        if role == 'product':
            roles.pop(int(index), None)
        else:
            roles[int(index)] = role
    reviewed = [int(index) for index, role in overrides.items() if role != 'service']
    slots = [slot for slot in dict.fromkeys([*reviewed, *plan['worker']])
             if roles.get(slot) != 'service']
    preferred = priorities(slots, roles, reviewed)
    plan = plan | {'worker': slots, 'technical': [slot for slot in slots if slot in roles], 'roles': roles}
    pack = work / 'optimized'
    if legacy_fixture:
        receipt = prepare(directory, pack, audit, preferred, photo_plan=plan)
    else:
        from p1188_photo_quality import choose

        quality_roles = {slot: 'scale' if role == 'display' else role for slot, role in roles.items()}
        quality = choose(directory / 'originals.zip', audit['seal'], quality_roles, slots)
        plan = plan | {'roles': quality_roles, 'technical': [slot for slot in quality_roles
                if quality_roles[slot] != 'product'], 'vision_quality': quality}
        receipt = prepare(directory, pack, audit, preferred, photo_plan=plan, selected_indices=quality['selected'])
        receipt['vision_quality'] = quality
    return build_payload(pack, audit['seal'], receipt, overrides, work)


def priorities(slots, roles, reviewed):
    preferred = [slot for slot in slots if slot not in roles][:1]
    for names in ({'markings'}, {'scale', 'display'}, {'ruler'}, {'defect'}):
        match = next((slot for slot in slots if roles.get(slot) in names), None)
        if match is not None and match not in preferred:
            preferred.append(match)
    for slot in reviewed:
        if slot not in preferred and len(preferred) < 8:
            preferred.append(slot)
    return preferred


def rebuild_counted(directory, quote, work):
    """Recreate the exact counted frames without reranking or rescanning photos."""
    source, _ = verified_inputs(directory / 'originals.zip', max_frames=INTAKE_LIMIT)
    if source['archive_sha256'] != quote['hold_sha256']:
        raise ValueError('Counted HOLD changed')
    slots = quote['source_indices']
    roles = {int(key): value for key, value in quote['source_roles'].items() if value != 'product'}
    overrides = quote['role_overrides']
    reviewed = [int(index) for index, role in overrides.items() if role != 'service']
    plan = {'hold_archive_sha256': source['archive_sha256'], 'worker': slots,
            'technical': [slot for slot in slots if slot in roles], 'roles': roles}
    quality = quote.get('vision_quality')
    if quality:
        plan['vision_quality'] = quality
    pack = work / 'optimized'
    receipt = prepare(directory, pack, {'seal': source}, priorities(slots, roles, reviewed),
                      photo_plan=plan, selected_indices=slots)
    prepared = build_payload(pack, source, receipt, overrides, work)
    if any(prepared.receipt[field] != quote[field]
           for field in ('hold_sha256', 'candidate_sha256', 'payload_sha256')):
        raise ValueError('Counted package changed')
    return prepared


def build_payload(pack, source, receipt, overrides, work):
    archive = pack / 'candidate.zip'
    mapping = json.loads((pack / 'lineage-map.json').read_bytes())
    with TemporaryDirectory(dir=work) as tmp:
        checked, paths = verified_inputs(archive, Path(tmp))
        _, lineage = verify_lineage_records(checked, source, mapping)
        payload = payload_for(paths)
    return Prepared(payload, lineage, receipt | {
        'hold_sha256': lineage['source']['archive_sha256'],
        'hold_photos': len(lineage['source']['photo_sha256']), 'budget_reserved': False,
        'role_overrides': overrides,
        'payload_sha256': payload_digest(payload),
    })


def payload_digest(payload):
    return sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def exact_count(prepared, post):
    if (payload_digest(prepared.payload) != prepared.receipt['payload_sha256']
            or prepared.payload.get('model') != TERRA or 'tools' in prepared.payload):
        raise ValueError('P115_HYBRID_PAYLOAD_MISMATCH')
    wire = {key: prepared.payload[key] for key in COUNT_FIELDS if key in prepared.payload}
    tokens = post('/responses/input_tokens', wire).get('input_tokens')
    if type(tokens) is not int or tokens <= 0:
        raise ValueError('P115_HYBRID_INVALID_COUNT')
    return tokens


def priced_receipt(prepared, rate, tokens):
    maximum = cost(TERRA, tokens, OUTPUT_LIMIT, 0)
    return prepared.receipt | {
        'input_tokens': tokens, 'maximum_usd': str(maximum),
        'status': 'OWNER_APPROVAL_REQUIRED' if maximum <= Decimal('0.04') else 'OVER_TARGET',
        'rate': {key: rate[key] for key in ('source', 'model', 'tier', 'input_per_million_usd',
                                            'output_per_million_usd', 'checked_at', 'checked_on') if key in rate},
        'budget_reserved': False,
    }


def count_receipt(prepared, rate, post):
    require_rate_check(rate, datetime.now(timezone.utc))
    return priced_receipt(prepared, rate, exact_count(prepared, post))


class CountOnly:
    def __init__(self, key, rates_path=None):
        if not key or not key.strip():
            raise ValueError('P115_COUNT_KEY_MISSING')
        self._key = key
        self.rates_path = Path(rates_path) if rates_path else None

    def post_count(self, path, wire):
        if path != '/responses/input_tokens':
            raise ValueError('P115_COUNT_ENDPOINT_DENIED')
        with requests.post(API + '/responses/input_tokens', json=wire,
                           headers={'Authorization': 'Bearer ' + self._key},
                           allow_redirects=False, timeout=(5, 45)) as response:
            if response.status_code != 200:
                raise StopRun('P115_COUNT_PROVIDER_HTTP_' + str(response.status_code))
            return response.json()

    def receipt(self, prepared):
        tokens = exact_count(prepared, self.post_count)
        try:
            rate = json.loads(self.rates_path.read_bytes()) if self.rates_path else {}
            require_rate_check(rate, datetime.now(timezone.utc))
        except (OSError, ValueError, StopRun):
            return prepared.receipt | {
                'input_tokens': tokens, 'status': 'COUNTED_RATE_UNVERIFIED',
                'budget_reserved': False,
            }
        return priced_receipt(prepared, rate, tokens)
