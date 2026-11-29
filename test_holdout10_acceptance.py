from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import requests

from holdout10_acceptance import (ARCHIVE, CAP, PHOTO_COUNTS, REPOSITORY, STAGE, TAG, WORKFLOW,
                                  Holdout10Budget, authorized_revision, blind_inputs, sealed_plan)
from s1_acceptance import StopRun, run_lots
from terra_live_plan import API, TERRA
from test_blind_live_pilot import response
from test_mobile import m
from test_s1_acceptance import RESEARCH, VISUAL
from visual_protocol import VISUAL_TEXT


REVISION = 'a' * 40


def paid_reply(payload, statement, inputs, outputs, searches):
    text = statement if isinstance(statement, str) else json.dumps(statement)
    return response({'model': TERRA, 'service_tier': 'default', 'status': 'completed',
                     'usage': {'input_tokens': inputs, 'output_tokens': outputs},
                     'tool_usage': {'web_search': {'num_requests': searches}} if payload.get('tools') else {},
                     'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}]})


def payload(photos, search=False):
    request = {'model': TERRA, 'reasoning': {'effort': 'low'}, 'input': [{'role': 'user', 'content': [
        {'type': 'input_text', 'text': 'Fixture'}, *[{'type': 'input_image', 'image_url': 'fixture'}] * photos]}]}
    if search:
        return request | {'tools': [{'type': 'web_search'}], 'max_output_tokens': 5000, 'max_tool_calls': 2}
    return request | {'text': VISUAL_TEXT, 'max_output_tokens': 2000}


def send(budget, lot, count, transport, search=False):
    wire = budget.bind(lot, payload(count, search))
    if search:
        wire['include'] = ['web_search_call.action.sources']
    return budget.send(transport, None, {'json': wire, 'headers': {}})


class Holdout10AcceptanceTests(unittest.TestCase):
    def test_h10_needs_exact_one_time_ref_and_durable_reservation(self):
        plan = sealed_plan(verify_runtime=False)
        self.assertEqual(plan['photo_counts'], PHOTO_COUNTS)
        self.assertEqual(Decimal(plan['execution_cap_usd']), CAP)
        env = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'push', 'GITHUB_REPOSITORY': REPOSITORY,
               'GITHUB_REF': TAG, 'GITHUB_WORKFLOW_REF': f'{REPOSITORY}/{WORKFLOW}@{TAG}',
               'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': REVISION, 'ALLOW_PAID_AI': '0',
               'ENABLE_LIVE_PUBLISH': '0', 'P094_PILOT_OPENAI_API_KEY': 'fixture-only'}
        with (patch.dict('os.environ', env, clear=True),
              patch('holdout10_acceptance.date') as clock):
            clock.today.return_value = date(2026, 11, 28)
            self.assertEqual(authorized_revision(False)[0], REVISION)
            with self.assertRaises(StopRun):
                authorized_revision(True)
            with patch.dict('os.environ', {'LOTNEXO_H10_RESERVED': REVISION}):
                self.assertEqual(authorized_revision(True)[0], REVISION)
                for key, value in (('GITHUB_RUN_ATTEMPT', '2'), ('GITHUB_REF', 'refs/heads/main'),
                                   ('ENABLE_LIVE_PUBLISH', '1')):
                    with patch.dict('os.environ', {key: value}), self.assertRaises(StopRun):
                        authorized_revision(True)
            clock.today.return_value = date(2026, 12, 11)
            with self.assertRaises(StopRun):
                authorized_revision(False)

    def test_full_reserve_is_checked_before_transport_and_paid_responses_survive(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / 'results'
            budget = Holdout10Budget(output, REVISION)
            transmitted = []

            def transport(session, method, url, **kwargs):
                self.assertEqual(method, 'POST')
                if url == API + '/responses/input_tokens':
                    return response({'input_tokens': 10000 if kwargs['json'].get('tools') else 8000})
                self.assertEqual(url, API + '/responses')
                ledger = json.loads(budget.path.read_bytes())
                self.assertLessEqual(Decimal(ledger['metered_usd']) + Decimal(ledger['unsettled_reserve_usd']), CAP)
                transmitted.append(ledger['attempts'][-1]['step'])
                if kwargs['json'].get('tools'):
                    return paid_reply(kwargs['json'], RESEARCH, 424000, 5000, 2)
                frames = sum(item['type'] == 'input_image' for item in kwargs['json']['input'][0]['content'])
                view = VISUAL | {'photos': [VISUAL['photos'][0] | {'photo': slot} for slot in range(1, frames + 1)]}
                return paid_reply(kwargs['json'], view, 8000, 2000, 0)

            send(budget, 'H10-01', 1, transport)
            send(budget, 'H10-01', 1, transport, search=True)
            budget.finish_lot('H10-01')
            send(budget, 'H10-02', 2, transport)
            with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
                send(budget, 'H10-02', 2, transport, search=True)
            self.assertEqual(transmitted, ['photos', 'research', 'photos'])
            self.assertEqual(len(list(output.glob('*-response.json'))), 3)
            ledger = json.loads(budget.path.read_bytes())
            self.assertEqual(ledger['stage'], STAGE)
            self.assertEqual(Decimal(ledger['metered_usd']), Decimal('0.94150'))
            self.assertEqual(ledger['unsettled_reserve_usd'], '0')
            self.assertEqual(ledger['free_input_count']['lot'], 'H10-02')
            with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
                budget.send(transport, None, {})
            self.assertEqual(len(transmitted), 3)

    def test_uncertain_provider_failure_keeps_reserve_and_refuses_retry(self):
        with TemporaryDirectory() as temporary:
            budget = Holdout10Budget(Path(temporary) / 'results', REVISION)

            def transport(session, method, url, **kwargs):
                if url.endswith('/input_tokens'):
                    return response({'input_tokens': 1500})
                raise requests.Timeout

            with self.assertRaisesRegex(StopRun, 'TRANSPORT_UNCERTAIN'):
                send(budget, 'H10-01', 1, transport)
            ledger = json.loads(budget.path.read_bytes())
            self.assertEqual(Decimal(ledger['unsettled_reserve_usd']), Decimal('0.01150'))
            self.assertEqual(ledger['metered_usd'], '0')
            with self.assertRaisesRegex(StopRun, 'REQUEST_ALREADY_BOUND_OR_RUN_CLOSED'):
                budget.bind('H10-01', payload(1))

    def test_h10_blind_photo_reaches_hold_with_read_only_taxonomy(self):
        class OneLot(Holdout10Budget):
            cohort = {'H10-01': 1}

        seen = []
        kind = VISUAL['facts']['object_type']

        def transport(session, method, url, **kwargs):
            self.assertFalse(kwargs['allow_redirects'])
            if method.upper() == 'GET':
                self.assertTrue(url.startswith('https://api.ebay.com/commerce/taxonomy/v1/'))
                if url.endswith('/get_default_category_tree_id'):
                    return response({'categoryTreeId': '0', 'categoryTreeVersion': '134'})
                if url.endswith('/get_category_suggestions'):
                    return response({'categorySuggestions': [{'category': {'categoryId': '30097', 'categoryName': kind},
                                     'categoryTreeNodeAncestors': [{'categoryName': 'Collectibles',
                                                                  'categoryTreeNodeLevel': 1}],
                                     'categoryTreeNodeLevel': 2}]})
                self.assertTrue(url.endswith('/get_item_aspects_for_category'))
                return response({'aspects': [{'localizedAspectName': 'Type', 'aspectConstraint': {'aspectRequired': True}}]})
            if url == API + '/responses/input_tokens':
                return response({'input_tokens': 1500})
            self.assertEqual(url, API + '/responses')
            request = kwargs['json']
            searching = bool(request.get('tools'))
            self.assertEqual(request['max_output_tokens'], 5000 if searching else 2000)
            self.assertEqual(request.get('max_tool_calls', 0), 2 if searching else 0)
            seen.append(searching)
            return paid_reply(request, RESEARCH if searching else VISUAL, 1500, 200, int(searching))

        with (TemporaryDirectory() as temporary, patch.dict('sys.modules', {'app': m}),
              patch.object(m, 'OPENAI_API_KEY', 'fixture-only'), patch.object(m, 'OPENAI_CREDITS_EXHAUSTED', False),
              patch.object(requests.Session, 'request', autospec=True, side_effect=transport)):
            root = Path(temporary)
            frames = blind_inputs(ARCHIVE, sealed_plan(verify_runtime=False), root)
            self.assertEqual(sum(map(len, frames.values())), 12)
            output = root / 'results'
            budget = OneLot(output, REVISION, 'fixture-only')
            run_lots(budget, {'H10-01': frames['H10-01']}, output)
            self.assertEqual(seen, [False, True])
            card = json.loads((output / 'H10-01-card.json').read_bytes())
            draft = card['draft']
            self.assertTrue(card['review_card']['hold_reopened'])
            self.assertEqual(draft['category_review']['status'], 'TAXONOMY_CHECKED')
            self.assertIsNone(draft['market_valuation']['price'])
            self.assertEqual(draft['shipping_status'], 'NEEDS_VERIFIED_MEASUREMENTS')
            self.assertEqual(draft['compliance_review']['status'], 'REVIEW')
            self.assertFalse(card['admitted'])


if __name__ == '__main__':
    unittest.main()
