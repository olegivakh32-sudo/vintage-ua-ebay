from unittest import TestCase

from lotnexo_p099 import summarize


class CommercialAdjudicationTests(TestCase):
    def test_unconfirmed_answer_and_missing_reference_are_not_hits(self):
        rows = summarize([
            ({'identity': ['camera']},
             {'identity': {'reference': ['camera'], 'status': 'CORRECT', 'reported': 'camera'}}),
            ({'identity': ['watch']},
             {'identity': {'reference': ['watch'], 'status': 'UNCONFIRMED', 'reported': 'clock'}}),
            ({}, {'price_usd': {'status': 'CORRECT', 'reported': 99}}),
        ])
        self.assertEqual(rows['object_identity']['accuracy_percent'], 100)
        self.assertEqual(rows['object_identity']['conservative_answer_accuracy_percent'], 50)
        self.assertEqual(rows['object_identity']['confirmed_coverage_percent'], 50)
        self.assertIsNone(rows['price']['accuracy_percent'])
        self.assertEqual(rows['price']['asserted_without_reference'], 1)

    def test_changed_reference_cannot_inherit_previous_verdict(self):
        rows = summarize([({'brand': 'new'}, {'brand': {'reference': 'old', 'status': 'CORRECT'}})])
        self.assertEqual(rows['brand']['without_adjudicated_prediction'], 1)
        self.assertIsNone(rows['brand']['accuracy_percent'])
