"""Evidence-gated enrichment shared by the permanent P115 worker and card import."""
from datetime import date
from math import isfinite
from threading import Lock
from time import monotonic
from concurrent.futures import ThreadPoolExecutor
import os
import re

from commercial_evidence import ResearchCache, archive_search, catalogue_fallback, query_plan
from commercial_evidence import audit as commercial_audit, shipping_review
from listing_review import export_review, hold_seo_preview
from official_product_sources import manufacturer_reference
from p108_assessment import measurement_references
from product_evidence import PHYSICAL_FIELDS
from p111_research import evidence_phrase, met_discovery, photo_audit_leads
from p11811_search import hypotheses, search
from p115_ocr import runtime as ocr_runtime
from p112_commercial import provisional_shipping
from p113_card import estimate_commercial, structure, taxonomy
from p114_recognition import catalogue_photo_leads, field_estimates, repeated_markings


_probe_lock = Lock()
_probe_until = 0
_probe_results = {}


def component_status(*, probe=False):
    enabled = os.environ.get('LOTNEXO_FREE_RESEARCH', '1') == '1'
    if probe and enabled:
        global _probe_until, _probe_results
        with _probe_lock:
            if monotonic() >= _probe_until:
                phrase = 'Canon AE-1'
                plan = query_plan(phrase)
                with ThreadPoolExecutor(max_workers=3) as executor:
                    archive = executor.submit(archive_search, plan)
                    catalogue = executor.submit(catalogue_fallback, plan)
                    museum = executor.submit(met_discovery, phrase)
                    _probe_results = {'archive': archive.result()['status'],
                                      'wikidata': catalogue.result()['status'],
                                      'met': museum.result()['status']}
                _probe_until = monotonic() + 900
    return {'ocr': ocr_runtime(), 'external_search_enabled': enabled,
            'sources': _probe_results if enabled else {}}


def research(directory, case, album, current):
    identity = card_identity(current)
    summary = photo_audit_leads(album, case['photo_sha256'])
    summary.update({key: album.get(key) for key in ('ocr_available', 'ocr_attempts', 'ocr_failures',
                                                   'frames_with_ocr', 'ocr_diagnostics')})
    readings = {}
    for frame in album['frames']:
        value = frame.get('scale_weight_kg')
        if type(value) in (float, int) and isfinite(value) and value > 0:
            readings.setdefault(value, []).append(frame['photo'])
    if len(readings) == 1:
        value, photos = next(iter(readings.items()))
        summary['scale_weight_estimate'] = {'value': value, 'photos': photos, 'status': 'PHOTO_ESTIMATE'}
    catalogue = catalogue_photo_leads(album)
    unique_lead = catalogue[0] if len(catalogue) == 1 else {}
    reference = unique_lead.get('reference', {}) if unique_lead.get('confidence') == 'CORROBORATED_MARKING' else {}
    candidate = {key: reference[value] for key, value in (
        ('type', 'object_type'), ('brand', 'brand'), ('model', 'model'))} if reference else {}
    if any(identity.get(key) and identity[key].casefold() != value.casefold()
           for key, value in candidate.items() if key != 'type'):
        candidate = {}
    # Search the prior authenticated product identity before falling back to catalogue OCR
    # matches or a decoded GTIN. Never publish raw OCR or seller form text to providers.
    gtin = summary['queries'][0]['value'] if len(summary['queries']) == 1 else ''
    known = verified_search_phrase(current, include_visual=False)
    lead_reference = unique_lead.get('reference', {})
    if any(identity.get(key) and identity[key].casefold() != lead_reference.get(source, '').casefold()
           for key, source in (('brand', 'brand'), ('model', 'model'), ('type', 'object_type'))):
        lead_reference = {}
    phrase = known or ' '.join(filter(None, (lead_reference.get('brand'), lead_reference.get('model')))) or gtin
    saved = current.get('recognition_evidence') or {}
    evidence = {}
    if current.get('hold_archive_sha256') == case.get('archive_sha256') and case.get('archive_sha256'):
        for field in ('marking', 'feature', 'symbol'):
            evidence[field] = [
                row for row in saved.get(field, [])
                if row.get('status') == 'PHOTO_OBSERVATION' and row.get('photos')
                and all(type(index) is int and 1 <= index <= len(case['photo_sha256'])
                        for index in row['photos'])
            ]
    vision = album.get('vision') or {'status': 'DISABLED'}
    visual_phrase = vision.get('type', '') if (
        vision.get('status') == 'DISCOVERY_ONLY' and len(vision.get('photos', [])) >= 2
    ) else ''
    search_phrase = verified_search_phrase(current) if known else phrase or evidence_phrase('', evidence)
    hints = analogue_search_hints(current, known) if (
        case.get('archive_sha256') and current.get('hold_archive_sha256') == case['archive_sha256']) else []
    if search_phrase and hints and len(search_phrase) + len(hints[0]['value']) < 160:
        search_phrase = f"{search_phrase} {hints[0]['value']}"
    from sellable_scope import scope_components

    fields = current.get('fields') or {}
    proof = current.get('field_assessment') or {}
    inventory = scope_components(fields.get('inventory'), len(case['photo_sha256']))
    count = fields.get('item_count')
    scoped = bool(case.get('archive_sha256') and current.get('hold_archive_sha256') == case['archive_sha256']
                  and inventory and all(row['role'] != 'UNKNOWN' for row in inventory)
                  and type(count) is int and count > 0
                  and count == sum(row['quantity'] for row in inventory if row['role'] == 'PRODUCT')
                  and (proof.get('item_count') or {}).get('status') == 'DIRECT_EVIDENCE')
    condition = fields.get('condition') if (proof.get('condition') or {}).get('status') == 'DIRECT_EVIDENCE' else None
    completeness = fields.get('completeness') if (proof.get('completeness') or {}).get('status') == 'DIRECT_EVIDENCE' else None
    online = os.environ.get('LOTNEXO_FREE_RESEARCH', '1') == '1'
    report = commercial_audit(
        {'lot': case['lot'], 'review_card': {'evidence': evidence},
         'condition': condition, 'completeness': completeness, 'sellable_scope': inventory if scoped else None},
        {'recognition': {'type': search_phrase}, 'attributes': {}},
        {'metered_usd': '0'},
        {'photo_audit': album, 'bound_photo_sha256': case['photo_sha256'],
         'sale_scope_verified': scoped, 'sale_quantity': count if scoped else None,
         'sale_identity': known, 'discovery_identity': visual_phrase},
        ResearchCache(directory / 'research.db'), today=date.today(), online=online and bool(search_phrase or visual_phrase),
    )
    selected = {key: report[key] for key in (
        'source_plan', 'regional_queries', 'archive_search', 'catalogue_fallback', 'alternative_catalogue',
        'visual_listing_leads', 'observed_offers', 'visual_candidates', 'cached_source_leads', 'visual_search_plan')}
    if not online or not (search_phrase or visual_phrase):
        reason = 'DISABLED_BY_CONFIGURATION' if not online else 'NO_VERIFIED_QUERY'
        for key in ('archive_search', 'catalogue_fallback'):
            selected[key] = {'status': reason, 'urls': []}
    # Include authenticated manufacturer and validated OCR catalogue/GTIN signals.
    queries = hypotheses(known or phrase, evidence, fields, proof)
    ocr_query = ' '.join(filter(None, (lead_reference.get('brand'), lead_reference.get('model')))) or gtin
    if ocr_query and ocr_query.casefold() not in {row['query'].casefold() for row in queries}:
        queries.append({'kind': 'ocr_catalogue', 'query': ocr_query})
    selected['search_hypotheses'] = queries
    selected['hypothesis_sources'] = search(queries, online=online)
    selected.update(vision=vision, analogue_search_hints=hints, photo_audit=summary, catalogue_photo_leads=catalogue, marking_review=repeated_markings(album))
    from p115_ebay_metadata import automatic_category, evidence_product_type, verify_specifics
    from requests import RequestException

    from catalog_policy import p115_category_type

    category_phrase = p115_category_type(evidence_product_type(current) or phrase)
    suggestion = taxonomy(category_phrase) if online and category_phrase else None
    metadata = None
    if suggestion and (current.get('commercial') or {}).get('category', {}).get('status') != 'TAXONOMY_MATCH':
        try:
            candidate_metadata = automatic_category(current, suggestion)
            if candidate_metadata:
                metadata = verify_specifics(current, candidate_metadata)
        except (ValueError, KeyError, TypeError, RequestException):
            pass
    return {'ebay_metadata': metadata, 'ebay_type': evidence_product_type(current), 'research': selected, 'candidate': candidate, 'reference': reference if candidate else {},
            'photo_matches': catalogue[0]['photos'] if candidate else [],
            'commercial': {key: report[key] for key in ('valuation', 'market_comparison', 'customs')},
            'category': suggestion}


def card_identity(card):
    values = (card.get('fields') or {}) | (card.get('owner_fields') or {})
    return {key: value for key, value in values.items() if isinstance(value, str) and value.strip()}


def analogue_search_hints(card, identity):
    """Repeated claims in distinct offers may guide discovery, never populate fields."""
    from datetime import datetime, timedelta, timezone

    matches = (card.get('commercial') or {}).get('ebay_analogues') or {}
    if not identity or matches.get('query') != identity:
        return []
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(matches['checked_at'])
    except (KeyError, TypeError, ValueError):
        return []
    if not timedelta(0) <= age <= timedelta(hours=24):
        return []
    candidates = {}
    accepted = {'material', 'country of origin', 'country/region of manufacture', 'era', 'period', 'model'}
    for offer in matches.get('offers', [])[:12]:
        if offer.get('quantity_match') == 'CONFLICT' or offer.get('conflicts'):
            continue
        url = offer.get('url', '')
        if not re.fullmatch(r'https://www\.ebay\.com/itm/[0-9]{9,15}', url):
            continue
        for row in offer.get('specifics', [])[:24]:
            name, value = row['name'].casefold(), row['value'].strip()
            if name not in accepted or not re.fullmatch(r"[\w .,'&-]{3,48}", value):
                continue
            entry = candidates.setdefault((name, value.casefold()), {'field': name, 'value': value, 'urls': set()})
            entry['urls'].add(url)
    eligible = [entry | {'urls': sorted(entry['urls']), 'status': 'DISCOVERY_ONLY'}
                for entry in candidates.values() if len(entry['urls']) >= 2]
    return sorted(eligible, key=lambda entry: (-len(entry['urls']), entry['field'], entry['value']))[:4]


def verified_search_phrase(card, *, include_visual=True):
    from catalog_policy import p115_category_type

    fields = card.get('fields') or {}
    proof = card.get('field_assessment') or {}
    values = {}
    for name in ('brand', 'model', 'type'):
        value = fields.get(name)
        assessment = proof.get(name) or {}
        if (isinstance(value, str) and re.fullmatch(r"[\w .,'&()/+-]{2,80}", value)
                and (assessment.get('status') == 'DOCUMENTED_REFERENCE' or
                     (name != 'model' and assessment.get('status') == 'DIRECT_EVIDENCE'))):
            values[name] = p115_category_type(value) if name == 'type' else value
    if not values.get('type') and not {'brand', 'model'} <= values.keys():
        return ''
    terms = list(dict.fromkeys(values.values()))
    if include_visual:
        from p115_ebay_metadata import visual_category_facts

        material = fields.get('material')
        if (isinstance(material, str) and re.fullmatch(r"[\w -]{3,24}", material)
                and (proof.get('material') or {}).get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')):
            terms.append(material)
        purpose = fields.get('purpose')
        facts = visual_category_facts(card)[:2]
        if (isinstance(purpose, str) and re.fullmatch(r"[\w .,'&()/+-]{2,60}", purpose)
                and (proof.get('purpose') or {}).get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')):
            facts.insert(0, purpose)
        for fact in facts:
            if len(' '.join([*terms, fact])) <= 160 and fact.casefold() not in ' '.join(terms).casefold():
                terms.append(fact)
    return ' '.join(terms)[:160]


def verified_sale(entry):
    return entry.get('status') == 'MEDIAN_COMPLETED_SALES' and bool(entry.get('sales')) and entry.get('price') is not None


def merge_commercial_evidence(commercial, discovered):
    valuation = commercial.setdefault('valuation', {'status': 'NEEDS_SALE_SCOPE', 'price': None})
    fresh = discovered.get('valuation') or {}
    if valuation.get('price') is None and verified_sale(fresh):
        commercial['valuation'] = fresh

    markets = commercial.setdefault('market_comparison', {'status': 'NEEDS_SALE_SCOPE'})
    incoming = discovered.get('market_comparison') or {}
    for key in ('observed_asking', 'completed_discovery'):
        if incoming.get(key):
            markets[key] = incoming[key]
    if markets.get('status') != 'COMPARABLE_GROSS_ITEM_PRICES':
        merged = dict(markets)
        for region in ('US', 'UA'):
            prior = merged.get(region) or {}
            new = incoming.get(region) or {}
            if prior.get('price') is None and verified_sale(new):
                merged[region] = new
        if (incoming.get('status') == 'COMPARABLE_GROSS_ITEM_PRICES'
                and all(verified_sale(incoming.get(region) or {}) and merged.get(region) == incoming[region]
                        for region in ('US', 'UA'))):
            merged.update(incoming)
        elif merged != markets:
            merged['status'] = ('NEEDS_CURRENT_NBU_RATE' if all(
                verified_sale(merged.get(region) or {}) for region in ('US', 'UA'))
                else 'NEEDS_COMPARABLE_SALES')
        active = dict(merged.get('active_asking') or {})
        for region, estimate in (incoming.get('active_asking') or {}).items():
            if (region in ('US', 'UA') and estimate.get('status') == 'ACTIVE_ASKING_ESTIMATE'
                    and not (active.get(region) or {}).get('price')):
                active[region] = estimate
        if active:
            merged['active_asking'] = active
        commercial['market_comparison'] = merged

    customs = commercial.setdefault('customs', {'status': 'UNVERIFIED', 'candidates': []})
    fresh = discovered.get('customs') or {}
    if (customs.get('status') == 'UNVERIFIED' and not customs.get('candidates') and not customs.get('conflicts')
            and fresh.get('status') == 'SOURCE_REVIEW' and (fresh.get('candidates') or fresh.get('conflicts'))):
        commercial['customs'] = fresh


def apply_research(card, discovery):
    from app import _p083_compliance

    findings = discovery['research']
    card.setdefault('research', {}).update(findings)
    identity = card_identity(card)
    estimates = card.setdefault('estimates', {})
    if (estimates.get('weight_kg') or {}).get('status') == 'PHOTO_ESTIMATE' and (
            estimates['weight_kg'].get('method') == 'SCALE_OCR'):
        estimates.pop('weight_kg')
    weight = (findings.get('photo_audit') or {}).get('scale_weight_estimate')
    if weight and not (card.get('fields') or {}).get('weight_kg') and not (card.get('owner_fields') or {}).get('weight_kg'):
        estimates.setdefault('weight_kg', weight | {'method': 'SCALE_OCR'})
    candidate, reference = discovery['candidate'], discovery['reference']
    owner = card.get('owner_fields') or {}
    proof = card.get('field_assessment') or {}
    documented_identity = manufacturer_reference(*(identity.get(key) if (
        owner.get(key) or (proof.get(key) or {}).get('status') in {'DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE'}
    ) else None for key in ('brand', 'model')))
    # Replace a provisional type only when two photo-bound identity fields
    # independently agree with the corroborated model marking and catalogue.
    photo_matches = discovery.get('photo_matches') or []
    current_type = identity.get('type')
    if (current_type and candidate.get('type') and current_type.casefold() != candidate['type'].casefold()
            and not owner.get('type') and (proof.get('type') or {}).get('status') == 'DIRECT_EVIDENCE'
            and reference.get('source') and len(set(photo_matches)) >= 2
            and all(identity.get(key) and candidate.get(key)
                    and identity[key].casefold() == candidate[key].casefold()
                    and (proof.get(key) or {}).get('status') == 'DIRECT_EVIDENCE'
                    for key in ('brand', 'model'))):
        correction = {'value': candidate['type'], 'status': 'CATALOGUE_REFERENCE', 'photos': photo_matches,
                      'references': [{'url': reference['source']}], 'catalogue_photo_match': True}
        rows = card.setdefault('recognition_evidence', {}).setdefault('type', [])
        if correction not in rows:
            rows.append(correction)
        card['fields']['type'] = candidate['type']
        proof['type'] = {'status': 'DOCUMENTED_REFERENCE', 'previous_value': current_type,
                         'source': reference['source']}
        identity = card_identity(card)
        card.pop('seo', None)
    # Owner input can change while research is queued.
    conflict = any(identity.get(key) and identity[key].casefold() != value.casefold()
                   for key, value in candidate.items())
    if candidate and not conflict:
        estimates = card.setdefault('estimates', {})
        for key, value in candidate.items():
            if not identity.get(key):
                estimates[key] = {'value': value, 'status': 'CATALOGUE_ESTIMATE',
                                  'source': reference['source'], 'photos': discovery['photo_matches'],
                                  'confidence': 'CORROBORATED_MARKING'}
    if documented_identity.get('status') == 'DOCUMENTED_MODEL_REFERENCE':
        reference = documented_identity
    elif conflict:
        reference = {}
    if reference:
        if not card.get('manufacturer_reference', {}).get('source'):
            card['manufacturer_reference'] = reference
        measurements = card.setdefault('measurement_references', {})
        documented = measurement_references(reference, {}, {}, {})['catalogue']
        for key, value in documented.items():
            measurements.setdefault('catalogue', {}).setdefault(key, value)

    evidence_status = {
        'DIRECT_EVIDENCE': 'PHOTO_OBSERVATION',
        'DOCUMENTED_REFERENCE': 'CATALOGUE_REFERENCE',
    }
    evidence = {}
    for key, value in (card.get('fields') or {}).items():
        status = evidence_status.get(((card.get('field_assessment') or {}).get(key) or {}).get('status'))
        if status and isinstance(value, str) and value.strip():
            evidence[key] = [{'value': value, 'status': status}]
        elif (status and key in PHYSICAL_FIELDS and type(value) in (int, float)
              and isfinite(value) and value > 0):
            evidence[key] = [{'value': value, 'status': 'PHOTO_MEASUREMENT'
                              if status == 'PHOTO_OBSERVATION' else status}]
    for key, value in (card.get('owner_fields') or {}).items():
        if isinstance(value, str) and value.strip():
            evidence[key] = [{'value': value, 'status': 'SELLER_VERIFIED'}]
    seo = card.setdefault('seo', {})
    if evidence.get('type') and not seo.get('title'):
        card['seo'] = hold_seo_preview(export_review(evidence, evidence['type'][0]['value'])) or seo

    commercial = card.setdefault('commercial', {})
    suggestion = discovery.get('category')
    if suggestion and commercial.get('category', {}).get('status') != 'TAXONOMY_MATCH':
        commercial['category'] = suggestion
    if discovery.get('ebay_metadata') and commercial.get('category', {}).get('status') != 'TAXONOMY_MATCH':
        from p115_ebay_metadata import evidence_product_type, specifics_digest, store_checked_category

        metadata = discovery['ebay_metadata']
        if (evidence_product_type(card) == discovery.get('ebay_type')
                and specifics_digest(card) == metadata['specifics_sha256']):
            store_checked_category(card, metadata)
    verified = (card.get('research') or {}).get('verified_analogues') or {}
    analogues = card.setdefault('measurement_references', {}).setdefault('analogs', {})
    for field, value in (verified.get('measurements') or {}).items():
        source = next((url for url in value.get('sources', []) if isinstance(url, str) and url.startswith('https://')), None)
        analogues.setdefault(field, value | {'source': source})

    merge_commercial_evidence(commercial, discovery.get('commercial') or {})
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
    commercial.setdefault('profit', {'status': 'REVIEW', 'markets': {}})
    estimate_commercial(field_estimates(structure(card)))
    return card
