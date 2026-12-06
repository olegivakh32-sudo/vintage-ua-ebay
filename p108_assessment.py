"""Present existing evidence with provenance and explicit unknowns."""

from listing_review import evidence_value
from market_profit import projection
from listing_review import normalized_claim

DIRECT = {'SELLER_VERIFIED', 'PHOTO_MEASUREMENT', 'PHOTO_OBSERVATION'}
DOCUMENTED = {'CATALOGUE_REFERENCE', 'CORROBORATED_REFERENCE'}


def field_assessment(values, evidence):
    assessment = {}
    for field, value in values.items():
        rows = evidence.get(field, [])
        supporting = [row for row in rows if value is not None
                      and normalized_claim(str(row.get('value'))) == normalized_claim(str(value))
                      and row.get('status') in DIRECT | DOCUMENTED]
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
