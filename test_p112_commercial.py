from unittest import TestCase

from p111_research import visual_search_plan
from p112_commercial import provisional_shipping, status_label
from commercial_evidence import shipping_review


class CommercialIntelligenceTests(TestCase):
    def test_assumed_parcel_weight_is_conditional(self):
        package = {}
        estimate = provisional_shipping(shipping_review(package, {}), package)
        self.assertEqual(estimate['packed_weight_kg'], 0.5)
        self.assertEqual(estimate['packed_weight_basis'], 'ASSUMED_500_G')
        self.assertEqual(estimate['conditional_postage_usd'], 12)
        self.assertNotIn('base_usd', estimate)
        self.assertIn('габаритів', status_label(estimate['status']))

    def test_known_oversize_removes_postage_estimate(self):
        package = {'length_cm': {'value': '61', 'status': 'SELLER_VERIFIED'}}
        estimate = provisional_shipping(shipping_review(package, {}), package)
        self.assertIsNone(estimate['conditional_postage_usd'])

    def test_focus_search_leaves_serial_numbers_local(self):
        observed = {'status': 'PHOTO_OBSERVATION', 'photos': [2]}
        plan = visual_search_plan('Illustrated paper cards', {
            'feature': [observed | {'value': 'Colorful cartoon turtles'}],
            'marking': [observed | {'value': 'X903', 'marking_kind': 'MODEL_NUMBER'},
                        observed | {'value': '17634', 'marking_kind': 'SERIAL_NUMBER'}],
        })
        self.assertEqual({row['kind'] for row in plan}, {'MODEL_NUMBER', 'VISIBLE_FEATURE'})
        self.assertNotIn('17634', str(plan))
