"""Free P109 preflight using the canonical P115 album and saved evidence."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from owner_photo_trial import verified_inputs
from p108_analysis import INTAKE_LIMIT
from p109_economy import COUNT_FIELDS, OUTPUT_LIMIT, TERRA, payload_for, provider, require_rate_check, verified_lineage
from p110_photo_evidence import scan
from p114_economy_prep import prepare
from terra_live_plan import cost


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


def prepare_hold(directory, plan, work, *, role_overrides=None):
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
    preferred = [slot for slot in slots if slot not in roles][:1]
    for names in ({'markings'}, {'scale', 'display'}, {'ruler'}, {'defect'}):
        match = next((slot for slot in slots if roles.get(slot) in names), None)
        if match is not None and match not in preferred:
            preferred.append(match)
    for slot in reviewed:
        if slot not in preferred and len(preferred) < 8:
            preferred.append(slot)
    plan = plan | {'worker': slots, 'technical': [slot for slot in slots if slot in roles], 'roles': roles}
    pack = work / 'optimized'
    receipt = prepare(directory, pack, audit, preferred, photo_plan=plan)
    archive = pack / 'candidate.zip'
    seal, lineage = verified_lineage(archive, directory / 'originals.zip',
                                     json.loads((pack / 'lineage-map.json').read_bytes()), source_max_frames=INTAKE_LIMIT)
    with TemporaryDirectory(dir=work) as tmp:
        checked, paths = verified_inputs(archive, Path(tmp))
        if checked != seal:
            raise ValueError('P115_HYBRID_CANDIDATE_CHANGED')
        payload = payload_for(paths)
    return Prepared(payload, lineage, receipt | {
        'hold_sha256': lineage['source']['archive_sha256'],
        'hold_photos': len(lineage['source']['photo_sha256']), 'budget_reserved': False,
        'role_overrides': overrides,
        'payload_sha256': sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
    })


def count_receipt(prepared, rate, post):
    require_rate_check(rate, datetime.now(timezone.utc))

    wire = {key: prepared.payload[key] for key in COUNT_FIELDS if key in prepared.payload}
    tokens = post('/responses/input_tokens', wire).get('input_tokens')
    if type(tokens) is not int or tokens <= 0:
        raise ValueError('P115_HYBRID_INVALID_COUNT')
    maximum = cost(TERRA, tokens, OUTPUT_LIMIT, 0)
    return prepared.receipt | {
        'input_tokens': tokens, 'maximum_usd': str(maximum),
        'status': 'OWNER_APPROVAL_REQUIRED' if maximum <= Decimal('0.04') else 'OVER_TARGET',
        'rate': {key: rate[key] for key in ('source', 'model', 'tier', 'input_per_million_usd',
                                            'output_per_million_usd', 'checked_at', 'checked_on') if key in rate},
        'budget_reserved': False,
    }


class CountOnly:
    def __init__(self, key, rates_path):
        self.rates_path = Path(rates_path)
        self._post = provider(key)

    def receipt(self, prepared):
        return count_receipt(prepared, json.loads(self.rates_path.read_bytes()), self._post)
