"""R10 isolation, hard cap and the review gate use the prepared cohort."""
from decimal import Decimal
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import requests

import repair10_acceptance as r10
from repair10_review import review, sealed_references
from s1_acceptance import StopRun, run_lots
from terra_live_plan import API
from test_blind_live_pilot import response
from test_holdout10_acceptance import paid_reply, send
from test_mobile import m
from test_s1_acceptance import RESEARCH, VISUAL


REVISION = 'a' * 40


class Repair10AcceptanceTests(unittest.TestCase):
    def test_frozen_photos_task_and_reference_do_not_share_runtime(self):
        plan = r10.read_frozen_plan()
        self.assertEqual(len(sealed_references(plan)), 10)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in (plan['algorithm_files'] | plan['control_files']):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(r10.ROOT / name, target)
            mapped = {}
            for source in r10.BLIND_FILES:
                target = root / source.relative_to(r10.ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                copyfile(source, target)
                mapped[source] = target
            with patch.multiple(r10, ROOT=root, PLAN=mapped[r10.PLAN], ARCHIVE=mapped[r10.ARCHIVE],
                                DOCUMENTS=mapped[r10.DOCUMENTS], BLIND_FILES=set(mapped.values())):
                r10.verify_runtime_isolation(plan)
                leaked = r10.PLAN.with_name('lotnexo-repair10-reference.json')
                leaked.write_text('{}')
                with self.assertRaisesRegex(StopRun, 'R10_BLIND_ISOLATION_FAILED'):
                    r10.verify_runtime_isolation(plan)

    def test_cap_stops_before_generation_and_keeps_completed_responses(self):
        with TemporaryDirectory() as temporary:
            out = Path(temporary) / 'results'
            budget = r10.Repair10Budget(out, REVISION)
            transmitted = []

            def transport(session, method, url, **kwargs):
                searching = bool(kwargs['json'].get('tools'))
                if url.endswith('/input_tokens'):
                    return response({'input_tokens': 10000 if searching else 8000})
                self.assertEqual(url, API + '/responses')
                ledger = json.loads(budget.path.read_bytes())
                self.assertLessEqual(Decimal(ledger['metered_usd']) + Decimal(ledger['unsettled_reserve_usd']), r10.CAP)
                transmitted.append(ledger['attempts'][-1]['step'])
                if searching:
                    return paid_reply(kwargs['json'], RESEARCH, 424000, 5000, 2)
                visual = VISUAL | {'photos': [VISUAL['photos'][0] | {'photo': slot} for slot in (1, 2)]}
                return paid_reply(kwargs['json'], visual, 8000, 2000, 0)

            send(budget, 'R10-01', 2, transport)
            send(budget, 'R10-01', 2, transport, search=True)
            budget.finish_lot('R10-01')
            send(budget, 'R10-02', 2, transport)
            with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
                send(budget, 'R10-02', 2, transport, search=True)
            with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
                budget.send(transport, None, {})
            self.assertEqual(transmitted, ['photos', 'research', 'photos'])
            self.assertEqual(len(list(out.glob('*-response.json'))), 3)
            self.assertEqual(Decimal(json.loads(budget.path.read_bytes())['metered_usd']), Decimal('0.94150'))

    def test_frozen_batch_reopens_all_drafts_with_simulated_providers(self):
        kind = VISUAL['facts']['object_type']
        photo_counts = []

        def transport(session, method, url, **kwargs):
            self.assertFalse(kwargs['allow_redirects'])
            if method.upper() == 'GET':
                self.assertTrue(url.startswith('https://api.ebay.com/commerce/taxonomy/v1/'))
                if url.endswith('/get_default_category_tree_id'):
                    return response({'categoryTreeId': '0', 'categoryTreeVersion': '134'})
                if url.endswith('/get_category_suggestions'):
                    return response({'categorySuggestions': [{
                        'category': {'categoryId': '30097', 'categoryName': kind},
                        'categoryTreeNodeAncestors': [{'categoryName': 'Collectibles', 'categoryTreeNodeLevel': 1}],
                        'categoryTreeNodeLevel': 2,
                    }]})
                self.assertTrue(url.endswith('/get_item_aspects_for_category'))
                return response({'aspects': [{'localizedAspectName': 'Type', 'aspectConstraint': {'aspectRequired': True}}]})
            if url == API + '/responses/input_tokens':
                return response({'input_tokens': 1500})
            self.assertEqual(url, API + '/responses')
            request = kwargs['json']
            searching = bool(request.get('tools'))
            parts = request['input'][0]['content']
            count = sum(part['type'] == 'input_image' for part in parts)
            instructions = '\n'.join(part['text'] for part in parts if part['type'] == 'input_text')
            self.assertNotRegex(instructions, r'R10-\d{2}|lotnexo-repair10|olegivakh32-sudo/vintage-ua-ebay')
            if not searching:
                photo_counts.append(count)
            visual = VISUAL | {'photos': [VISUAL['photos'][0] | {'photo': slot} for slot in (1, 2)],
                               'scope': VISUAL['scope'] | {'components': [
                                   {'role': 'PRODUCT', 'label': kind, 'photos': [1, 2], 'quantity': 1}]}}
            return paid_reply(request, RESEARCH if searching else visual, 1500, 200, int(searching))

        with (TemporaryDirectory() as temporary, patch.dict('sys.modules', {'app': m}),
              patch.object(m, 'OPENAI_API_KEY', 'fixture-only'), patch.object(m, 'OPENAI_CREDITS_EXHAUSTED', False),
              patch.object(requests.Session, 'request', autospec=True, side_effect=transport)):
            root = Path(temporary)
            lots = r10.blind_inputs(r10.ARCHIVE, r10.read_frozen_plan(), root)
            out = root / 'results'
            budget = r10.Repair10Budget(out, REVISION, 'fixture-only')
            budget.state['preflight'] = r10.binding(REVISION)
            budget.save()
            run_lots(budget, lots, out)
            result = review(out, REVISION, {})
            self.assertEqual(photo_counts, [2] * 10)
            self.assertEqual(result['sqlite_holds_reopened'], 10)
            self.assertFalse(result['r10_checkpoint_met'])
            self.assertFalse(result['admitted'])
            self.assertTrue(all(row['metered_responses'] == 2 for row in result['cost']['lots'].values()))
            for card in result['components'].values():
                self.assertTrue(card['title_in_ebay_limit'] and card['description'] and card['item_specifics'])
                self.assertEqual(card['category'], 'TAXONOMY_CHECKED')
                self.assertEqual(card['compliance']['status'], 'REVIEW')
                self.assertIsNone(card['quote'])
                self.assertIsNone(card['market']['price'])
