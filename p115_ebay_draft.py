"""Prepare a portable eBay draft from reviewed HOLD evidence, without eBay writes."""
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
import json
import re
from zipfile import ZipFile

from market_profit import amount
from p108_analysis import write_ebay_photos
from p115_ebay_metadata import listing_specifics, specifics_digest

BLOCKERS = {
    'title': 'Потрібен англомовний заголовок до 80 символів.',
    'description': 'Потрібен опис товару.',
    'photos': 'Потрібне головне фото, придатне для eBay.',
    'category': 'Потрібна підтверджена листова категорія eBay.',
    'aspects': 'Потрібна звірка обов’язкових Item Specifics і стану з eBay.',
    'price': 'Потрібна ціна продажу, підтверджена власником.',
    'shipping': 'Потрібні підтверджені параметри посилки й актуальний тариф.',
    'compliance': 'Потрібне рішення Compliance CLEAR.',
}


def active_browse_evidence(card):
    from p115_ebay_metadata import evidence_product_type
    from p115_research import verified_search_phrase

    browse = (card.get('commercial') or {}).get('ebay_browse') or {}
    query = verified_search_phrase(card, include_visual=False) or evidence_product_type(card)
    if not query or browse.get('query') != query:
        return None
    try:
        checked_at = datetime.fromisoformat(browse['checked_at'])
        fresh = timedelta(0) <= datetime.now(timezone.utc) - checked_at <= timedelta(hours=24)
    except (KeyError, ValueError, TypeError):
        return None
    offers = []
    for row in (browse.get('offers') or [])[:12]:
        if not isinstance(row, dict):
            continue
        url, title = row.get('url'), row.get('title')
        price = amount(row.get('price'))
        if (isinstance(url, str) and re.fullmatch(r'https://www\.ebay\.com/itm/[0-9]{9,15}', url)
                and isinstance(title, str) and title.strip() and row.get('currency') == 'USD'
                and price is not None and price > 0):
            offers.append({'url': url, 'title': title[:160], 'price': str(price), 'currency': 'USD'})
    return {'status': 'ACTIVE_LEADS' if fresh and offers else 'STALE' if not fresh else 'NO_ACTIVE_LEADS',
            'checked_at': browse['checked_at'], 'offers': offers}


def draft_for(case, card, order, *, include_market_evidence=True):
    card = card or {}
    if card.get('hold_archive_sha256', case['archive_sha256']) != case['archive_sha256']:
        raise ValueError('Card and HOLD differ')
    seo = card.get('seo') or {}
    commercial = card.get('commercial') or {}
    category = commercial.get('category') or {}
    shipping = commercial.get('shipping') or {}
    compliance = (commercial.get('compliance') or {}).get('status')
    price = amount((card.get('owner_inputs') or {}).get('price_usd'))
    title, description = seo.get('title'), seo.get('description')
    category_id = str(category.get('category_id') or '')
    verified_category = category.get('status') == 'TAXONOMY_MATCH' and re.fullmatch('[0-9]+', category_id)
    verified_shipping = (shipping.get('status') == 'TARIFF_ESTIMATE'
                         and shipping.get('source_verification') == 'LIVE_TABLE_MATCH')
    metadata = commercial.get('ebay_metadata') or {}
    try:
        checked_at = datetime.fromisoformat(metadata['verified_at'])
        fresh = timedelta(0) <= datetime.now(timezone.utc) - checked_at <= timedelta(hours=24)
    except (KeyError, ValueError, TypeError):
        fresh = False
    metadata_current = bool(fresh and verified_category and metadata.get('marketplace') == 'EBAY_US'
                            and metadata.get('category_id') == category_id
                            and metadata.get('specifics_sha256') == specifics_digest(card))
    checks = {'title': isinstance(title, str) and 0 < len(title.strip()) <= 80,
              'description': isinstance(description, str) and bool(description.strip()),
              'photos': bool(order), 'category': metadata_current,
              'aspects': (metadata_current and metadata.get('status') == 'METADATA_CHECKED'
                          and not metadata.get('missing_required') and not metadata.get('condition_descriptors_pending')
                          and (not metadata.get('condition_required') or bool(metadata.get('condition_id')))),
              'price': price is not None and price > 0, 'shipping': verified_shipping,
              'compliance': compliance == 'CLEAR' and card.get('status') != 'BLOCK'}
    blocked = card.get('status') == 'BLOCK' or compliance == 'BLOCK'
    fields = card.get('fields') or {}
    assessments = card.get('field_assessment') or {}
    evidence = {}
    for key in ('type', 'brand', 'model', 'manufacturer', 'material', 'country', 'period',
                'condition', 'defect', 'completeness', 'length_cm', 'width_cm', 'height_cm', 'weight_kg'):
        assessment = assessments.get(key) or {}
        value = fields.get(key)
        supported = assessment.get('status') in {'DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE'} and value not in (None, '', [])
        evidence[key] = {'value': value if supported else None, 'status': assessment['status'] if supported else 'REVIEW',
                         'photos': assessment.get('photos', []) if supported else [],
                         'sources': assessment.get('sources', []) if supported else []}
    return {
        'lot': case['lot'], 'hold_sha256': case['archive_sha256'], 'marketplace': 'EBAY_US',
        'status': 'BLOCK' if blocked else 'REVIEW', 'publication_enabled': False,
        'title': title if checks['title'] and not blocked else None, 'description': description if checks['description'] and not blocked else None,
        'item_specifics_draft': listing_specifics(card) if not blocked else {},
        'commercial_fields': evidence if not blocked else {},
        'measurement_references': (card.get('measurement_references') or {}) if not blocked else {},
        'missing_required_item_specifics': metadata.get('missing_required', []) if metadata_current else None,
        'condition_review': {
            'required': metadata.get('condition_required'),
            'descriptors_pending': metadata.get('condition_descriptors_pending', False),
        } if metadata_current else None,
        'condition_note': seo.get('condition_note'),
        'category_id': category_id if metadata_current else None,
        'verified_item_specifics': metadata.get('accepted', {}) if metadata_current else {},
        'condition_id': metadata.get('condition_id') if metadata_current else None,
        'category_suggestions': category.get('candidates') or [],
        'asking_price_usd': str(price) if checks['price'] else None,
        'market_valuation': commercial.get('valuation'),
        'active_market_evidence': active_browse_evidence(card) if include_market_evidence else None,
        'shipping_estimate': shipping, 'customs': commercial.get('customs'),
        'compliance': compliance or 'REVIEW', 'photo_order': order if not blocked else [],
        'blockers': [key for key, passed in checks.items() if not passed],
        'completeness': {'passed_checks': sum(bool(value) for value in checks.values()), 'total_checks': len(checks)},
    }


def write_draft(directory, case, draft, target):
    with (directory / 'originals.zip').open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != draft['hold_sha256']:
            raise ValueError('HOLD digest mismatch')
    order = draft['photo_order']
    if order and draft['status'] != 'BLOCK':
        write_ebay_photos(directory, case, order, target)
    title = draft['title'] or ''
    description = draft['description'] or ''
    text = '\n\n'.join(value for value in (title, description) if value)
    with ZipFile(target, 'a') as archive:
        archive.writestr('ebay-draft.json', json.dumps(draft, ensure_ascii=False, indent=2))
        review = [BLOCKERS[key] for key in draft['blockers']]
        missing = draft.get('missing_required_item_specifics') or []
        if missing:
            review.append('Заповніть обов’язкові Item Specifics — ' + ', '.join(missing))
        archive.writestr('review-uk.txt', '\n'.join(review))
        if text and draft['status'] != 'BLOCK':
            archive.writestr('listing-en.txt', text + '\n')
    target.seek(0)
