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


def specifics_digest(card):
    seo = card.get('seo') or {}
    return sha256(json.dumps([seo.get('item_specifics'), seo.get('condition_note')],
                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def verify_specifics(card, metadata, condition_id=None):
    seo = card.get('seo') or {}
    raw = {key.casefold(): value for key, value in (seo.get('item_specifics') or {}).items()}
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
