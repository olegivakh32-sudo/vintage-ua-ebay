"""Reconcile evidence accepted by the existing Vision, OCR and catalogue validators."""

from collections import defaultdict
from math import isclose

from identity_evidence import normalized_claim
from product_evidence import PHYSICAL_FIELDS, concise_type, photo_numbers
from product_semantics import concept_id

IDENTITY_FIELDS = ('type', 'brand', 'model', 'manufacturer', 'material', 'country', 'period', 'condition', 'defect')
DOCUMENTED = {'CATALOGUE_REFERENCE', 'CORROBORATED_REFERENCE'}
WEAK = {'HYPOTHESIS', 'PHOTO_CANDIDATE', 'CONTESTED', 'SHIPPING_ESTIMATE', 'OCR_CATALOGUE_CANDIDATE'}


def _value_key(field, value):
    if field in PHYSICAL_FIELDS:
        try:
            number = float(value)
            return format(number, '.8g') if 0 < number < float('inf') else ''
        except (ValueError, TypeError):
            return ''
    if field == 'type':
        cleaned = concise_type(value)
        concept = concept_id(cleaned)
        if concept:
            return f'concept:{concept}'
        return normalized_claim(cleaned)
    return normalized_claim(str(value))


def _specific_type(groups):
    # Only lexical refinements with a common ending. Never equate competing functions.
    precise = max(groups, key=lambda key: len(key.split()))
    if all(precise == key or precise.endswith(' ' + key) for key in groups):
        return precise
    return None


def _technical_frame(field, value, slots, frames):
    hints = [frames.get(slot, {}) for slot in slots]
    if field != 'weight_kg':
        # The Vision ruler validator checks units and visible endpoints before PHOTO_MEASUREMENT.
        return any(row.get('instrument_hint') == 'ruler' for row in hints), 'RULER_GEOMETRY'
    readings = [row['scale_weight_kg'] for row in hints if row.get('scale_weight_kg')]
    agreement = bool(readings) and all(isclose(value, float(reading), abs_tol=.001, rel_tol=0) for reading in readings)
    reason = 'SCALE_OCR_AGREES' if agreement else 'SCALE_OCR_CONFLICT' if readings else 'NO_SCALE_OCR'
    return agreement, reason


def reconcile(evidence, album, *, owner=None):
    """Return provenance, conflicts and confirmed fields without rewriting the evidence."""
    claims = {}
    owner = owner or {}
    frames = {row['photo']: row for row in album.get('frames', [])}
    count = len(album.get('seal', {}).get('photo_sha256', []))
    for field in (*IDENTITY_FIELDS, *sorted(PHYSICAL_FIELDS)):
        rows = evidence.get(field, [])
        tiers = defaultdict(lambda: defaultdict(list))
        for row in rows:
            value = row.get('value')
            key = _value_key(field, value) if value is not None else ''
            if not key:
                continue
            slots = photo_numbers(row.get('photos') or [], count)
            provenance = row.get('status')
            source = {'value': value, 'status': provenance, 'photos': slots,
                      'references': [ref['url'] for ref in row.get('references', []) if ref.get('url')]}
            tier = 'candidate'
            if provenance == 'SELLER_VERIFIED':
                tier = 'owner'
            elif provenance in DOCUMENTED and source['references'] and not row.get('contradictions'):
                tier = 'exact_catalogue' if row.get('catalogue_photo_match') and slots else 'documented'
            elif provenance == 'PHOTO_OBSERVATION' and slots:
                tier = 'vision'
            elif provenance == 'PHOTO_MEASUREMENT' and slots and field in PHYSICAL_FIELDS:
                verified, reason = _technical_frame(field, float(key), slots, frames)
                source['tech_check'] = reason
                tier = 'instrument' if verified else 'candidate'
            elif provenance not in WEAK and not row.get('contradictions'):
                continue
            tiers[tier][key].append(source)
        if field in owner and (key := _value_key(field, owner[field])) and owner[field] not in (None, '', []):
            tiers['owner'][key].append({'value': owner[field], 'status': 'SELLER_VERIFIED',
                                       'photos': [], 'references': []})
        if not tiers:
            continue
        merged = [item for variants in tiers.values() for sources in variants.values() for item in sources]
        winner = next((tier for tier in ('owner', 'instrument', 'exact_catalogue', 'documented', 'vision')
                       if tiers.get(tier)), None)
        alternatives = {key for variants in tiers.values() for key in variants}
        choices = tiers.get(winner, {})
        # Conflicting documentary identities need review even if one is an exact photo match.
        if winner in {'exact_catalogue', 'documented'}:
            choices = dict(tiers.get('documented', {})) | dict(tiers.get('exact_catalogue', {}))
        key = next(iter(choices)) if len(choices) == 1 else _specific_type(choices) if field == 'type' and choices else None
        ocr_disagrees = any(row['status'] == 'OCR_CATALOGUE_CANDIDATE'
                            and _value_key(field, row['value']) != key for row in merged)
        if (key and winner == 'vision' and (
                (field == 'type' and alternatives - {key} and _specific_type(alternatives) is None)
                or (field in {'brand', 'model'} and ocr_disagrees))):
            # Visual assertions cannot settle competing functions without independent corroboration.
            status, key = 'REVIEW', None
        elif key:
            status = 'CONFIRMED_WITH_ALTERNATIVES' if alternatives - {key} else 'CONFIRMED'
        else:
            status = 'CONFLICT' if len(choices) > 1 or any(
                row.get('tech_check') == 'SCALE_OCR_CONFLICT' for row in merged) else 'REVIEW'
        claims[field] = {'status': status, 'value': choices[key][0]['value'] if key else None,
                         'basis': winner, 'evidence': merged}
    return claims


def attach(card, album):
    """Attach the audit to the same atomically saved commercial card and preserve paid history."""
    from p114_recognition import catalogue_photo_leads

    seal = album.get('seal', {}).get('archive_sha256')
    bound = card.get('hold_archive_sha256')
    if bound and seal != bound:
        raise ValueError('Multisource photo scope mismatch')
    leads = catalogue_photo_leads(album)
    evidence = {field: list(rows) for field, rows in (card.get('recognition_evidence') or {}).items()}
    for lead in leads:
        if lead['confidence'] != 'CORROBORATED_MARKING':
            continue
        reference = lead['reference']
        for field, key in (('type', 'object_type'), ('brand', 'brand'), ('model', 'model')):
            evidence.setdefault(field, []).append({
                'value': reference[key], 'status': 'OCR_CATALOGUE_CANDIDATE', 'photos': lead['photos'],
                'references': [{'url': reference['source']}],
            })
    fields = reconcile(evidence, album, owner=card.get('owner_fields'))
    card['multisource'] = {
        'revision': 1,
        'hold_sha256': card.get('hold_archive_sha256') or album.get('seal', {}).get('archive_sha256'),
        'fields': fields,
        'review_required': [field for field, result in fields.items()
                            if result['status'] in {'REVIEW', 'CONFLICT'}],
        'ocr_catalogue_leads': leads,
        'analogue_review': (card.get('research') or {}).get('verified_analogues') or {},
    }
    return card
