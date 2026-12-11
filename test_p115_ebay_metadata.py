from unittest import TestCase

from p115_ebay_draft import draft_for
from p115_ebay_metadata import verify_specifics


class EbayMetadataTests(TestCase):
    def test_required_aspects_use_official_enum_and_leave_unknown_unfilled(self):
        card = {'seo': {'item_specifics': {'Brand': 'acme', 'Color': 'Blue'}},
                'commercial': {'category': {'status': 'TAXONOMY_MATCH', 'category_id': '123'}}}
        metadata = {'id': '123', 'name': 'Fixture', 'tree_id': '0', 'tree_version': '1',
                    'condition_policy': {'itemConditionRequired': True, 'itemConditions': [{'conditionId': 3000}]},
                    'aspects': [
                        {'localizedAspectName': 'Brand', 'aspectConstraint': {'aspectRequired': True, 'aspectMode': 'SELECTION_ONLY'},
                         'aspectValues': [{'localizedValue': 'Acme'}]},
                        {'localizedAspectName': 'Color', 'aspectConstraint': {'aspectRequired': True, 'aspectMode': 'SELECTION_ONLY'},
                         'aspectValues': [{'localizedValue': 'Blue', 'valueConstraints': [{'applicableForLocalizedAspectName': 'Style'}]}]},
                    ]}
        checked = verify_specifics(card, metadata, '3000')
        self.assertEqual(checked['accepted'], {'Brand': ['Acme']})
        self.assertEqual(checked['missing_required'], ['Color'])
        self.assertEqual(checked['status'], 'REVIEW')
        card['commercial']['ebay_metadata'] = checked
        case = {'lot': 'LOT-901', 'archive_sha256': 'a' * 64}
        self.assertEqual(draft_for(case, card, [])['category_id'], '123')
        card['seo']['item_specifics']['Brand'] = 'Changed'
        self.assertIsNone(draft_for(case, card, [])['category_id'])

    def test_read_only_oauth_and_metadata_contract(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch

        from p115_ebay_metadata import category_metadata

        def response(body):
            return nullcontext(SimpleNamespace(status_code=200, json=lambda: body, raise_for_status=lambda: None))

        root = {'categoryTreeId': '0', 'categoryTreeVersion': '9'}
        with patch.dict('os.environ', {'EBAY_CLIENT_ID':'fixture', 'EBAY_CLIENT_SECRET':'fixture',
                                      'LOTNEXO_EBAY_TAXONOMY':'1'}), patch(
                'p115_ebay_metadata.requests.post', return_value=response({'access_token':'fixture'})) as auth, patch(
                'p115_ebay_metadata.requests.get', side_effect=[
                    response(root),
                    response(root | {'categorySubtreeNode': {'leafCategoryTreeNode':True,
                                                              'category':{'categoryId':'123','categoryName':'Fixture'}}}),
                    response({'aspects':[]}),
                    response({'itemConditionPolicies':[{'categoryId':'123','itemConditionRequired':False}]}),
                ]) as get:
            self.assertEqual(category_metadata('123')['id'],'123')
            self.assertEqual(auth.call_count, 1)
            self.assertIn('/identity/v1/oauth2/token', auth.call_args.args[0])
            self.assertEqual(get.call_count, 4)
            self.assertEqual(get.call_args.kwargs['params'], {'filter':'categoryIds:{123}'})
            self.assertTrue(all(not call.kwargs['allow_redirects'] for call in get.call_args_list))

    def test_automatic_category_accepts_unique_exact_leaf_and_keeps_ambiguity(self):
        from unittest.mock import Mock
        from p115_ebay_metadata import automatic_category

        card = {'fields': {'type': 'Film camera'},
                'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'}}}
        leaves = {'candidates': [{'id': '12', 'name': 'Film Cameras', 'ancestors': ['Cameras & Photo']},
                                  {'id': '34', 'name': 'Digital Cameras', 'ancestors': ['Cameras & Photo']}]}
        fetch = Mock(return_value={'id': '12', 'name': 'Film Cameras'})
        self.assertEqual(automatic_category(card, leaves, metadata_for=fetch)['id'], '12')
        fetch.assert_called_once_with('12')
        self.assertIsNone(automatic_category(card, {'candidates': leaves['candidates'] +
                                                   [{'id': '56', 'name': 'Film Cameras', 'ancestors': ['Cameras & Photo']}]}, metadata_for=fetch))
        self.assertIsNone(automatic_category(card | {'owner_fields': {'type': 'Camera lens'}},
                                             leaves, metadata_for=fetch))
        self.assertIsNone(automatic_category({'fields': {'type': 'Film camera'}}, leaves, metadata_for=fetch))
        self.assertEqual(fetch.call_count, 1)

    def test_category_alias_requires_compatible_ancestry(self):
        from catalog_policy import p115_category_candidate

        product = 'computer mouse'
        candidate = {'id': '12', 'name': 'Mice, Trackballs & Touchpads',
                     'ancestors': ['Computers, Tablets & Networking', 'Keyboards, Mice & Pointers']}
        self.assertEqual(p115_category_candidate(product, [candidate]), '12')
        self.assertIsNone(p115_category_candidate(product, [candidate | {'ancestors': ['Pet Supplies']}]))
        self.assertIsNone(p115_category_candidate(product, [candidate, candidate | {'id': '13'}]))

    def test_quantity_prefix_and_branch_context_do_not_require_product_alias(self):
        from catalog_policy import p115_category_candidate, p115_category_type

        self.assertEqual(p115_category_type('Pair of shoulder boards'), 'shoulder boards')
        ambiguous = [{'id': '12', 'name': 'Shoulder Boards', 'ancestors': ['Militaria']},
                     {'id': '13', 'name': 'Shoulder Boards', 'ancestors': ['Costumes']}]
        self.assertIsNone(p115_category_candidate('Pair of shoulder boards', ambiguous))
        self.assertEqual(p115_category_candidate('Pair of shoulder boards', ambiguous, ['Militaria']), '12')
        generic = [{'id': '20', 'name': 'Tripods', 'ancestors': ['Travel Photography']}]
        self.assertEqual(p115_category_candidate('Set of travel tripods', generic), '20')
        self.assertIsNone(p115_category_candidate('Set of studio tripods', generic))

    def test_photo_features_supply_context_without_promoting_hypotheses(self):
        from p115_ebay_metadata import category_facts, visual_category_facts
        card = {'recognition_evidence': {
            'feature': [{'status': 'PHOTO_OBSERVATION', 'value': 'Anchor-design round buttons', 'photos': [3]},
                        {'status': 'PHOTO_OBSERVATION', 'value': 'Gold-tone patterned textile', 'photos': [4]},
                        {'status': 'HYPOTHESIS', 'value': 'Solid gold', 'photos': [4]},
                        {'status': 'PHOTO_OBSERVATION', 'value': 'Unbound feature', 'photos': []}],
            'symbol': [{'status': 'PHOTO_OBSERVATION', 'value': 'Stars', 'photos': [3, 4]}],
        }}
        self.assertEqual(category_facts(card), ['Stars', 'Anchor-design round buttons', 'Gold-tone patterned textile'])
        self.assertEqual(visual_category_facts(card), category_facts(card))
        self.assertNotIn('fields', card)

    def test_context_recovers_pair_hint_without_confirming_quantity_or_material(self):
        from p115_ebay_metadata import analogue_context
        card = {'fields': {'type': 'Pair of shoulder boards'},
                'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'}},
                'recognition_evidence': {'feature': [
                    {'status': 'PHOTO_OBSERVATION', 'value': 'Gold-tone patterned textile', 'photos': [4]}]}}
        context = analogue_context(card)
        self.assertIsNone(context['quantity'])
        self.assertEqual(context['quantity_hint'], 2)
        self.assertEqual(context['aspects'], {})
        self.assertEqual(context['visual_features'], ['Gold-tone patterned textile'])
        card['fields']['item_count'] = 2
        card['field_assessment']['item_count'] = {'status': 'DIRECT_EVIDENCE'}
        self.assertEqual(analogue_context(card)['quantity'], 2)
        self.assertIsNone(analogue_context(card)['quantity_hint'])

    def test_verified_card_fields_supply_missing_specifics_and_bind_receipt(self):
        from p115_ebay_metadata import specifics_digest

        card = {'fields': {'material': 'Wool', 'country': 'Unknown'},
                'field_assessment': {'material': {'status': 'DIRECT_EVIDENCE'}}}
        metadata = {'id': '123', 'name': 'Fixture', 'tree_id': '0', 'tree_version': '1',
                    'condition_policy': {'itemConditionRequired': False},
                    'aspects': [{'localizedAspectName':'Material',
                                 'aspectConstraint': {'aspectRequired':True,'aspectMode':'SELECTION_ONLY'},
                                 'aspectValues':[{'localizedValue':'Wool'}]}]}
        checked = verify_specifics(card, metadata)
        self.assertEqual(checked['accepted'], {'Material':['Wool']})
        self.assertEqual(checked['status'], 'METADATA_CHECKED')
        card['field_assessment']['material']['status'] = 'REVIEW'
        self.assertNotEqual(specifics_digest(card), checked['specifics_sha256'])
        self.assertEqual(verify_specifics(card, metadata)['missing_required'], ['Material'])
