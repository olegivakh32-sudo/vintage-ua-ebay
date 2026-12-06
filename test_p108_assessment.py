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
