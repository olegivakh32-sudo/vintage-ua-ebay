from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from p114_batch_real import run_ready
from s1_acceptance import StopRun


class P114ReservationTests(TestCase):
    def test_public_key_reaches_first_reservation_before_provider(self):
        row = {'lot': 'LOT-001'}
        scope = {'lot': 'LOT-001', 'archive_sha256': 'a' * 64, 'revision': 'b' * 40}
        maximum = Decimal('0.028389')
        ready = [(row, None, None, None, scope, b'grant', b'signature', maximum)]
        public = b'p' * 32
        with TemporaryDirectory() as directory, patch(
                'p114_batch_real.reserve_grant', side_effect=StopRun('test-stop')) as reserve, patch(
                'p114_batch_real.provider') as provider:
            with self.assertRaisesRegex(StopRun, 'test-stop'):
                run_ready(ready, Path(directory), scope['revision'], public, 'test-secret', {})
            reserve.assert_called_once_with(b'grant', b'signature', public, **scope,
                                            maximum_plan_usd=maximum)
            provider.assert_not_called()
