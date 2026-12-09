"""Evidence-gated enrichment shared by the permanent P115 worker and card import."""
from datetime import date
import os
import re

from commercial_evidence import ResearchCache, audit as commercial_audit, shipping_review
from listing_review import hold_seo_preview
from p108_assessment import measurement_references
from p111_research import photo_audit_leads
from p112_commercial import provisional_shipping
from p113_card import estimate_commercial, structure, taxonomy
from p114_recognition import catalogue_photo_leads, field_estimates, repeated_markings


def research(directory, case, album, current):
    identity = card_identity(current)
    summary = photo_audit_leads(album, case['photo_sha256'])
    summary.update(ocr_available=album.get('ocr_available'), ocr_attempts=album.get('ocr_attempts'))
    catalogue = catalogue_photo_leads(album)
    reference = catalogue[0]['reference'] if len(catalogue) == 1 else {}
    candidate = {key: reference[value] for key, value in (
        ('type', 'object_type'), ('brand', 'brand'), ('model', 'model'))} if reference else {}
    if any(identity.get(key) and identity[key].casefold() != value.casefold() for key, value in candidate.items()):
        candidate = {}
    # Search the prior authenticated product identity before falling back to catalogue OCR
    # matches or a decoded GTIN. Never publish raw OCR or seller form text to providers.
    gtin = summary['queries'][0]['value'] if len(summary['queries']) == 1 else ''
    known = verified_search_phrase(current)
    phrase = known or ' '.join(filter(None, (candidate.get('brand'), candidate.get('model')))) or gtin
    online = os.environ.get('LOTNEXO_FREE_RESEARCH', '1') == '1'
    report = commercial_audit(
        {'lot': case['lot']},
        {'recognition': {'type': phrase}, 'attributes': {}},
        {'metered_usd': '0'},
        {'photo_audit': album, 'bound_photo_sha256': case['photo_sha256']},
        ResearchCache(directory / 'research.db'), today=date.today(), online=online and bool(phrase),
    )
    selected = {key: report[key] for key in (
        'source_plan', 'regional_queries', 'archive_search', 'catalogue_fallback', 'alternative_catalogue',
        'visual_listing_leads', 'visual_candidates', 'cached_source_leads')}
    selected.update(photo_audit=summary, catalogue_photo_leads=catalogue, marking_review=repeated_markings(album))
    return {'research': selected, 'candidate': candidate, 'reference': reference if candidate else {},
            'photo_matches': catalogue[0]['photos'] if candidate else [],
            'commercial': {key: report[key] for key in ('valuation', 'market_comparison', 'customs')},
            'category': taxonomy(phrase) if online and phrase else None}


def card_identity(card):
    values = (card.get('fields') or {}) | (card.get('owner_fields') or {})
    return {key: value for key, value in values.items() if isinstance(value, str) and value.strip()}


def verified_search_phrase(card):
    fields = card.get('fields') or {}
    proof = card.get('field_assessment') or {}
    values = {}
    for name in ('brand', 'model', 'type'):
        value = fields.get(name)
        assessment = proof.get(name) or {}
        if (isinstance(value, str) and re.fullmatch(r"[\w .,'&()/+-]{2,80}", value)
                and (assessment.get('status') == 'DOCUMENTED_REFERENCE' or
                     (name != 'model' and assessment.get('status') == 'DIRECT_EVIDENCE'))):
            values[name] = value
    if 'brand' in values and 'model' in values:
        return ' '.join(dict.fromkeys(values.values()))[:160]
    return values.get('type', '')


def apply_research(card, discovery):
    from app import _p083_compliance

    findings = discovery['research']
    card.setdefault('research', {}).update(findings)
    identity = card_identity(card)
    candidate, reference = discovery['candidate'], discovery['reference']
    # Owner input can change while research is queued.
    conflict = any(identity.get(key) and identity[key].casefold() != value.casefold()
                   for key, value in candidate.items())
    if candidate and not conflict:
        estimates = card.setdefault('estimates', {})
        for key, value in candidate.items():
            if not identity.get(key):
                estimates[key] = {'value': value, 'status': 'CATALOGUE_ESTIMATE',
                                  'source': reference['source'], 'photos': discovery['photo_matches']}
        if not card.get('manufacturer_reference', {}).get('source'):
            card['manufacturer_reference'] = reference
        measurements = card.setdefault('measurement_references', {})
        documented = measurement_references(reference, {}, {}, {})['catalogue']
        for key, value in documented.items():
            measurements.setdefault('catalogue', {}).setdefault(key, value)

    evidence = {key: [{'value': value, 'status': 'SELLER_VERIFIED'}]
                for key, value in (card.get('owner_fields') or {}).items() if isinstance(value, str) and value}
    seo = card.setdefault('seo', {})
    if identity.get('type') and not seo.get('title'):
        card['seo'] = hold_seo_preview({'type': identity['type'], 'fields': evidence}) or seo

    commercial = card.setdefault('commercial', {})
    suggestion = discovery.get('category')
    if suggestion and commercial.get('category', {}).get('status') != 'TAXONOMY_MATCH':
        commercial['category'] = suggestion
    verified = (card.get('research') or {}).get('verified_analogues') or {}
    analogues = card.setdefault('measurement_references', {}).setdefault('analogs', {})
    for field, value in (verified.get('measurements') or {}).items():
        source = next((url for url in value.get('sources', []) if isinstance(url, str) and url.startswith('https://')), None)
        analogues.setdefault(field, value | {'source': source})

    draft = {'title': (card.get('seo') or {}).get('title'), 'description': (card.get('seo') or {}).get('description'),
             'primary_type': identity.get('type') or candidate.get('type'), 'confirmed_material': identity.get('material'),
             'condition_note': identity.get('condition'), 'customs_review': commercial.get('customs'), 'hold_preview': True}
    local_compliance = _p083_compliance(draft)
    compliance = commercial.get('compliance') or {}
    if compliance.get('status') != 'BLOCK' and (not compliance or local_compliance['status'] == 'BLOCK'):
        commercial['compliance'] = local_compliance
    if commercial['compliance'].get('status') == 'BLOCK':
        card['status'] = 'BLOCK'
    if not commercial.get('shipping') and card.get('status') != 'BLOCK':
        owner_inputs = card.get('owner_inputs') or {}
        package = {name: {'value': value, 'status': 'SELLER_VERIFIED'} for name, value in owner_inputs.items()}
        commercial['shipping'] = provisional_shipping(shipping_review(package, draft), package)

    commercial.setdefault('category', {'status': 'REVIEW'})
    discovered = discovery.get('commercial') or {}
    # A fresh discovery may lack verified sold prices or legal classification.
    # Preserve verified values and previous market/cost provenance.
    commercial.setdefault('valuation', discovered.get('valuation') or {'status': 'NEEDS_SALE_SCOPE', 'price': None})
    commercial.setdefault('market_comparison', discovered.get('market_comparison') or {'status': 'NEEDS_SALE_SCOPE'})
    commercial.setdefault('customs', discovered.get('customs') or {'status': 'UNVERIFIED', 'candidates': []})
    commercial.setdefault('profit', {'status': 'REVIEW', 'markets': {}})
    estimate_commercial(field_estimates(structure(card)))
    return card
