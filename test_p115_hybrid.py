from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from lotnexo_p105 import load, save_case
from p109_economy import MODEL_PRICING, TERRA
from p115_hybrid import count_receipt, prepare_hold
from s1_acceptance import StopRun
import test_p107_upload


class HybridTests(TestCase):
    def test_hold_selection_and_count_only_ceiling(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            photos = test_p107_upload.P107UploadTests.pictures(7)
            case = root / save_case(root, 'LOT-001', [BytesIO(raw) for raw in photos], 1, preserve_order=True)
            hold = case / 'originals.zip'
            before = hold.read_bytes()
            digest = load(case / 'case.json')['archive_sha256']
            plan = {'hold_archive_sha256': digest, 'worker': list(range(1, 8)),
                    'roles': {2: 'markings', 3: 'display', 4: 'ruler', 5: 'defect', 6: 'service'}}
            prepared = prepare_hold(case, plan, root, legacy_fixture=True)
            self.assertEqual(hold.read_bytes(), before)
            self.assertEqual(prepared.receipt['hold_sha256'], digest)
            self.assertEqual(prepared.receipt['source_indices'][:5], [1, 2, 3, 4, 5])
            from p115_hybrid import rebuild_counted
            replay = root / 'replay'
            replay.mkdir()
            self.assertEqual(rebuild_counted(case, prepared.receipt, replay).payload, prepared.payload)
            self.assertNotIn(6, prepared.receipt['source_indices'])
            rate = {'checked_at': datetime.now(timezone.utc).isoformat(), 'source': MODEL_PRICING,
                    'model': TERRA, 'tier': 'default', 'input_per_million_usd': '1.00',
                    'output_per_million_usd': '5.00'}
            for tokens, status in ((28000, 'OWNER_APPROVAL_REQUIRED'), (37000, 'OVER_TARGET')):
                with self.subTest(tokens=tokens):
                    post = mock.Mock(return_value={'input_tokens': tokens})
                    receipt = count_receipt(prepared, rate, post)
                    self.assertEqual(post.call_args.args[0], '/responses/input_tokens')
                    self.assertEqual(receipt['input_tokens'], tokens)
                    self.assertEqual(receipt['status'], status)
                    self.assertFalse(receipt['budget_reserved'])
                    self.assertEqual(receipt['payload_sha256'], prepared.receipt['payload_sha256'])

            stale = rate | {'checked_at': '2020-01-01T00:00:00+00:00'}
            post = mock.Mock()
            with self.assertRaisesRegex(StopRun, 'P109_CURRENT_PRICE_NOT_VERIFIED'):
                count_receipt(prepared, stale, post)
            post.assert_not_called()

    def test_reviewed_roles_override_automatic_false_matches(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            photos = test_p107_upload.P107UploadTests.pictures(18)
            case = root / save_case(root, 'LOT-001', [BytesIO(raw) for raw in photos], 18, preserve_order=True)
            before = (case / 'originals.zip').read_bytes()
            seal = load(case / 'case.json')['archive_sha256']
            plan = {'hold_archive_sha256': seal, 'worker': list(range(1, 18)), 'roles': {18: 'ruler'}}
            result = prepare_hold(case, plan, root, role_overrides={'1': 'scale', '18': 'product'}, legacy_fixture=True)
            self.assertEqual(result.receipt['source_indices'][:2], [18, 1])
            self.assertEqual(result.receipt['source_roles']['18'], 'product')
            self.assertEqual(result.receipt['source_roles']['1'], 'scale')
            self.assertEqual((case / 'originals.zip').read_bytes(), before)

    def test_server_counter_uses_fixed_endpoint_and_returns_count_without_price(self):
        from p115_hybrid import CountOnly, Prepared, payload_digest
        from terra_live_plan import API

        payload = {'model': TERRA, 'input': []}
        prepared = Prepared(payload, {}, {'payload_sha256': payload_digest(payload),
                                          'paid_requests': 0, 'budget_reserved': False})
        counter = CountOnly('test-secret')
        with mock.patch('p115_hybrid.requests.post') as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {'input_tokens': 27123}
            result = counter.receipt(prepared)
            self.assertEqual(post.call_args.args, (API + '/responses/input_tokens',))
            self.assertFalse(post.call_args.kwargs['allow_redirects'])
            self.assertEqual(result['input_tokens'], 27123)
            self.assertEqual(result['status'], 'COUNTED_RATE_UNVERIFIED')
            self.assertNotIn('maximum_usd', result)
            payload['input'].append({'role': 'user'})
            post.reset_mock()
            with self.assertRaisesRegex(ValueError, 'P115_HYBRID_PAYLOAD_MISMATCH'):
                counter.receipt(prepared)
            post.assert_not_called()
