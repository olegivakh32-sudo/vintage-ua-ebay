from unittest import TestCase
from unittest.mock import patch

from p108_assessment import field_assessment, manufacturer, profit


class ProductAssessmentTests(TestCase):
    def test_evidence_is_field_specific_and_hypotheses_stay_in_review(self):
        values = {'brand': 'Example', 'weight_kg': None, 'material': 'Wood'}
        evidence = {
            'brand': [{'value': 'Example', 'status': 'PHOTO_OBSERVATION', 'photos': [2]}],
            'weight_kg': [{'value': 1, 'status': 'SHIPPING_ESTIMATE'}],
            'material': [{'value': 'Wood', 'status': 'CATALOGUE_REFERENCE',
                          'references': [{'url': 'https://example.org/spec'}]},
                         {'value': 'Metal', 'status': 'HYPOTHESIS'}],
        }
        result = field_assessment(values, evidence)
        self.assertEqual(result['brand'], {'status': 'DIRECT_EVIDENCE', 'photos': [2], 'sources': []})
        self.assertEqual(result['weight_kg']['status'], 'REVIEW')
        self.assertEqual(result['material']['sources'], ['https://example.org/spec'])
        self.assertIsNone(manufacturer(evidence))

    def test_profit_with_missing_cost_cannot_be_presented_as_estimate(self):
        with patch('p108_assessment.projection', return_value={'net': 10, 'margin': 5, 'missing': ['fees']}):
            self.assertEqual(profit({}), {'status': 'REVIEW', 'markets': {}})

    def test_exact_catalogue_is_reference_and_photo_remains_a_separate_measurement(self):
        from official_product_sources import manufacturer_reference
        from p108_assessment import measurement_references

        reference = manufacturer_reference('Casio', 'F-91W-1')
        fields = {'weight_kg': .022}
        evidence = {'weight_kg': [{'value': .022, 'status': 'PHOTO_MEASUREMENT', 'photos': [4]}]}
        result = measurement_references(reference, fields, evidence, {})
        self.assertEqual(result['catalogue']['weight_kg']['value'], '0.021')
        self.assertEqual(result['catalogue']['weight_kg']['status'], 'REFERENCE_ONLY')
        self.assertEqual(result['photo_evidence']['weight_kg'], [4])
        self.assertEqual(fields['weight_kg'], .022)
        self.assertFalse(measurement_references(manufacturer_reference('Casio', 'F-91W'), fields,
                                                evidence, {})['catalogue'])
