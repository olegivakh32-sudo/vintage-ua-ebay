"""Owner-reviewed inputs and zero-cost card enrichment."""

from functools import lru_cache
from time import monotonic
import os
import re

import requests

from commercial_evidence import shipping_review
from market_profit import amount, projection
from p112_commercial import provisional_shipping

MEASURES = ('weight_kg', 'length_cm', 'width_cm', 'height_cm')
FINANCE = ('price_usd', 'buyer_shipping_usd', 'fx_uah_per_usd', 'cost_uah',
           'fee_pct', 'fixed_fee', 'packing_uah', 'ad_uah', 'tax_uah',
           'conversion_uah', 'returns_uah', 'other_uah')


def structure(card):
    fields = card.setdefault('fields', {})
    assessment = card.setdefault('field_assessment', {})
    review = (card.get('research') or {}).get('p112_visual_comparison') or {}
    if review.get('status') == 'MATCHED_FRONT_PRINT_VARIANT':
        numbers = list(dict.fromkeys(review.get('matched_numbers', []) + review.get('unmatched_numbers', [])))
        if numbers and all(isinstance(number, str) and re.fullmatch(r'\d{1,3}', number) for number in numbers):
            fields.setdefault('item_numbers', sorted(numbers, key=int))
            fields.setdefault('item_count', len(numbers))
            for key in ('item_numbers', 'item_count'):
                assessment.setdefault(key, {'status': 'DIRECT_EVIDENCE', 'photos': [20, 21]})
        dims = review.get('dimensions') or {}
        if dims.get('status') == 'PHOTO_ESTIMATE':
            estimates = card.setdefault('estimates', {})
            for key in ('length_cm', 'width_cm'):
                if amount(dims.get(key)):
                    estimates.setdefault(key, {'value': dims[key], 'photos': dims.get('photos', []),
                                               'status': 'PHOTO_ESTIMATE'})
        description = (card.get('seo') or {}).get('description', '')
        motif = re.search(r'numbered illustrations \([\d, and]+\) featuring ([\w -]{3,60}) on a', description)
        if motif and fields.get('item_numbers') and fields.get('item_count'):
            fields.setdefault('motif', motif[1])
            title = f"{motif[1]} {fields['item_count']} Cards " + ' '.join(fields['item_numbers'])
            if len(title) <= 80:
                card.setdefault('seo', {})['title'] = title
    return card



def photo_inventory(scope, photo_count, mapping):
    """Use the validated product inventory associated with the authenticated report."""
    from sellable_scope import scope_components

    if not isinstance(scope, dict) or scope.get('scope') not in {'ONE_PHYSICAL_ITEM', 'MULTIPLE_PHYSICAL_ITEMS'}:
        return []
    parts = scope_components(scope.get('components'), photo_count)
    if not parts or any(row['role'] == 'UNKNOWN' for row in parts):
        return []
    if sum(row['quantity'] for row in parts if row['role'] == 'PRODUCT') != scope.get('physical_item_count'):
        return []
    if mapping and any(index not in mapping for row in parts for index in row['photos']):
        return []
    return [row | {'photos': [mapping.get(index, index) for index in row['photos']]} for row in parts]

def taxonomy(identity):
    """Use a read-only application access token; suggestions require review."""
    client, secret = os.environ.get('EBAY_CLIENT_ID'), os.environ.get('EBAY_CLIENT_SECRET')
    if not (identity and client and secret and os.environ.get('LOTNEXO_EBAY_TAXONOMY') == '1'):
        return None
    base = 'https://api.ebay.com'
    try:
        response = requests.post(base + '/identity/v1/oauth2/token', auth=(client, secret),
                                 data={'grant_type': 'client_credentials', 'scope': 'https://api.ebay.com/oauth/api_scope'},
                                 timeout=(4, 6), allow_redirects=False)
        response.raise_for_status()
        headers = {'Authorization': 'Bearer ' + response.json()['access_token']}
        path = base + '/commerce/taxonomy/v1'
        response = requests.get(path + '/get_default_category_tree_id', headers=headers,
                                params={'marketplace_id': 'EBAY_US'}, timeout=(4, 6), allow_redirects=False)
        response.raise_for_status()
        tree = response.json()['categoryTreeId']
        if not re.fullmatch(r'\d+', tree):
            return {'status': 'REVIEW'}
        response = requests.get(f'{path}/category_tree/{tree}/get_category_suggestions',
                                headers=headers, params={'q': identity[:100]}, timeout=(4, 6), allow_redirects=False)
        response.raise_for_status()
        candidates = []
        for row in response.json().get('categorySuggestions', [])[:5]:
            category = row['category']
            if str(category['categoryId']).isdigit():
                candidates.append({'id': category['categoryId'], 'name': category['categoryName'],
                                   'ancestors': [node['categoryName'] for node in row.get('categoryTreeNodeAncestors', [])
                                                 if isinstance(node.get('categoryName'), str)]})
        return {'status': 'REVIEW', 'candidates': candidates[:5],
                'source': 'https://developer.ebay.com/api-docs/commerce/taxonomy/overview.html'}
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return {'status': 'REVIEW'}



def verify_prime_table():
    return prime_diagnostics()['status']


def prime_diagnostics():
    return _verify_prime_table(int(monotonic() // 3600))


@lru_cache(maxsize=1)
def _verify_prime_table(_hour):
    """Check the live USA row against the packaged tariff before labelling it current."""
    from app import PRIME_US_RATES, PRIME_US_SOURCE

    try:
        with requests.get(PRIME_US_SOURCE, stream=True, timeout=(4, 6), allow_redirects=False) as response:
            if response.status_code != 200:
                return {'status': 'SOURCE_UNAVAILABLE', 'reason': 'HTTP_STATUS', 'http': response.status_code}
            body = bytearray()
            for chunk in response.iter_content(32 * 1024):
                body.extend(chunk)
                if len(body) > 768 * 1024:
                    return {'status': 'SOURCE_UNAVAILABLE', 'reason': 'RESPONSE_LIMIT'}
    except requests.RequestException as exc:
        return {'status': 'SOURCE_UNAVAILABLE', 'reason': type(exc).__name__}

    matches = re.findall(rb'<table\b[^>]*>(.*?)</table>', body, re.I | re.S)
    bands = (b'100 g', b'250 g', b'500 g', b'750 g', b'1 kg', b'2 kg')
    for table in matches:
        headers = re.findall(rb'<th\b[^>]*>\s*up to ([^<]+)<', table, re.I)
        if tuple(headers[:6]) != bands:
            continue
        us = re.search(rb'<tr\b[^>]*>\s*<td[^>]*>US</td>(.*?)</tr>', table, re.I | re.S)
        if us:
            prices = tuple(int(value) for value in re.findall(rb'<td[^>]*>\s*(\d+)\s*</td>', us[1]))
            matched = prices == tuple(value for _, value in PRIME_US_RATES)
            return {'status': 'LIVE_TABLE_MATCH' if matched else 'RATE_REVIEW',
                    'reason': 'USA_RATE_ROW_MATCH' if matched else 'USA_RATE_ROW_CHANGED', 'http': 200}
    return {'status': 'RATE_REVIEW', 'reason': 'USA_RATE_ROW_NOT_FOUND', 'http': 200}

def estimate_commercial(card):
    commercial = card.setdefault('commercial', {})
    items = card.get('owner_inputs') or {}
    package = {name: {'value': items[name], 'status': 'SELLER_VERIFIED'} for name in MEASURES if name in items}
    if (package or not commercial.get('shipping')) and card.get('status') != 'BLOCK' and (commercial.get('shipping') or {}).get('status') not in {'BLOCK', 'CARRIER_REVIEW'} and not (commercial.get('shipping') or {}).get('trigger'):
        previous = commercial.get('shipping') or {}
        quote = provisional_shipping(shipping_review(package, {}), package)
        if quote.get('tariff_revision') and quote['tariff_revision'] == previous.get('tariff_revision') and previous.get('source_verification'):
            quote['source_verification'] = previous['source_verification']
        commercial['shipping'] = quote
    shipping = commercial.get('shipping') or {}
    if shipping.get('status') == 'NEEDS_VERIFIED_PACKED_MEASUREMENTS' and card.get('status') != 'BLOCK':
        shipping = provisional_shipping(shipping, package)
        commercial['shipping'] = shipping
    if items and 'us' in (commercial.get('profit') or {}).get('markets', {}) and card.get('owner_inputs'):
        commercial['profit']['markets'].pop('us')
        commercial['profit']['status'] = 'REVIEW'
    if (not items or shipping.get('status') != 'TARIFF_ESTIMATE'
            or shipping.get('source_verification') == 'RATE_REVIEW'
            or not amount(items.get('fx_uah_per_usd'))):
        return
    # No conversion of the provisional 500 g scenario to a confirmed cost.
    values = {f'us_{key}': value for key, value in items.items() if key in FINANCE}
    values.update(fx_uah_per_usd=items['fx_uah_per_usd'], cost_uah=items.get('cost_uah'),
                  ai_cost_usd=card.get('cost_usd', '0'),
                  us_postage_uah=amount(shipping['base_usd']) * amount(items['fx_uah_per_usd']))
    result = projection(values, 'us')
    if result and not result['missing']:
        commercial.setdefault('profit', {}).setdefault('markets', {})['us'] = {
            key: str(result[key].quantize(amount('.01'))) for key in ('net', 'margin', 'fees')
        }
        commercial['profit']['status'] = 'ESTIMATE'
