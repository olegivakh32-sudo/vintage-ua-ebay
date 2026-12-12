from datetime import datetime, timezone, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from p109_economy import (CAP, INPUT_LIMIT, MAXIMUM, OUTPUT_LIMIT, PRICING, TERRA,
                          one_request, payload_for, require_rate_check)
from s1_acceptance import StopRun


class EconomyTests(TestCase):
    def test_price_freshness_and_pin(self):
        now = datetime.now(timezone.utc)
        rates = {'checked_at': now.isoformat(), 'source': PRICING, 'model': TERRA, 'tier': 'default',
                 'input_per_million_usd': '1.00', 'output_per_million_usd': '5.00'}
        require_rate_check(rates, now)
        for invalid in ({}, rates | {'output_per_million_usd': '5.10'},
                        rates | {'checked_at': (now - timedelta(days=2)).isoformat()}):
            with self.assertRaises(StopRun):
                require_rate_check(invalid, now)

    def test_count_first_reserve_once_and_no_tools(self):
        events = []
        def post(route, payload):
            events.append(route)
            self.assertFalse({'tools', 'tool_choice', 'include'} & payload.keys())
            if route.endswith('input_tokens'):
                return {'input_tokens': INPUT_LIMIT}
            self.assertEqual(payload['max_output_tokens'], OUTPUT_LIMIT)
            return {'model': TERRA, 'service_tier': 'default', 'output': [],
                    'usage': {'input_tokens': 11000, 'output_tokens': 1500}}
        with patch('p109_economy.response_issue', return_value=None):
            _, receipt = one_request(payload_for([]), post, lambda cost: events.append(cost),
                                     lambda row: events.append(row['status']), CAP, photo_count=0)
        self.assertEqual(events, ['/responses/input_tokens', MAXIMUM, 'IN_FLIGHT', '/responses', 'COMPLETE'])
        self.assertEqual(Decimal(receipt['metered_usd']), Decimal('.0185'))
        self.assertEqual(receipt['web_calls'], 0)

    def test_invalid_counts_and_budget_cannot_reserve(self):
        for count, cap in ((INPUT_LIMIT + 1, CAP), (None, CAP), (1, CAP + Decimal('.01'))):
            with self.assertRaises(StopRun):
                one_request(payload_for([]), lambda path, _: {'input_tokens': count},
                            lambda _: self.fail('unexpected reserve'), lambda _: None, cap, photo_count=0)

    def test_ambiguous_response_does_not_retry(self):
        events = []
        def post(route, _payload):
            events.append(route)
            if route.endswith('input_tokens'):
                return {'input_tokens': 100}
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            one_request(payload_for([]), post, lambda _: events.append('reserved'),
                        lambda row: events.append(row['status']), CAP, photo_count=0)
        self.assertEqual(events, ['/responses/input_tokens', 'reserved', 'IN_FLIGHT', '/responses'])

    def test_p108_import_maps_photo_evidence_back_to_hold(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import json

        from lotnexo_p105 import ingest
        from owner_photo_trial_live import APPROVAL, evidence_archive
        from p109_economy import product_card

        with TemporaryDirectory() as directory:
            root = Path(directory)
            candidate = {'lot': 'LOT-004', 'archive_sha256': 'a' * 64, 'photo_sha256': ['b' * 64]}
            source = {'lot': 'LOT-004', 'archive_sha256': 'c' * 64, 'photo_sha256': ['d' * 64, 'e' * 64]}
            (root / 'case.json').write_text(json.dumps(source | {'photo_sha256': source['photo_sha256'][::-1]}))
            vision = {'photos': [{'photo': 1, 'role': 'EBAY_PRODUCT', 'scene': 'FULL_SET', 'confidence': 95}],
                      'facts': {}, 'scope': {}, 'physical': {}, 'summary': 'Visible brushed metal',
                      'observations': [{'field': 'material', 'value': 'Metal', 'photos': [1],
                                        'confidence': 99, 'basis': 'Exposed brushed metal body'},
                                       {'field': 'completeness', 'value': 'Body only', 'photos': [1],
                                        'confidence': 98, 'basis': 'Only the camera body is visible'}]}
            ledger = {'blind_sha256': candidate['archive_sha256'], 'status': 'AWAIT_INDEPENDENT_REVIEW',
                      'attempts': [{'metered_usd': '0.01'}], 'profile': 'P109_ECONOMY'}
            card, review = product_card({'output_text': json.dumps(vision)}, candidate, ledger)
            job = root / APPROVAL
            evidence = job / 'evidence'
            evidence.mkdir(parents=True)
            entries = {job / 'reservation.json': candidate,
                       job / 'lineage.json': {'candidate': candidate, 'source': source,
                           'frames': [{'source_index': 1, 'analysis_index': 1,
                                       'original_sha256': 'd' * 64, 'analysis_sha256': 'b' * 64}]},
                       evidence / 'LOT-004-card.json': card,
                       evidence / 'commercial-review.json': review, evidence / 'run.json': ledger}
            for path, entry in entries.items():
                path.write_text(json.dumps(entry))
            bundle = root / 'analysis-evidence.zip'
            bundle.write_bytes(evidence_archive(root))
            ingest(root, bundle, economy=True)
            output = json.loads((root / 'commercial.json').read_text())
            self.assertEqual(output['hold_photo_mapping'], {'1': 2})
            self.assertEqual(output['field_assessment']['material']['photos'], [2])
            self.assertEqual(output['fields']['material'], 'Metal')
            self.assertEqual(output['fields']['completeness'], 'Body only')
            self.assertEqual(output['field_assessment']['completeness']['photos'], [2])
            self.assertIsNone(output['fields']['model'])
            self.assertFalse(output['publication_enabled'])

    def test_exact_official_model_url_and_kyiv_date(self):
        from p109_economy import MODEL_PRICING
        now = datetime(2026, 12, 6, 22, 45, tzinfo=timezone.utc)
        rates = {'checked_on': '2026-12-07', 'source': MODEL_PRICING, 'model': TERRA, 'tier': 'default',
                 'input_per_million_usd': '1.00', 'output_per_million_usd': '5.00'}
        require_rate_check(rates, now)
        for changed in (rates | {'checked_on': '2026-12-06'},
                        rates | {'source': MODEL_PRICING + '?unchecked=1'}):
            with self.assertRaises(StopRun):
                require_rate_check(changed, now)

    def test_prior_count_uses_one_generation_and_does_not_repeat_the_count(self):
        events = []
        def post(route, _payload):
            events.append(route)
            return {'model': TERRA, 'service_tier': 'default', 'output': [],
                    'usage': {'input_tokens': 33551, 'output_tokens': 2400}}
        with patch('p109_economy.response_issue', return_value=None):
            _, report = one_request(payload_for([]), post, lambda cost: events.append(cost),
                                    lambda _: None, CAP, photo_count=0, prior_count=33551)
        self.assertEqual(events, [Decimal('.045551'), '/responses'])
        self.assertEqual(report['count_run_id'], '47912802621')
        self.assertEqual(Decimal(report['metered_usd']), Decimal('.045551'))

    def test_pinned_count_receipt_rejects_replacement(self):
        from p109_economy import verified_prior_count
        with self.assertRaisesRegex(StopRun, 'P109_COUNT_RECEIPT_DIGEST_MISMATCH'):
            verified_prior_count({}, {}, b'{}')


class P114BudgetTests(TestCase):
    def test_over_budget_count_cannot_reserve_or_generate(self):
        events = []

        def provider(path, payload):
            events.append(path)
            return {'input_tokens': 28_001}

        with self.assertRaisesRegex(StopRun, 'P109_INPUT_LIMIT'):
            one_request(payload_for([]), provider, lambda cost: events.append('reserve'),
                        lambda row: events.append('journal'), Decimal('0.04'),
                        photo_count=0, input_ceiling=28_000)
        self.assertEqual(events, ['/responses/input_tokens'])
