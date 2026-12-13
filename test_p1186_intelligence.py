from unittest import TestCase

from p1186_intelligence import attach, reconcile


class EvidenceFusionTests(TestCase):
    def setUp(self):
        self.album = {'seal': {'archive_sha256': 'seal', 'photo_sha256': ['a', 'b', 'c']}, 'frames': [
            {'photo': 1}, {'photo': 2, 'instrument_hint': 'display', 'scale_weight_kg': .071},
            {'photo': 3, 'instrument_hint': 'ruler'},
        ]}

    def test_type_refinement_and_unresolved_competing_type(self):
        def result(value):
            return {'status': 'PHOTO_OBSERVATION', 'value': value, 'photos': [1]}
        evidence = {'type': [result('basket'), result('woven basket')]}
        self.assertEqual(reconcile(evidence, self.album)['type']['value'], 'woven basket')
        evidence['type'].append(result('vase'))
        self.assertEqual(reconcile(evidence, self.album)['type']['status'], 'CONFLICT')

    def test_catalogue_reconciles_visual_disagreement_and_exposes_it(self):
        reviewed = {'status': 'CATALOGUE_REFERENCE', 'value': 'jar', 'photos': [1],
                    'catalogue_photo_match': True, 'references': [{'url': 'https://example.org/jar'}]}
        case = {'type': [reviewed, {'status': 'PHOTO_OBSERVATION', 'value': 'vase', 'photos': [1]}]}
        row = reconcile(case, self.album)['type']
        self.assertEqual((row['status'], row['value']), ('CONFIRMED_WITH_ALTERNATIVES', 'jar'))
        case['type'].append(dict(reviewed, value='pitcher'))
        self.assertEqual(reconcile(case, self.album)['type']['status'], 'CONFLICT')

    def test_weight_reads_the_same_frame_and_ruler_has_independent_geometry(self):
        def measure(value, slot):
            return [{'value': value, 'status': 'PHOTO_MEASUREMENT', 'photos': [slot]}]
        facts = {'weight_kg': measure(.071, 2), 'length_cm': measure(5, 3)}
        self.assertEqual(reconcile(facts, self.album)['weight_kg']['value'], .071)
        self.assertEqual(reconcile(facts, self.album)['length_cm']['value'], 5)
        facts['weight_kg'] = measure(.17, 2)
        self.assertEqual(reconcile(facts, self.album)['weight_kg']['status'], 'CONFLICT')
        facts['weight_kg'] = measure(.071, 1)
        self.assertIsNone(reconcile(facts, self.album)['weight_kg']['value'])

    def test_paid_ledger_preserved_and_foreign_photos_rejected(self):
        card = {'hold_archive_sha256': 'seal', 'p115_analysis': {'status': 'PAID_COMPLETE', 'spent_usd_micros': 11}}
        self.assertIs(attach(card, self.album), card)
        self.assertEqual(card['p115_analysis']['spent_usd_micros'], 11)
        with self.assertRaisesRegex(ValueError, 'scope mismatch'):
            attach(card, {'seal': {'archive_sha256': 'other'}})

    def test_competing_visual_function_is_held_without_independent_source(self):
        fields = {'type': [{'value': 'decorative plaque', 'status': 'PHOTO_OBSERVATION', 'photos': [1, 2]},
                           {'value': 'stamp seal', 'status': 'HYPOTHESIS', 'photos': [1]}]}
        row = reconcile(fields, self.album)['type']
        self.assertEqual((row['status'], row['value']), ('REVIEW', None))
        self.assertEqual(len(row['evidence']), 2)

    def test_corroborated_ocr_flags_incompatible_vision_model(self):
        from unittest.mock import patch

        with patch('p114_recognition.catalogue_photo_leads', return_value=[{
            'confidence': 'CORROBORATED_MARKING', 'photos': [1, 2],
            'reference': {'source': 'https://example.org/model', 'brand': 'Example',
                          'model': 'A200', 'object_type': 'camera'},
        }]):
            data = attach({'recognition_evidence': {'model': [
                {'value': 'A100', 'status': 'PHOTO_OBSERVATION', 'photos': [1]},
            ]}}, self.album)
        self.assertEqual(data['multisource']['fields']['model']['status'], 'REVIEW')
        self.assertEqual(data['recognition_evidence']['model'][0]['value'], 'A100')
