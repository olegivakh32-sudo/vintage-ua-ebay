from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from analysis_admission import AUDIENCE, reserve_grant, verify_grant
from commercial_evidence import ResearchCache, category_review, independent_score, query_plan, shipping_review
from s1_acceptance import StopRun


class CommercialTests(unittest.TestCase):
    def test_cache_expiration_and_identity_separation(self):
        with TemporaryDirectory() as directory:
            cache = ResearchCache(Path(directory) / 'cache.db')
            camera = query_plan('digital camera', (), 'Example', 'M1')
            textile = query_plan('woven blanket')
            urls = ['https://archive.org/details/camera']
            self.assertEqual(cache.exchange(camera, urls, now=1), [])
            self.assertEqual(cache.exchange(camera, (), now=2), urls)
            self.assertEqual(cache.exchange(textile, (), now=2), [])
            self.assertEqual(cache.exchange(camera, (), now=700_000), [])

    def test_accuracy_and_coverage_are_independent(self):
        reference = {field: {'value': value, 'source': 'signed inventory', 'provenance': 'INDEPENDENT_REVIEW'}
                     for field, value in {'type': 'Camera', 'model': 'AB', 'country': 'Japan'}.items()}
        self.assertIsNone(independent_score({}, None)['accuracy_percent'])
        score = independent_score({'type': 'camera', 'model': 'wrong'}, reference)
        self.assertEqual(score['accuracy_percent'], 50)
        self.assertEqual(score['verified_coverage_percent'], 33.33)
        self.assertEqual(score['fields']['country'], 'MISSING')

    def test_shipping_requires_packed_evidence_and_category_requires_verified_leaf(self):
        self.assertEqual(shipping_review({}, {})['status'], 'NEEDS_VERIFIED_PACKED_MEASUREMENTS')
        packed = {name: {'value': value, 'status': 'SELLER_VERIFIED'}
                  for name, value in zip(('weight_kg', 'length_cm', 'width_cm', 'height_cm'), (.12, 12, 10, 3))}
        self.assertEqual(shipping_review(packed, {})['base_usd'], 7)
        row = {'id': '12', 'path': ['Cameras', 'Digital Cameras'], 'marketplace': 'EBAY_US',
               'leaf_verified': True, 'period_specific': True, 'period': '1990s'}
        self.assertIsNone(category_review('digital camera', [row])['category_id'])
        self.assertEqual(category_review('digital camera', [row], verified_period='1990s')['category_id'], '12')


class AdmissionTests(unittest.TestCase):
    def test_signed_scope_expired_grant_and_atomic_reuse(self):
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw()
        now = datetime.now(timezone.utc)
        scope = {'lot': 'LOT-011', 'archive_sha256': 'b' * 64, 'revision': 'a' * 40}
        payload = json.dumps(scope | {'audience': AUDIENCE, 'id': str(uuid4()),
                                     'maximum_usd': '0.93', 'expires_at': (now + timedelta(hours=1)).isoformat()}).encode()
        signature = key.sign(payload)
        with self.assertRaises(StopRun):
            verify_grant(payload, signature, public, **(scope | {'lot': 'LOT-012'}), now=now)
        with self.assertRaises(StopRun):
            verify_grant(payload, signature, public, **scope, now=now + timedelta(hours=2))
        with patch('analysis_admission.subprocess.run', side_effect=[
            SimpleNamespace(returncode=0, stdout=scope['revision']),
            SimpleNamespace(returncode=1, stdout=''),
        ]) as provider:
            with self.assertRaises(StopRun):
                reserve_grant(payload, signature, public, **scope, maximum_plan_usd=Decimal('0.94'))
            provider.assert_not_called()
            reserve_grant(payload, signature, public, **scope, maximum_plan_usd=Decimal('0.9'))
            with self.assertRaises(StopRun):
                reserve_grant(payload, signature, public, **scope, maximum_plan_usd=Decimal('0.9'))
            self.assertEqual(provider.call_count, 2)
