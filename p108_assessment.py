"""Present existing evidence with provenance and explicit unknowns."""

from listing_review import evidence_value
from market_profit import projection
from listing_review import normalized_claim

DIRECT = {'SELLER_VERIFIED', 'PHOTO_MEASUREMENT', 'PHOTO_OBSERVATION'}
DOCUMENTED = {'CATALOGUE_REFERENCE', 'CORROBORATED_REFERENCE'}


def field_assessment(values, evidence):
    from product_evidence import reviewed_product_type

    assessment = {}
    identity = reviewed_product_type(evidence)
    for field, value in values.items():
        rows = evidence.get(field, [])
        values = value if isinstance(value, list) else [value]
        normalized_values = {normalized_claim(str(candidate)) for candidate in values if candidate is not None}
        supporting = [row for row in rows if normalized_claim(str(row.get('value'))) in normalized_values
                      and row.get('status') in DIRECT | DOCUMENTED]
        if field == 'type' and identity and normalized_claim(identity['type']) in normalized_values:
            supporting.append(identity | {'status': 'CORROBORATED_REFERENCE'})
        kinds = {row['status'] for row in supporting}
        sources = sorted({source['url'] for row in supporting for source in row.get('references', [])
                          if isinstance(source, dict) and isinstance(source.get('url'), str)
                          and source['url'].startswith('https://')})
        assessment[field] = {
            'status': ('DIRECT_EVIDENCE' if kinds & DIRECT else
                       'DOCUMENTED_REFERENCE' if kinds else 'REVIEW'),
            'photos': sorted({photo for row in supporting for photo in row.get('photos', [])
                              if type(photo) is int}),
            'sources': sources,
        }
    return assessment


def manufacturer(evidence):
    return evidence_value(evidence, 'manufacturer', DIRECT | DOCUMENTED)


def profit(values):
    estimates = {}
    for market in ('us', 'ua'):
        result = projection(values, market)
        if result and not result['missing']:
            estimates[market] = {field: str(result[field]) for field in ('net', 'margin')
                                 if result[field] is not None}
    return {'status': 'ESTIMATE' if len(estimates) == 2 else 'REVIEW', 'markets': estimates}


def measurement_references(reference, measured, evidence, card):
    """Return documentary and analog values separately from measurements."""
    import re
    from decimal import Decimal

    output = {'catalogue': {}, 'analogs': {}, 'photo_evidence': {}}
    keys = ('length_cm', 'width_cm', 'height_cm', 'weight_kg')
    if reference.get('status') == 'DOCUMENTED_MODEL_REFERENCE':
        text = reference['catalogue_attributes']
        # Only standalone measurements of a documented model; do not parse
        # packaging dimensions, electrical ratings, or incidental numbers.
        for segment in map(str.strip, text.split(';')):
            axes = re.fullmatch(r'(\d+(?:\.\d+)?)\s*×\s*(\d+(?:\.\d+)?)(?:\s*×\s*(\d+(?:\.\d+)?))?\s*mm(?: board)?', segment)
            mass = re.fullmatch(r'(\d+(?:\.\d+)?)\s*g', segment)
            values = ({key: Decimal(value) / 10 for key, value in zip(keys, axes.groups()) if value}
                      if axes else {'weight_kg': Decimal(mass[1]) / 1000} if mass else {})
            for key, value in values.items():
                if value > 0:
                    # Catalogue axes may follow a different orientation convention.
                    output['catalogue'][key] = {'value': str(value), 'source': reference['source'],
                                                'status': 'REFERENCE_ONLY'}
    # Independence, comparable size anchors and consensus are checked by
    # the existing analog resolver upstream. These results remain estimates.
    physical = card.get('measurement') or {}
    analog = physical.get('shipping_analog_estimate') or {}
    if not analog and (card.get('identification') or card.get('market')):
        from app import _p069_shipping_analog_fill

        analog = _p069_shipping_analog_fill(physical, card.get('identification', ''),
                                           card.get('market', '')).get('shipping_analog_estimate') or {}
    if analog.get('basis') == 'TWO_REPORTED_CLOSED_SIZE_MATCHING_ANALOGS':
        sources = analog.get('sources') or []
        if len({source.get('host') for source in sources if source.get('host')}) >= 2:
            output['analogs'] = {key: value for key, value in analog.get('ranges', {}).items()
                                 if key in keys and measured.get(key) is None}
            if output['analogs']:
                output['analog_sources'] = [row['url'] for row in sources if row.get('url', '').startswith('https://')]
                output['analog_status'] = 'SHIPPING_REFERENCE_REVIEW'
    for key in keys:
        photos = sorted({slot for row in evidence.get(key, [])
                         if row.get('status') == 'PHOTO_MEASUREMENT' and row.get('value') == measured.get(key)
                         and measured.get(key) is not None for slot in row.get('photos', [])
                         if type(slot) is int})
        if photos:
            output['photo_evidence'][key] = photos
    return output


def visible_defects(evidence):
    """Distinct visible defects can coexist. Disputed observations need review."""
    rows = evidence.get('defect', [])
    disputed = {normalized_claim(str(row['value'])) for row in rows if row['status'] == 'CONTESTED'}
    confirmed = {}
    for row in rows:
        key = normalized_claim(str(row['value']))
        if key and key not in disputed and row['status'] in {'PHOTO_OBSERVATION', 'SELLER_VERIFIED'}:
            confirmed.setdefault(key, row['value'])
    return list(confirmed.values()) or None
