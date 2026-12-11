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


    def test_active_asking_requires_independent_comparable_offers(self):
        from datetime import date
        from lotnexo_markets import active_asking_estimate

        today = date(2026, 12, 8)
        subject = {'identity': 'manual camera', 'condition': 'used', 'completeness': 'body', 'quantity': 1}
        offer = subject | {'status': 'ACTIVE', 'currency': 'UAH', 'verification': 'INDEPENDENT_REVIEW',
                           'seller_id': 'first', 'item_price': '100', 'observed_on': today.isoformat(),
                           'url': 'https://www.olx.ua/d/uk/obyavlenie/example-a.html'}
        second = offer | {'seller_id': 'second', 'item_price': '140',
                          'url': 'https://www.olx.ua/d/uk/obyavlenie/example-b.html'}
        estimate = active_asking_estimate([offer, second, second | {'quantity': 2, 'item_price': 900}],
                                          subject, region='UA', as_of=today)
        self.assertEqual((estimate['status'], estimate['price'], estimate['confidence']),
                         ('ACTIVE_ASKING_ESTIMATE', '120.00', 'LOW'))
        duplicate = offer | {'seller_id': 'second', 'url': offer['url'] + '?duplicate'}
        self.assertIsNone(active_asking_estimate([offer, duplicate], subject, region='UA', as_of=today)['price'])

    def test_live_asking_observation_precedes_comparable_estimate(self):
        from datetime import date
        from unittest.mock import Mock, patch
        from commercial_evidence import audit

        url = 'https://www.olx.ua/d/uk/obyavlenie/camera-ID123.html'
        other_url = 'https://www.olx.ua/d/uk/obyavlenie/camera-ID456.html'
        records = [{'status': 'ACTIVE', 'verification': 'INDEPENDENT_REVIEW', 'currency': 'UAH',
                    'identity': 'film camera', 'condition': 'used', 'completeness': 'body',
                    'quantity': 1, 'observed_on': '2026-12-11', 'item_price': '500',
                    'url': source, 'seller_id': str(index)} for index, source in enumerate((url, other_url))]
        album = {'seal': {'photo_sha256': []}, 'frames': []}

        def thumbnails(urls, *, phrase, observations):
            observations.append({'url': url, 'price': '700', 'currency': 'UAH', 'title': 'Плівковий фотоапарат'})
            return []

        cache = Mock()
        cache.exchange.return_value = ['https://www.wikidata.org/wiki/Q1']
        with patch('commercial_evidence.discover_olx_listings', return_value=[url]), \
                patch('commercial_evidence.listing_thumbnails', side_effect=thumbnails), \
                patch('market_evidence.discover_ebay_completed', return_value={'status': 'HTTP_302', 'urls': []}):
            result = audit({'lot': 'LOT-905', 'condition': 'used', 'completeness': 'body'},
                           {'recognition': {'type': 'film camera'}, 'attributes': {}}, {},
                           {'photo_audit': album, 'sale_scope_verified': True, 'sale_quantity': 1,
                            'active_offers': records},
                           cache, today=date(2026, 12, 11), online=True)
        market = result['market_comparison']
        self.assertEqual(market['active_asking']['UA']['sources'], [other_url])
        self.assertIsNone(market['active_asking']['UA']['price'])
        self.assertEqual(market['observed_asking'][0]['price'], '700')
        self.assertIsNone(market['UA']['price'])
