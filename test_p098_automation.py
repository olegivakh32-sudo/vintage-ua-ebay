from base64 import b64encode
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from analysis_admission import AUDIENCE
from commercial_evidence import ResearchCache, audit
from lotnexo_markets import compare_markets
from lotnexo_quality import documented_cohort, score
from lotnexo_signed_analysis import authorize
from market_profit import RATE_URL
from s1_acceptance import StopRun


class AutomationTests(TestCase):
    def test_private_envelope_binds_hash_revision_and_cap(self):
        private = Ed25519PrivateKey.generate()
        key = private.public_key().public_bytes_raw()
        revision, digest = 'f' * 40, 'a' * 64
        payload = json.dumps({'id': str(uuid4()), 'audience': AUDIENCE, 'lot': 'LOT-055',
                              'archive_sha256': digest, 'revision': revision, 'maximum_usd': '0.50',
                              'expires_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}).encode()
        envelope = {'payload': b64encode(payload).decode(), 'signature': b64encode(private.sign(payload)).decode()}
        self.assertEqual(str(authorize(envelope, key, digest, revision)[1]), '0.50')
        with self.assertRaises(StopRun):
            authorize(envelope, key, 'b' * 64, revision)

    def test_frozen_cohort_and_currency_separated_quality(self):
        cohort = documented_cohort(Path('benchmark_acceptance_cohort.csv'))
        self.assertGreaterEqual(len(cohort), 50)
        self.assertGreaterEqual(len({case['group'] for case in cohort.values()}), 2)
        self.assertIsNone(score(cohort, {})['overall']['accuracy_percent'])
        reference = {'source': 'https://example.org/receipt', 'value': '30', 'unit': 'USD', 'absolute_tolerance': '2'}
        result = score({'a': {'group': 'A', 'fields': {'price': reference, 'category': reference}}},
                       {'a': {'price': {'value': 31, 'unit': 'USD'}}})
        self.assertEqual(result['overall']['accuracy_percent'], 100)
        self.assertEqual(result['overall']['coverage_percent'], 50)
        mismatch = score({'a': {'group': 'A', 'fields': {'price': reference}}},
                         {'a': {'price': {'value': 31, 'unit': 'UAH'}}})
        self.assertEqual(mismatch['overall']['accuracy_percent'], 0)

    def test_us_and_ua_sales_remain_separate_with_dated_nbu_conversion(self):
        today = date(2026, 12, 5)
        subject = {'identity': 'Camera', 'condition': 'Working', 'completeness': 'Body only'}
        common = subject | {'status': 'SOLD', 'verification': 'MARKETPLACE_COMPLETED_SALE', 'sold_date': today.isoformat()}
        us = [common | {'currency': 'USD', 'item_price_usd': str(40 + n),
                        'url': f'https://www.ebay.com/itm/12345678{n}'} for n in range(3)]
        ua = [common | {'currency': 'UAH', 'item_price_uah': str(1600 + n * 40),
                        'url': f'https://violity.com/12345{n}-camera'} for n in range(3)]
        self.assertEqual(compare_markets(us, ua, subject, as_of=today)['status'], 'NEEDS_CURRENT_NBU_RATE')
        rate = {'value': '40', 'source': RATE_URL, 'effective_on': today.isoformat()}
        result = compare_markets(us, ua, subject, as_of=today, rate=rate)
        self.assertEqual(result['UA']['price'], '1640.00')
        self.assertEqual(result['ua_in_usd'], '41.00')
        self.assertEqual(compare_markets(us, ua[:1], subject, as_of=today, rate=rate)['status'], 'NEEDS_COMPARABLE_SALES')

    def test_free_fallback_and_private_cache(self):
        with TemporaryDirectory() as root:
            cache = ResearchCache(Path(root) / 'cache.db')
            primary = Mock(return_value={'status': 'UNAVAILABLE', 'urls': []})
            fallback = Mock(return_value={'status': 'DISCOVERY_ONLY', 'urls': ['https://www.wikidata.org/wiki/Q42']})
            with patch('commercial_evidence.archive_search', primary), patch('commercial_evidence.catalogue_fallback', fallback):
                args = ({'lot': 'LOT-011'}, {'recognition': {'type': 'camera'}}, {}, {}, cache)
                first = audit(*args, today=date(2026, 12, 5), online=True)
                second = audit(*args, today=date(2026, 12, 5), online=True)
            self.assertEqual(first['catalogue_fallback']['status'], 'DISCOVERY_ONLY')
            self.assertEqual(second['cached_source_leads'], ['https://www.wikidata.org/wiki/Q42'])
            primary.assert_called_once()
            fallback.assert_called_once()
