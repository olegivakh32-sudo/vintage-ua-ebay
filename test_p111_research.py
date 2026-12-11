from unittest import TestCase
from unittest.mock import MagicMock

from commercial_evidence import independent_score
from p111_research import compare_verified_analogues, evidence_phrase, met_discovery, regional_queries


class ResearchTests(TestCase):
    def test_exact_variant_two_hosts_agree_without_treating_packaging_as_item(self):
        base = {'brand': 'Example', 'model': 'X-1', 'variant_verified': True, 'quantity': 1,
                'provenance': 'INDEPENDENT_REVIEW', 'measurement_basis': 'ITEM_ONLY',
                'measurements': {'weight_kg': '.15'}}
        rows = [base | {'url': 'https://maker.example/a', 'source_object_id': 'a'},
                base | {'url': 'https://archive.example/b', 'source_object_id': 'b',
                        'measurements': {'weight_kg': '.151'}},
                base | {'url': 'https://copy.example/a', 'source_object_id': 'a'},
                base | {'url': 'https://seller.example/box', 'source_object_id': 'box',
                        'measurement_basis': 'PACKED'},
                base | {'url': 'https://seller.example/other', 'source_object_id': 'c', 'model': 'X-2'}]
        value = compare_verified_analogues(rows, {'brand': 'Example', 'model': 'X-1'}, [])
        self.assertEqual(value['status'], 'REFERENCE_ONLY')
        self.assertEqual(value['rejected'], 2)
        self.assertEqual(value['measurements']['weight_kg']['high'], '0.151')

    def test_exact_photo_without_verified_model_is_evidence_but_no_consensus(self):
        value = compare_verified_analogues([{'url': 'https://museum.example/a', 'source_object_id': 'a',
                                            'provenance': 'INDEPENDENT_REVIEW', 'asset_sha256': 'a' * 64}],
                                          {}, ['a' * 64])
        self.assertEqual(value['matched'][0]['match'], 'EXACT_PHOTO')
        self.assertEqual(value['status'], 'REVIEW')

    def test_public_fallback_has_only_leads_and_never_searches_serial_numbers(self):
        phrase = evidence_phrase('radio', {'marking': [
            {'status': 'PHOTO_OBSERVATION', 'photos': [1], 'value': 'private-1234', 'marking_kind': 'SERIAL'},
            {'status': 'PHOTO_OBSERVATION', 'photos': [2], 'value': 'Model X-1', 'marking_kind': 'MODEL_NUMBER'},
        ]})
        self.assertEqual(phrase, 'radio Model X-1')
        self.assertEqual({row['region'] for row in regional_queries(phrase)}, {'US', 'UA', 'EU'})
        http = MagicMock()
        reply = http.return_value.__enter__.return_value
        reply.status_code = 200
        reply.iter_content.return_value = [b'{"objectIDs":[32]}']
        self.assertEqual(met_discovery(phrase, get=http)['status'], 'DISCOVERY_ONLY')

    def test_accuracy_and_coverage_have_separate_denominators(self):
        ref = {name: {'value': value, 'source': 'independent', 'provenance': 'INDEPENDENT_REVIEW'}
               for name, value in [('type', 'radio'), ('brand', 'A'), ('model', 'B')]}
        report = independent_score({'type': 'radio', 'brand': 'C'}, ref)
        self.assertEqual(report['accuracy_percent'], 50)
        self.assertEqual(report['answer_coverage_percent'], 66.67)
        self.assertEqual(report['verified_coverage_percent'], 33.33)
        self.assertEqual(report['missing'], 1)

    def test_photo_audit_does_not_accept_another_album(self):
        from p111_research import photo_audit_leads

        audit = {'seal': {'photo_sha256': ['a']}, 'frames': [{'photo': 1, 'ocr_candidates': ['text']}]}
        self.assertEqual(photo_audit_leads(audit, ['a'])['frames_with_ocr'], 1)
        with self.assertRaisesRegex(ValueError, 'P111_PHOTO_AUDIT_SCOPE_MISMATCH'):
            photo_audit_leads(audit, ['b'])

    def test_localized_model_with_unrelated_and_wrong_variant_titles(self):
        from p111_research import ukrainian_query
        from p112_visual_search import matching_olx_title
        query = ukrainian_query('Vintage film camera AE-1 with leather strap')
        self.assertEqual(query, 'плівковий фотоапарат AE-1')
        self.assertTrue(matching_olx_title(query, 'Плівковий фотоапарат Canon AE-1'))
        self.assertFalse(matching_olx_title(query, 'Плівковий фотоапарат Canon AE-2'))
        self.assertFalse(matching_olx_title(query, 'Черевики шкіряні'))
