"""Read-only eBay US Taxonomy and Metadata verification for a selected draft."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re

import requests


BASE = 'https://api.ebay.com'
TAXONOMY = BASE + '/commerce/taxonomy/v1'


def category_metadata(category_id):
    if not re.fullmatch(r'[1-9][0-9]{0,11}', category_id):
        raise ValueError('INVALID_CATEGORY')
    client = os.environ.get('EBAY_CLIENT_ID')
    secret = os.environ.get('EBAY_CLIENT_SECRET')
    if not (client and secret and os.environ.get('LOTNEXO_EBAY_TAXONOMY') == '1'):
        raise ValueError('EBAY_READ_BINDING_UNAVAILABLE')
    with requests.post(BASE + '/identity/v1/oauth2/token', auth=(client, secret),
                       data={'grant_type': 'client_credentials', 'scope': BASE + '/oauth/api_scope'},
                       timeout=(4, 12), allow_redirects=False) as reply:
        reply.raise_for_status()
        headers = {'Authorization': 'Bearer ' + reply.json()['access_token']}

    def get(url, params):
        with requests.get(url, params=params, headers=headers, timeout=(4, 12), allow_redirects=False) as reply:
            if reply.status_code != 200:
                raise ValueError('EBAY_METADATA_HTTP_' + str(reply.status_code))
            return reply.json()

    tree = get(TAXONOMY + '/get_default_category_tree_id', {'marketplace_id': 'EBAY_US'})
    tree_id, version = str(tree['categoryTreeId']), str(tree['categoryTreeVersion'])
    if not re.fullmatch(r'[0-9]+', tree_id) or not version:
        raise ValueError('INVALID_CATEGORY_TREE')
    root = f'{TAXONOMY}/category_tree/{tree_id}'
    subtree = get(root + '/get_category_subtree', {'category_id': category_id})
    node = subtree['categorySubtreeNode']
    if (node.get('leafCategoryTreeNode') is not True
            or str(subtree.get('categoryTreeId')) != tree_id
            or str(subtree.get('categoryTreeVersion')) != version
            or str(node['category']['categoryId']) != category_id):
        raise ValueError('CATEGORY_LEAF_UNVERIFIED')
    aspects = get(root + '/get_item_aspects_for_category', {'category_id': category_id})['aspects']
    policies = get(BASE + '/sell/metadata/v1/marketplace/EBAY_US/get_item_condition_policies',
                   {'filter': 'categoryIds:{' + category_id + '}'})['itemConditionPolicies']
    policy, = [row for row in policies if str(row['categoryId']) == category_id]
    if not isinstance(aspects, list) or type(policy['itemConditionRequired']) is not bool:
        raise ValueError('CATEGORY_METADATA_INVALID')
    return {'name': node['category']['categoryName'], 'id': category_id, 'tree_id': tree_id,
            'tree_version': version, 'aspects': aspects, 'condition_policy': policy}


def listing_specifics(card):
    raw = dict((card.get('seo') or {}).get('item_specifics') or {})
    present = {key.casefold() for key in raw}
    fields, proof = card.get('fields') or {}, card.get('field_assessment') or {}
    owner = card.get('owner_fields') or {}
    for key, names in (
        ('brand', ('Brand',)), ('model', ('Model',)), ('material', ('Material',)),
        ('country', ('Country of Origin', 'Country/Region of Manufacture')),
    ):
        value = fields.get(key)
        if (not isinstance(value, str) or not value.strip() or owner.get(key, value) != value
                or (proof.get(key) or {}).get('status') not in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')):
            continue
        for name in names:
            if name.casefold() not in present:
                raw[name] = value
    return raw


def specifics_digest(card):
    seo = card.get('seo') or {}
    return sha256(json.dumps([listing_specifics(card) or seo.get('item_specifics'), seo.get('condition_note')],
                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def verify_specifics(card, metadata, condition_id=None):
    raw = {key.casefold(): value for key, value in listing_specifics(card).items()}
    accepted, missing = {}, []
    for aspect in metadata['aspects']:
        name = aspect['localizedAspectName']
        constraint = aspect['aspectConstraint']
        offered = raw.get(name.casefold())
        values = offered if isinstance(offered, list) else [offered] if isinstance(offered, str) else []
        options = {row['localizedValue'].casefold(): row for row in aspect.get('aspectValues', [])}
        mapped = []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            option = options.get(value.casefold())
            if option and not option.get('valueConstraints'):
                mapped.append(option['localizedValue'])
            elif constraint.get('aspectMode') == 'FREE_TEXT' and not option:
                limit = constraint.get('aspectMaxLength')
                if type(limit) is not int or len(value) <= limit:
                    mapped.append(value)
        if mapped and len(mapped) == len(values) and (
                constraint.get('itemToAspectCardinality') == 'MULTI' or len(mapped) == 1):
            accepted[name] = mapped
        elif constraint.get('aspectRequired'):
            missing.append(name)
    policy = metadata['condition_policy']
    conditions = {str(row['conditionId']): row.get('conditionDescription') or row.get('conditionDisplayName')
                  for row in policy.get('itemConditions', [])}
    condition = condition_id if condition_id in conditions else None
    selected = next((row for row in policy.get('itemConditions', []) if str(row['conditionId']) == condition), {})
    descriptors_pending = bool(selected.get('conditionDescriptors') or selected.get('itemConditionDescriptors'))
    condition_ready = (condition is not None and not descriptors_pending
                       or not policy['itemConditionRequired'] and condition_id is None)
    return {'category_id': metadata['id'], 'category_name': metadata['name'], 'marketplace': 'EBAY_US',
            'tree_id': metadata['tree_id'], 'tree_version': metadata['tree_version'],
            'verified_at': datetime.now(timezone.utc).isoformat(), 'specifics_sha256': specifics_digest(card), 'accepted': accepted,
            'missing_required': missing, 'condition_required': policy['itemConditionRequired'],
            'condition_choices': conditions, 'condition_id': condition, 'condition_descriptors_pending': descriptors_pending,
            'status': 'METADATA_CHECKED' if not missing and condition_ready else 'REVIEW'}


def category_term(value):
    terms = re.findall(r'[a-z0-9]+', value.casefold())
    if terms and len(terms[-1]) > 3 and terms[-1].endswith('s') and not terms[-1].endswith(('ss', 'us', 'is')):
        terms[-1] = terms[-1][:-1]
    return ' '.join(terms)


def evidence_product_type(card):
    fields = card.get('fields') or {}
    verified = (card.get('field_assessment') or {}).get('type') or {}
    value = fields.get('type')
    if (verified.get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')
            and isinstance(value, str) and re.fullmatch(r"[\w .,'&()/+-]{2,80}", value)):
        owner_type = (card.get('owner_fields') or {}).get('type')
        if not owner_type or isinstance(owner_type, str) and category_term(owner_type) == category_term(value):
            return value
    return None


def visual_category_facts(card):
    evidence = card.get('recognition_evidence') or {}
    return list(dict.fromkeys(
        row['value'].strip()
        for name in ('symbol', 'feature')
        for row in evidence.get(name, [])[:12]
        if row.get('status') == 'PHOTO_OBSERVATION'
        and row.get('photos') and all(type(index) is int and 1 <= index <= 48 for index in row['photos'])
        and isinstance(row.get('value'), str)
        and re.fullmatch(r"[\w .,'&()/+-]{2,80}", row['value'].strip())
    ))[:8]


def category_facts(card):
    fields, proof = card.get('fields') or {}, card.get('field_assessment') or {}
    facts = [fields[key] for key in ('purpose', 'material', 'country', 'period')
             if isinstance(fields.get(key), str)
             and re.fullmatch(r"[\w .,'&()/+-]{2,80}", fields[key])
             and (proof.get(key) or {}).get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')]
    return list(dict.fromkeys([*facts, *visual_category_facts(card)]))


def analogue_context(card):
    fields, proof = card.get('fields') or {}, card.get('field_assessment') or {}
    quantity = fields.get('item_count')
    if type(quantity) is not int or (proof.get('item_count') or {}).get('status') != 'DIRECT_EVIDENCE':
        quantity = None
    aspects = {label: fields[key] for key, label in (
        ('material', 'material'), ('country', 'country/region of manufacture'),
        ('purpose', 'use'), ('period', 'era'))
        if isinstance(fields.get(key), str) and re.fullmatch(r"[\w .,'&()/+-]{2,80}", fields[key])
        and (proof.get(key) or {}).get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')}
    observed = (card.get('recognition_evidence') or {}).get('material', [])
    material_hints = {row['value'] for row in observed
                      if row.get('status') == 'PHOTO_OBSERVATION' and row.get('photos')
                      and isinstance(row.get('value'), str) and re.fullmatch(r"[\w .,'&()/+-]{2,80}", row['value'])}
    kind = evidence_product_type(card) or ''
    pair_hint = 2 if re.match(r'^(?:a )?pair of\b', kind, re.I) else None
    return {'quantity': quantity, 'quantity_hint': pair_hint if quantity is None else None,
            'aspects': aspects, 'visual_features': visual_category_facts(card)
            + (sorted(material_hints) if len(material_hints) == 1 else [])}


def automatic_category(card, suggestion, *, metadata_for=category_metadata):
    """Resolve a unique compatible category, then check its live leaf metadata."""
    from catalog_policy import p115_category_candidate

    product = evidence_product_type(card)
    if not product:
        return None
    candidates = (suggestion or {}).get('candidates', [])
    category_id = p115_category_candidate(product, candidates, category_facts(card))
    if category_id is None:
        return None
    candidate = next(row for row in candidates if str(row['id']) == category_id)
    metadata = metadata_for(category_id)
    if metadata['id'] != category_id or category_term(metadata['name']) != category_term(candidate['name']):
        return None
    if candidate.get('ancestors'):
        from app import _category_period_check, _p057_category_material_check, _p077_category_scope

        fields, proof = card.get('fields') or {}, card.get('field_assessment') or {}
        facts = {key: fields.get(key) for key in ('material', 'item_count')
                 if (proof.get(key) or {}).get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')}
        path = ' > '.join([*candidate['ancestors'], candidate['name']])
        draft = {'confirmed_material': facts.get('material'), 'primary_type': product,
                 'physical_item_count': facts.get('item_count')}
        if (not _p057_category_material_check(draft, path)[0] or not _category_period_check(draft, path)[0]
                or not _p077_category_scope(draft, candidate['name'])[0]):
            return None
    return metadata


def store_category_check(card, metadata, condition=None):
    store_checked_category(card, verify_specifics(card, metadata, condition))


def store_checked_category(card, checked):
    commercial = card.setdefault('commercial', {})
    commercial['ebay_metadata'] = checked
    commercial['category'] = (commercial.get('category') or {}) | {
        'status': 'TAXONOMY_MATCH', 'category_id': checked['category_id'],
        'category_name': checked['category_name'],
        'source': 'https://developer.ebay.com/api-docs/commerce/taxonomy/overview.html',
    }
