"""Public discovery and evidence-gated comparable research for arbitrary products."""

from collections import defaultdict
from decimal import Decimal
from urllib.parse import quote, urlencode, urlsplit
import json
import re

import requests

from market_profit import amount
from product_codes import canonical_gtin
from product_semantics import compare, model_key


UKRAINIAN_TERMS = {
    'shoulder boards': 'погони', 'epaulettes': 'погони', 'military': 'військові',
    'film camera': 'плівковий фотоапарат', 'camera': 'фотоапарат', 'lens': 'об’єктив',
    'single-board computer': 'одноплатний комп’ютер', 'wristwatch': 'наручний годинник',
    'watch': 'годинник', 'teapot': 'чайник', 'figurine': 'статуетка', 'trading cards': 'колекційні картки',
    'storage box': 'скринька', 'toy': 'іграшка', 'plate': 'тарілка', 'radio': 'радіоприймач',
}


def ukrainian_query(phrase):
    text = phrase.casefold()
    localized = []
    for term, translated in UKRAINIAN_TERMS.items():
        if re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text):
            localized.append(translated)
            text = re.sub(r'(?<!\w)' + re.escape(term) + r'(?!\w)', ' ', text)
    native = re.findall(r"[а-яіїєґ][а-яіїєґ’'-]+", text)
    identifiers = [word for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]{1,23}", phrase)
                   if re.search('[A-Za-z]', word) and re.search('[0-9]', word)]
    return ' '.join(dict.fromkeys([*localized[:2], *native[:4], *identifiers[:2]]))[:96]


def regional_queries(phrase):
    if not phrase:
        return []
    query = phrase[:160]
    ua_query = ukrainian_query(query)
    return [
        {'region': 'US', 'provider': 'Met', 'url':
         'https://www.metmuseum.org/art/collection/search?' + urlencode({'q': query})},
        {'region': 'US', 'provider': 'eBay completed search', 'url':
         'https://www.ebay.com/sch/i.html?' + urlencode({'_nkw': query, 'LH_Sold': 1, 'LH_Complete': 1})},
        {'region': 'EU', 'provider': 'Europeana', 'url':
         'https://www.europeana.eu/en/search?' + urlencode({'query': query})},
        {'region': 'UA', 'provider': 'OLX asking prices', 'url':
         'https://www.olx.ua/uk/list/q-' + quote('-'.join(ua_query.split()), safe='') + '/'},
        {'region': 'UA', 'provider': 'Violity auction search', 'url':
         'https://violity.com/ua/search/result?' + urlencode({'q': ua_query})},
    ][:5 if ua_query else 3]


def met_discovery(phrase, *, get=requests.get):
    """One bounded no-key US catalogue search. Search hits are leads."""
    if not phrase:
        return {'status': 'NOT_APPLICABLE', 'urls': []}
    try:
        with get('https://collectionapi.metmuseum.org/public/collection/v1/search',
                 params={'q': phrase[:160]}, stream=True, timeout=(4, 8), allow_redirects=False) as reply:
            if reply.status_code != 200:
                return {'status': f'HTTP_{reply.status_code}', 'urls': []}
            data = bytearray()
            for chunk in reply.iter_content(4096):
                data.extend(chunk)
                if len(data) > 64_000:
                    return {'status': 'RESPONSE_TOO_LARGE', 'urls': []}
            identifiers = json.loads(data).get('objectIDs') or []
        urls = [f'https://www.metmuseum.org/art/collection/search/{item}'
                for item in identifiers[:8] if type(item) is int and item > 0]
        return {'status': 'DISCOVERY_ONLY', 'urls': urls}
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        return {'status': 'UNAVAILABLE', 'urls': []}


def key(text):
    return ' '.join(str(text or '').split()).casefold()


def compare_verified_analogues(rows, subject, photo_hashes):
    """Keep model references, specimen evidence, and estimates distinct."""
    accepted, rejected = [], 0
    measures = defaultdict(dict)
    identity = (key(subject.get('brand')), model_key(subject.get('model')))
    seen = set()
    for row in rows[:40]:
        try:
            url = urlsplit(row['url'])
            host = (url.hostname or '').removeprefix('www.')
            if url.scheme != 'https' or not host or url.username or url.password or url.port not in (None, 443):
                raise ValueError
            source_id = key(row['source_object_id'])
            if (not source_id or source_id in seen or
                    row.get('provenance') != 'INDEPENDENT_REVIEW' or row.get('contradictions')):
                raise ValueError
            exact_photo = bool(row.get('asset_sha256') and row['asset_sha256'] in photo_hashes)
            exact_model = (all(identity) and identity == (key(row.get('brand')), model_key(row.get('model')))
                           and row.get('variant_verified') is True and row.get('quantity') == 1)
            type_relation = compare(subject.get('type'), row.get('type'),
                                    left_model=subject.get('model'), right_model=row.get('model'))
            if type_relation in {'MODEL_CONFLICT', 'RELATED_CATEGORY', 'DISTINCT'}:
                raise ValueError
            if not (exact_photo or exact_model):
                raise ValueError
        except (ValueError, TypeError, KeyError):
            rejected += 1
            continue
        seen.add(source_id)
        accepted.append({'url': row['url'], 'match': 'EXACT_PHOTO' if exact_photo else 'EXACT_VARIANT',
                         'type_relation': type_relation})
        if row.get('measurement_basis') != 'ITEM_ONLY':
            continue
        for name in ('length_cm', 'width_cm', 'height_cm', 'weight_kg'):
            value = amount((row.get('measurements') or {}).get(name))
            if value and value <= (100 if name == 'weight_kg' else 1000):
                measures[name].setdefault(host, (value, row['url']))
    references = {}
    for name, values in measures.items():
        if len(values) < 2:
            continue
        points = [value for value, _ in values.values()]
        low, high = min(points), max(points)
        floor = Decimal('0.003' if name == 'weight_kg' else '0.1')
        if high - low <= max(floor, low * Decimal('0.10')):
            references[name] = {'low': str(low), 'high': str(high), 'independent_hosts': sorted(values),
                                'sources': [values[host][1] for host in sorted(values)]}
    return {'status': 'REFERENCE_ONLY' if references else 'REVIEW', 'matched': accepted,
            'rejected': rejected, 'measurements': references}


def evidence_phrase(identity, evidence):
    """Use visible typed identifiers and bounded descriptions as search terms."""
    tokens = []
    for field in ('marking', 'feature', 'symbol'):
        for row in evidence.get(field, []):
            value = str(row.get('value', '')).strip()
            # Exclude serial numbers and raw OCR from external lookup.
            if (row.get('status') == 'PHOTO_OBSERVATION' and row.get('photos')
                    and (field != 'marking' or row.get('marking_kind') == 'MODEL_NUMBER')
                    and re.fullmatch(r"[\w .,'&:/-]{3,90}", value, re.UNICODE)):
                tokens.append(value)
    return ' '.join(dict.fromkeys([identity, *tokens[:3]])).strip()[:160]


def visual_search_plan(identity, evidence):
    """Search observed motifs, model markings, and visible numbered sequences separately."""
    candidates = []
    for field in ('marking', 'feature', 'symbol'):
        for row in evidence.get(field, []):
            value = str(row.get('value', '')).strip()
            if (row.get('status') != 'PHOTO_OBSERVATION' or not row.get('photos')
                    or not re.fullmatch(r"[\w .,'&:/-]{3,90}", value)):
                continue
            if field == 'marking' and row.get('marking_kind') != 'MODEL_NUMBER':
                continue
            candidates.append({'phrase': f'{identity} {value}'.strip()[:160],
                               'kind': 'MODEL_NUMBER' if field == 'marking' else 'VISIBLE_FEATURE',
                               'photos': row['photos']})
    # Distinct printed numbers distinguish variants only with a shared visual cue.
    features = [row for row in candidates if row['kind'] == 'VISIBLE_FEATURE']
    numbered = [row for row in features if re.search(r'\b(?:numbered|numbers|numbering)\b', row['phrase'], re.I)]
    motif = next((row for row in features if row not in numbered), None)
    focused = []
    if motif and numbered:
        for number in dict.fromkeys(re.findall(r'(?<![\w-])\d{1,3}(?![\w-])',
                                               numbered[0]['phrase'].removeprefix(identity.strip()))):
            focused.append({'phrase': f'"{number}" {motif["phrase"]}'[:160],
                            'kind': 'NUMBER_AND_VISUAL_FEATURE',
                            'photos': sorted(set(motif['photos']) | set(numbered[0]['photos']))})
            if len(focused) == 4:
                break
    return list({row['phrase'].casefold(): row for row in candidates[:6] + focused}.values())


def photo_audit_leads(audit, photo_hashes):
    if not audit:
        return {'status': 'NOT_PROVIDED', 'queries': [], 'frames_reviewed': 0}
    frames = audit.get('frames') or []
    if (audit.get('seal', {}).get('photo_sha256') != photo_hashes
            or [row.get('photo') for row in frames] != list(range(1, len(photo_hashes) + 1))):
        raise ValueError('P111_PHOTO_AUDIT_SCOPE_MISMATCH')
    queries = []
    seen = set()
    for row in audit.get('barcode_queries', [])[:12]:
        code = row.get('code')
        slots = row.get('photos') or []
        if (canonical_gtin(code) and code not in seen and slots
                and all(type(slot) is int and 1 <= slot <= len(frames)
                        and code in frames[slot - 1].get('barcode_candidates', []) for slot in slots)):
            seen.add(code)
            queries.append({'kind': 'GTIN', 'value': code, 'photos': slots, 'sources': regional_queries(code)})
    return {'status': 'DISCOVERY_ONLY', 'queries': queries, 'frames_reviewed': len(frames),
            'frames_with_ocr': sum(bool(row.get('ocr_candidates')) for row in frames),
            'instrument_candidates': [row['photo'] for row in frames if row.get('instrument_hint')]}
