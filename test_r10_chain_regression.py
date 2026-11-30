"""Offline regression for archived Responses, exact catalogue evidence and HOLD taxonomy."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from listing_review import export_review, hold_seo_preview
from museum_photo_evidence import museum_claims
from product_evidence import build_product_evidence
from repair10_acceptance import Repair10Budget
from repair10_review import stored_fields
from terra_live_plan import API
from test_blind_live_pilot import response
from test_holdout10_acceptance import send
from test_mobile import m
from visual_protocol import machine_object, recover_visual_analysis, visual_response_issue


ARCHIVES = Path(__file__).parent / 'test_artifacts' / 'recognition'
R10_EVIDENCE = ARCHIVES / 'lotnexo-r10-46245207009-evidence.zip'


class R10ChainRegressionTests(unittest.TestCase):
    def test_all_stored_provider_response_archives_remain_readable(self):
        seen = {}
        archives = set(ARCHIVES.glob('*-evidence.zip')) | set(ARCHIVES.glob('lotnexo-paid-*.zip'))
        for archive in sorted(archives):
            count = 0
            with ZipFile(archive) as bundle:
                for name in bundle.namelist():
                    if not name.endswith('.json'):
                        continue
                    row = json.loads(bundle.read(name))
                    if not (isinstance(row, dict) and isinstance(row.get('output'), list)
                            and row.get('model') and row.get('usage')):
                        continue
                    count += 1
                    if row.get('text', {}).get('format', {}).get('name') == 'seller_photo_evidence':
                        issue = visual_response_issue(row)
                        self.assertIn(issue, ('', 'incomplete_max_output_tokens', 'incomplete_content_filter',
                                              'refused', 'response_not_complete'))
                        if not issue:
                            report = json.loads(m.extract_openai_text(row))
                            self.assertIsInstance(report['photos'], list)
            seen[archive.name] = count
        self.assertGreaterEqual(len(seen), 13)
        self.assertGreaterEqual(sum(seen.values()), 211)

    def test_original_truncations_recover_roles_and_no_unfinished_fact(self):
        with ZipFile(R10_EVIDENCE) as source:
            rows = [json.loads(source.read(name)) for name in source.namelist()
                    if name.endswith('-photos-response.json')]
            archived = json.loads(source.read('results/R10-10-card.json'))
        self.assertEqual(stored_fields(archived)['material'], 'Ceramic')
        interrupted = [row for row in rows if row['status'] == 'incomplete']
        self.assertEqual(len(interrupted), 3)
        for row in interrupted:
            result = recover_visual_analysis(row, 2)
            self.assertEqual(visual_response_issue(row), 'incomplete_max_output_tokens')
            self.assertEqual(machine_object(result, 'VISUAL_PARTIAL_JSON'), {'reason': 'max_output_tokens'})
            self.assertEqual(set(machine_object(result, 'PHOTO_ROLES_JSON')['roles']), {'1', '2'})
            self.assertEqual(machine_object(result, 'PRODUCT_OBSERVATIONS_JSON'), {'fields': []})
            self.assertEqual(machine_object(result, 'AUTO_FACTS_JSON'), {})
            self.assertEqual(recover_visual_analysis(row, 1), '')
            filtered = row | {'incomplete_details': {'reason': 'content_filter'}}
            self.assertEqual(recover_visual_analysis(filtered, 2), '')

    def test_partial_response_is_metered_once_and_delivered_to_the_local_recovery(self):
        with ZipFile(R10_EVIDENCE) as source:
            raw = json.loads(source.read('results/R10-04-photos-response.json'))
        routes = []

        def transport(session, method, url, **kwargs):
            routes.append(url)
            if url.endswith('/input_tokens'):
                return response({'input_tokens': raw['usage']['input_tokens']})
            self.assertEqual(url, API + '/responses')
            return response(raw)

        with TemporaryDirectory() as folder:
            budget = Repair10Budget(Path(folder) / 'results', 'a' * 40)
            result = send(budget, 'R10-01', 2, transport).json()
            self.assertEqual(result['status'], 'incomplete')
            self.assertTrue(recover_visual_analysis(result, 2))
            attempt = json.loads(budget.path.read_text())['attempts'][0]
            self.assertEqual(attempt['status'], 'LOT_FAILED')
            self.assertTrue(attempt['partial_photo_inventory'])
            self.assertEqual(attempt['metered_usd'], '0.012463')
        self.assertEqual(routes, [API + '/responses/input_tokens', API + '/responses'])

    def test_exact_photo_can_supply_purpose_and_documentary_values(self):
        accession = '1980.124'
        url = f'https://www.clevelandart.org/art/{accession}'
        record = {'accession_number': accession, 'title': 'Box for engraving tools with inlay',
                  'type': 'Woodwork', 'technique': 'Wood and lacquer', 'creation_date': '1900',
                  'measurements': 'Width: 18 cm', 'manufacturer': 'Workshop A', 'model': 'Case 2',
                  'country_of_manufacture': 'France'}
        load = lambda _: (record, {'verified-photo'})
        refs = museum_claims({}, [url], {1: 'verified-photo'}, load=load)
        evidence = build_product_evidence([
            {'field': 'type', 'value': 'Decorative container', 'basis': 'Visible hinged lid',
             'confidence': 95, 'photos': [1]}
        ], refs, {}, {}, 1)
        review = export_review(evidence)
        self.assertEqual(review['type'], 'Box for engraving tools')
        self.assertEqual(review['attributes']['purpose']['value'], 'engraving tools')
        self.assertEqual(review['attributes']['model']['evidence'][0]['references'][0]['url'], url)
        self.assertEqual(review['documentary_dimensions'][0]['value'], 'Width: 18 cm')
        self.assertIsNone(review['measurements']['width_cm']['actual'])
        card = hold_seo_preview(review)
        self.assertEqual(card['item_specifics']['Type'], 'Box for engraving tools')
        self.assertEqual(card['item_specifics']['Model'], 'Case 2')
        self.assertEqual(card['item_specifics']['Brand'], 'Workshop A')
        self.assertIn('Time Period Manufactured', card['item_specifics'])
        self.assertNotIn('Visible model marking:', card['description'])
        self.assertEqual(museum_claims({}, [url], {1: 'wrong-photo'}, load=load), [])

    def test_contextual_leaf_rules_and_marketplace_aspects_stay_checked(self):
        scenarios = [
            ('vanity mirror', 'Mirrors', 'Home & Garden > Home Décor > Mirrors', True),
            ('vanity mirror', 'Mirrors', 'eBay Motors > Parts > Mirrors', False),
            ('set of candle holders', 'Candlesticks & Candelabra', 'Antiques > Candlesticks & Candelabra', True),
            ('sewing box', 'Sewing Boxes & Baskets', 'Crafts > Sewing > Sewing Boxes & Baskets', True),
            ('sewing box', 'Trays', 'Home & Garden > Kitchen > Trays', False),
            ('pyrography pen', 'Wood Burning Tools', 'Crafts > Woodworking > Wood Burning Tools', True),
            ('flask case', 'Flasks', 'Collectibles > Flasks', False),
            ('volumetric flask', 'Lab Flasks', 'Business & Industrial > Lab Glassware > Lab Flasks', True),
            ('volumetric flask', 'Flasks', 'Home & Garden > Barware > Flasks', False),
            ('buckle', 'Belt Buckles', 'Clothing, Shoes & Accessories > Belt Buckles', False),
            ('handheld volt-ohm meter', 'Multimeters',
             'Business & Industrial > Test, Measurement & Inspection > Test Meters & Detectors > Multimeters', True),
            ('handheld volt-ohm meter', 'Multimeters', 'Collectibles > Multimeters', False),
            ('handheld volt-ohm meter case', 'Multimeters',
             'Business & Industrial > Test & Measurement Inspection > Multimeters', False),
            ('bench oscilloscope', 'Oscilloscopes',
             'Business & Industrial > Test, Measurement & Inspection > Oscilloscopes', True),
            ('desk stapler', 'Staplers & Staples', 'Business & Industrial > Office Supplies > Staplers & Staples', True),
            ('staples', 'Staplers', 'Business & Industrial > Office Supplies > Staplers', False),
        ]
        for item, leaf, path, accepted in scenarios:
            with self.subTest(item=item, path=path):
                self.assertEqual(m._category_semantic_match(item, leaf, path)[0], accepted)

        meta = [{'localizedAspectName': 'Type', 'aspectConstraint': {'aspectRequired': True}},
                {'localizedAspectName': 'Brand', 'aspectConstraint': {'aspectRequired': True}}]
        draft = {'hold_preview': True, 'item_specifics': {'type': 'Mirror', 'Unsupported aspect': 'Value'}}
        with patch.object(m, '_current_aspect_metadata', return_value=meta):
            candidate = (1, '9', 'Mirrors', '', 'Home & Garden > Mirrors')
            self.assertEqual(m._p092_choose_complete_category('local', draft, [candidate]), candidate)
        self.assertEqual(draft['category_missing_aspects'], ['Brand'])
        self.assertEqual(draft['category_resolved_aspects'], {'Type': ['Mirror']})

        draft['item_specifics']['Brand'] = 'Verified label'
        other = (0, '10', 'Decorative Mirrors', '', 'Antiques > Decorative Mirrors')
        with patch.object(m, '_current_aspect_metadata', return_value=meta):
            with self.assertRaises(m.CategoryAmbiguityError):
                m._p092_choose_complete_category('local', draft, [candidate, other])
