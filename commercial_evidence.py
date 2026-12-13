"""Evidence-only commercial enrichment for isolated owner-photo analysis."""

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from time import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests

from catalog_policy import category_purpose_supported, compatible_category_leaf
from customs_evidence import tariff_candidates
from market_profit import amount
from official_product_sources import manufacturer_reference
from p111_research import compare_verified_analogues, evidence_phrase, met_discovery, photo_audit_leads, regional_queries, ukrainian_query, visual_search_plan
from p112_commercial import provisional_shipping
from p112_visual_search import discover_olx_listings, listing_thumbnails, visual_candidates
from s1_acceptance import durable_report


MARKETS = {
    'catalogue': 'https://www.wikidata.org/w/index.php',
    'archive': 'https://archive.org/search',
    'museum': 'https://www.europeana.eu/en/search',
    'analogue': 'https://www.ebay.com/sch/i.html',
    'us_customs': 'https://rulings.cbp.gov/search',
    'uk_customs': 'https://customs.gov.ua/mitnii-tarif-ukrayini',
}
MEASUREMENTS = ('weight_kg', 'length_cm', 'width_cm', 'height_cm')
DIRECT_MEASUREMENTS = {'PHOTO_MEASUREMENT', 'SELLER_VERIFIED'}


def normalized(value):
    return ' '.join(str(value).casefold().split())


def query_plan(identity, markings=(), brand='', model=''):
    exact = ' '.join(str(value).strip()[:100] for value in (brand, model, *markings[:4]) if value)
    phrase = (exact + ' ' + str(identity)).strip()[:300]
    if not phrase:
        return []
    params = {
        'catalogue': {'search': phrase}, 'archive': {'query': phrase},
        'museum': {'query': phrase}, 'us_customs': {'term': phrase}, 'uk_customs': {}, 'analogue': {'_nkw': phrase, 'LH_Sold': 1, 'LH_Complete': 1},
    }
    if brand and model:
        params['manufacturer'] = {'q': f'"{brand[:100]}" "{model[:100]}" manual catalogue'}
    endpoints = MARKETS | {'manufacturer': 'https://www.google.com/search'}
    return [{'kind': kind, 'url': endpoints[kind] + ('?' + urlencode(query) if query else ''), 'status': 'DISCOVERY_ONLY'} for kind, query in params.items()]


def photo_search_leads(evidence):
    """Use literal card numbers and visible descriptors only as search leads."""
    numbers = []
    descriptors = []
    for row in evidence.get('feature', []):
        if row.get('status') != 'PHOTO_OBSERVATION' or not row.get('photos'):
            continue
        value = str(row.get('value', '')).strip()
        if re.fullmatch(r'(?:Numbered faces|Card numbers): [0-9 ,and]+', value, re.I):
            numbers.extend(re.findall(r'\b[0-9]{1,4}\b', value))
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9 ,'-]{5,90}", value):
            descriptors.append(value)
    codes = list(dict.fromkeys(numbers))[:8]
    if len(codes) < 2:
        return []
    # Search terms remain hypotheses until an exact independent comparison.
    phrase = ' '.join([*descriptors[:1], *codes])[:160]
    return [{'kind': 'photo_marks', 'status': 'DISCOVERY_ONLY',
             'frame_numbers': codes, 'url': 'https://www.ebay.com/sch/i.html?' +
             urlencode({'_nkw': phrase, 'LH_Sold': 1, 'LH_Complete': 1})}]


def urls_from_card(card):
    marker = 'WEB_TOOL_SOURCES_JSON '
    for line in str(card.get('market') or '').splitlines():
        if line.startswith(marker):
            try:
                yield from json.loads(line[len(marker):]).get('urls', ())
            except (ValueError, AttributeError):
                continue


def public_urls(values):
    clean = []
    for value in values:
        if not isinstance(value, str) or len(value) > 2048:
            continue
        try:
            url = urlsplit(value)
            if url.scheme == 'https' and url.hostname and not url.username and not url.password and url.port in (None, 443):
                clean.append(value)
        except ValueError:
            continue
    return sorted(set(clean))


class ResearchCache:
    """Cache only source leads by identity query. Never reuse item-level facts."""

    def __init__(self, path):
        self.path = path
        if path.is_symlink():
            raise ValueError('PRIVATE_CACHE_REQUIRED')
        if not path.exists():
            path.touch(mode=0o600, exist_ok=False)
        if not path.is_file() or path.stat().st_mode & 0o077:
            raise ValueError('PRIVATE_CACHE_REQUIRED')
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS leads (key TEXT PRIMARY KEY, expires REAL, urls TEXT)')

    def exchange(self, plan, discovered, *, now):
        if not plan:
            return []
        key = sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        with sqlite3.connect(self.path, isolation_level='IMMEDIATE') as db:
            db.execute('DELETE FROM leads WHERE expires <= ?', (now,))
            row = db.execute('SELECT urls FROM leads WHERE key = ?', (key,)).fetchone()
            previous = json.loads(row[0]) if row else []
            current = public_urls(discovered)
            if current and set(current) - set(previous):
                db.execute('INSERT OR REPLACE INTO leads VALUES (?, ?, ?)',
                           (key, now + 7 * 86400, json.dumps(public_urls([*previous, *current]))))
        return previous


def independent_score(predictions, reference):
    """Use independent adjudication for accuracy. Keep missing fields in coverage."""
    if not reference:
        return {'status': 'REFERENCE_REQUIRED', 'accuracy_percent': None, 'verified_coverage_percent': None,
                'answer_coverage_percent': None, 'reference_count': 0, 'evaluated_answers': 0}
    fields = {}
    for key, expected in reference.items():
        if not expected.get('source') or expected.get('provenance') != 'INDEPENDENT_REVIEW':
            raise ValueError('INDEPENDENT_REFERENCE_REQUIRED')
        actual = predictions.get(key)
        fields[key] = ('MISSING' if actual in (None, '') else
                       'MATCH' if normalized(actual) == normalized(expected['value']) else 'MISMATCH')
    counts = Counter(fields.values())
    reviewed = counts['MATCH'] + counts['MISMATCH']
    return {'status': 'SCORED' if reviewed else 'NO_PREDICTIONS',
            'accuracy_percent': round(100 * counts['MATCH'] / reviewed, 2) if reviewed else None,
            'verified_coverage_percent': round(100 * counts['MATCH'] / len(fields), 2),
            'answer_coverage_percent': round(100 * reviewed / len(fields), 2),
            'reference_count': len(fields), 'evaluated_answers': reviewed,
            'matches': counts['MATCH'], 'mismatches': counts['MISMATCH'], 'missing': counts['MISSING'],
            'fields': fields}


def category_review(identity, candidates, *, verified_period=None):
    eligible = []
    for candidate in candidates:
        path = candidate.get('path') or []
        if not path or candidate.get('leaf_verified') is not True or candidate.get('marketplace') != 'EBAY_US':
            continue
        if candidate.get('period_specific') and candidate.get('period') != verified_period:
            continue
        if candidate.get('period_specific') and not verified_period:
            continue
        if category_purpose_supported(identity, path[:-1]) and (
                normalized(identity) == normalized(path[-1])
                or compatible_category_leaf(identity, path[-1], ancestors=path[:-1])):
            eligible.append(candidate)
    ids = {str(row['id']) for row in eligible if str(row.get('id', '')).isdigit()}
    return {'status': 'TAXONOMY_MATCH' if len(ids) == 1 else 'REVIEW',
            'category_id': next(iter(ids)) if len(ids) == 1 else None, 'candidates': eligible}


def shipping_review(package, draft):
    from app import _draft_carrier_review, _ukrposhta_prime_us_shipping

    restriction = _draft_carrier_review(draft)
    if restriction:
        return restriction
    values = [amount((package.get(key) or {}).get('value')) if
              (package.get(key) or {}).get('status') in DIRECT_MEASUREMENTS else None for key in MEASUREMENTS]
    if not all(values):
        return {'status': 'NEEDS_VERIFIED_PACKED_MEASUREMENTS', 'missing':
                [key for key, value in zip(MEASUREMENTS, values) if not value]}
    quote = _ukrposhta_prime_us_shipping(*values)
    return quote | {'status': 'TARIFF_ESTIMATE' if quote['base_usd'] is not None else 'REVIEW'}


def archive_search(plan):
    """Retrieve public archive records as leads, with bounded response and no credentials."""
    archive = next((entry for entry in plan if entry['kind'] == 'archive'), None)
    if archive is None:
        return {'status': 'NOT_APPLICABLE', 'urls': []}
    phrase = parse_qs(urlsplit(archive['url']).query)['query'][0]
    phrase = re.sub(r'[^\w .-]', ' ', phrase)[:200]
    if not phrase.strip():
        return {'status': 'NOT_APPLICABLE', 'urls': []}
    try:
        with requests.get('https://archive.org/advancedsearch.php',
                          params={'q': f'title:("{phrase}")', 'fl[]': 'identifier', 'rows': 8, 'output': 'json'},
                          stream=True, timeout=(4, 8), allow_redirects=False) as response:
            if response.status_code != 200:
                return {'status': f'HTTP_{response.status_code}', 'urls': []}
            data = bytearray()
            for chunk in response.iter_content(4096):
                data.extend(chunk)
                if len(data) > 64_000:
                    return {'status': 'RESPONSE_TOO_LARGE', 'urls': []}
        rows = json.loads(data)['response']['docs']
        identifiers = [row['identifier'] for row in rows[:8]
                       if isinstance(row.get('identifier'), str) and re.fullmatch(r'[\w.-]{1,200}', row['identifier'])]
        return {'status': 'DISCOVERY_ONLY', 'urls': ['https://archive.org/details/' + quote(i) for i in identifiers]}
    except (requests.RequestException, ValueError, AttributeError, TypeError, KeyError):
        return {'status': 'UNAVAILABLE', 'urls': []}


def catalogue_fallback(plan):
    entry = next((item for item in plan if item['kind'] == 'catalogue'), None)
    if entry is None:
        return {'status': 'NOT_APPLICABLE', 'urls': []}
    phrase = parse_qs(urlsplit(entry['url']).query)['search'][0]
    try:
        with requests.get('https://www.wikidata.org/w/api.php',
                          params={'action': 'wbsearchentities', 'search': phrase, 'language': 'en',
                                  'format': 'json', 'limit': 8}, timeout=(4, 8), stream=True,
                          allow_redirects=False) as response:
            if response.status_code != 200:
                return {'status': f'HTTP_{response.status_code}', 'urls': []}
            data = bytearray()
            for chunk in response.iter_content(4096):
                data.extend(chunk)
                if len(data) > 64_000:
                    return {'status': 'RESPONSE_TOO_LARGE', 'urls': []}
        identifiers = [row['id'] for row in json.loads(data)['search'][:8]
                       if isinstance(row.get('id'), str) and re.fullmatch(r'Q[1-9][0-9]{0,15}', row['id'])]
        return {'status': 'DISCOVERY_ONLY', 'urls': ['https://www.wikidata.org/wiki/' + i for i in identifiers]}
    except (requests.RequestException, ValueError, AttributeError, TypeError, KeyError):
        return {'status': 'UNAVAILABLE', 'urls': []}


def audit(card, review, ledger, supplied, cache, *, today, online=False):
    evidence = (card.get('review_card') or {}).get('evidence') or {}
    from listing_review import export_review, hold_seo_preview
    rebuilt = export_review(evidence)
    attributes = dict(review.get('attributes') or {})
    for name, attribute in rebuilt['attributes'].items():
        if attribute.get('evidence') and not (attributes.get(name) or {}).get('evidence'):
            attributes[name] = attribute
    if rebuilt['identity_review']:
        attributes['type'] = rebuilt['attributes']['type']
    recognition = review.get('recognition') or {}
    if (attributes.get('type') or {}).get('evidence'):
        recognition = recognition | {'type': attributes['type']['value']}
    seo = review.get('seo')
    if rebuilt['identity_review'] or not seo:
        seo = hold_seo_preview(rebuilt) or seo
    review = review | {'recognition': recognition, 'attributes': attributes, 'seo': seo}
    identity = (review.get('recognition') or {}).get('type') or ''
    fields = ('brand', 'model', 'material', 'country', 'period', 'type', 'purpose', 'commercial_name')
    attributes = review.get('attributes') or {}
    confirmed = {key: row['value'] for key, row in attributes.items() if row.get('evidence') and 'value' in row}
    # A historical or external report can contain an attribute with only tentative evidence.
    for field in ('brand', 'model'):
        attribute = attributes.get(field, {})
        if not any(item.get('status') in {'PHOTO_OBSERVATION', 'SELLER_VERIFIED',
                                        'CATALOGUE_REFERENCE', 'CORROBORATED_REFERENCE'}
                   and normalized(item.get('value')) == normalized(attribute.get('value'))
                   for item in attribute.get('evidence', [])):
            confirmed.pop(field, None)
    markings = tuple(line for line in str(card.get('ocr') or '').splitlines() if line)
    discovery_identity = identity or (supplied.get('discovery_identity') or '')
    plan = query_plan(discovery_identity, markings, confirmed.get('brand', ''), confirmed.get('model', ''))
    regional_phrase = evidence_phrase(' '.join(filter(None, (discovery_identity, confirmed.get('brand'), confirmed.get('model')))), evidence)
    sources = public_urls(urls_from_card(card))
    visual_plan = visual_search_plan(discovery_identity, evidence)
    regional = list({row['url']: row for phrase in [regional_phrase, *(row['phrase'] for row in visual_plan)]
                     for row in regional_queries(phrase)}.values())
    cached = cache.exchange(plan, (), now=time())
    search_plan = [{'kind': 'provider_discovery_v4', 'phrase': regional_phrase}, *visual_plan, *plan] if plan else []
    provider_cached = cache.exchange(search_plan, (), now=time())
    if online and not provider_cached:
        archive = archive_search(plan)
        fallback = catalogue_fallback(plan) if not archive['urls'] else {'status': 'NOT_NEEDED', 'urls': []}
    else:
        archive = {'status': 'CACHE_HIT' if online else 'OFFLINE', 'urls': []}
        fallback = {'status': archive['status'], 'urls': []}
    alternative = (met_discovery(regional_phrase) if online and not provider_cached
                   and not archive['urls'] and not fallback['urls'] else {'status': 'NOT_NEEDED', 'urls': []})
    if online and not provider_cached and alternative['status'] == 'DISCOVERY_ONLY' and not alternative['urls']:
        focused = next((row['phrase'] for row in visual_plan if row['phrase'] != regional_phrase), None)
        if focused:
            alternative = met_discovery(focused)
    discovered = [*archive['urls'], *fallback['urls'], *alternative['urls']]
    cache.exchange(search_plan, discovered, now=time())
    cache.exchange(plan, [*sources, *discovered], now=time())
    package = supplied.get('packed_measurements') or {}
    shipping = provisional_shipping(shipping_review(package, card.get('draft') or {}), package)
    photo_audit = supplied.get('photo_audit')
    photo_summary = photo_audit_leads(photo_audit, supplied.get('bound_photo_sha256', []))
    visual_matches = []
    listing_leads = []
    observed_offers = []
    if online and photo_audit:
        visual_phrase = next((row['phrase'] for row in visual_plan if row['kind'] == 'VISIBLE_FEATURE'), discovery_identity)
        ua_phrase = ukrainian_query(visual_phrase) or ukrainian_query(discovery_identity)
        candidate_images = supplied.get('candidate_images') or []
        if not candidate_images and ua_phrase:
            listing_leads = discover_olx_listings(ua_phrase)
            candidate_images = listing_thumbnails(list(dict.fromkeys([*listing_leads, *sources, *cached])),
                                                 phrase=ua_phrase, observations=observed_offers)
        visual_matches = visual_candidates(photo_audit, candidate_images)
        for match in visual_matches:
            sources = [offer['url'] for offer in observed_offers if offer.get('image_url') == match['url']]
            if sources:
                match['listing_urls'] = list(dict.fromkeys(sources))
    from market_evidence import discover_ebay_completed

    # Public search records are discovery leads. The verified datasets below
    # require matched sale terms or independently reviewed active offers.
    sale_identity = supplied.get('sale_identity') or identity
    completed_discovery = discover_ebay_completed(sale_identity) if online and sale_identity else {
        'status': 'NO_VERIFIED_QUERY' if online else 'OFFLINE', 'urls': []}
    observed = {row['url']: row for row in observed_offers if row.get('price') and row.get('currency') == 'UAH'}
    verified_offers = supplied.get('active_offers') or []
    # If an independently reviewed offer was re-read, reject a changed asking price.
    verified_offers = [row for row in verified_offers if row.get('url') not in observed
                       or amount(row.get('item_price')) == amount(observed[row['url']]['price'])]
    subject = {'identity': supplied.get('sale_identity') or identity,
               'condition': card.get('condition'), 'completeness': card.get('completeness'),
               **{field: confirmed.get(field) for field in ('type', 'brand', 'model')}}
    from lotnexo_markets import active_asking_estimate, compare_markets

    if supplied.get('sale_scope_verified') is True:
        subject['quantity'] = supplied.get('sale_quantity')
    markets = (compare_markets(supplied.get('sales', []), supplied.get('ua_sales', []), subject,
                               as_of=today, rate=supplied.get('nbu_rate'))
               if supplied.get('sale_scope_verified') is True else {'status': 'NEEDS_SALE_SCOPE'})
    if supplied.get('sale_scope_verified') is True:
        markets['active_asking'] = {
            region: active_asking_estimate(verified_offers, subject, region=region, as_of=today)
            for region in ('US', 'UA') if (markets.get(region) or {}).get('price') is None
        }
    sales = markets.get('US', {'status': 'NEEDS_SALE_SCOPE', 'price': None})
    markets['observed_asking'] = list(observed.values())
    markets['completed_discovery'] = {'US': completed_discovery}
    return {
        'lot': card['lot'], 'source_plan': plan + photo_search_leads(evidence),
        'regional_queries': regional, 'visual_search_plan': visual_plan, 'alternative_catalogue': alternative,
        'photo_audit': photo_summary, 'visual_candidates': visual_matches, 'visual_listing_leads': listing_leads, 'observed_offers': observed_offers,
        'verified_analogues': compare_verified_analogues(supplied.get('analogues', []), confirmed,
                                                       supplied.get('bound_photo_sha256', [])), 'archived_source_leads': sources,
        'manufacturer_reference': manufacturer_reference(confirmed.get('brand'), confirmed.get('model')),
        'cached_source_leads': cached, 'archive_search': archive, 'catalogue_fallback': fallback, 'source_decisions': review.get('sources', []),
        'attributes': {key: {'confirmed': confirmed.get(key), 'evidence': evidence.get(key, [])} for key in fields},
        'seo': review.get('seo'), 'recognition': review.get('recognition'),
        'category': category_review(identity, supplied.get('taxonomy', []), verified_period=confirmed.get('period')),
        'prior_category': review.get('category'), 'sale_scope': card.get('sellable_scope'),
        'valuation': sales, 'market_comparison': markets, 'shipping': shipping,
        'prior_measurements': (review.get('shipping') or {}).get('measurements'),
        'customs': tariff_candidates(supplied.get('customs', {}), public_urls(supplied.get('customs_sources', []))),
        'compliance': review.get('compliance'),
        'quality': independent_score(confirmed, supplied.get('reference')),
        'previous_checks': review.get('checks'), 'prior_metered_usd': ledger.get('metered_usd'),
        'new_paid_requests': 0, 'publication_enabled': False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', type=Path)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--sources', type=Path)
    parser.add_argument('--online', action='store_true')
    options = parser.parse_args()
    supplied = json.loads(options.sources.read_bytes()) if options.sources else {}
    ledger = json.loads((options.results / 'run.json').read_bytes())
    card_path, = options.results.glob('LOT-*-card.json')
    card = json.loads(card_path.read_bytes())
    review = json.loads((options.results / 'commercial-review.json').read_bytes())
    output = audit(card, review, ledger, supplied, ResearchCache(options.cache),
                   today=date.today(), online=options.online)
    durable_report(options.report, output)


if __name__ == '__main__':
    main()
