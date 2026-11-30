"""Offline regression for the three-object diagnostic plan and bounded optional pass."""
from base64 import b64encode
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from diagnostic_three import CAP, LOTS, DiagnosticBudget, escalation_needed, run_diagnostic, verified_inputs
from diagnostic_three_live import (CAP as LIVE_CAP, D3_SECRET_GROUPS, ProtectedD3Budget,
                                   assemble_archive, fetch_archive)
from identity_evidence import ALTERNATE_RESEARCH_PREFIX
from s1_acceptance import StopRun
from recognition_research import DETAILS_RESEARCH_PREFIX
from terra_live_plan import API, LUNA
from test_blind_live_pilot import response
from test_holdout10_acceptance import paid_reply, payload, send
from test_mobile import m
from test_s1_acceptance import RESEARCH, VISUAL


MANIFEST = Path(__file__).parent / 'test_artifacts' / 'recognition' / 'lotnexo-d3-plan.json'


class DiagnosticThreeTests(unittest.TestCase):
    def test_private_secret_parts_reassemble_only_the_exact_sealed_archive(self):
        parts = (b'test photo/', b'sealed original', b'13')
        original = b''.join(parts)
        manifest = {'blind': {'sha256': sha256(original).hexdigest()}}
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            for name, part in zip(D3_SECRET_GROUPS, parts):
                (directory / name).write_bytes(b64encode(part))
            output = directory / 'blind.zip'
            assemble_archive(manifest, directory, output)
            self.assertEqual(output.read_bytes(), original)
            (directory / D3_SECRET_GROUPS[0]).write_bytes(b64encode(b'wrong'))
            rejected = directory / 'reject.zip'
            with self.assertRaisesRegex(StopRun, 'D3_PRIVATE_PACKAGE_CHECKSUM_MISMATCH'):
                assemble_archive(manifest, directory, rejected)
            self.assertFalse(rejected.exists())
            (directory / D3_SECRET_GROUPS[0]).write_bytes(b'')
            with self.assertRaisesRegex(StopRun, 'D3_PRIVATE_PACKAGE_SECRET_GROUP_MISSING_OR_OVERSIZE'):
                assemble_archive(manifest, directory, rejected)

    def test_private_input_download_requires_the_sealed_bytes_and_disables_redirects(self):
        archive = b'photo-only package'
        manifest = {'blind': {'sha256': sha256(archive).hexdigest()}}
        url = 'https://objects.example.test/blind.zip?signature=fixture'
        reply = MagicMock(status_code=200)
        reply.__enter__.return_value = reply
        with TemporaryDirectory() as temp, patch('diagnostic_three_live.requests.get', return_value=reply) as get:
            path = Path(temp) / 'blind.zip'
            reply.iter_content.return_value = [b'different data']
            with self.assertRaisesRegex(StopRun, 'D3_PRIVATE_PACKAGE_CHECKSUM_MISMATCH'):
                fetch_archive(manifest, url, path)
            self.assertFalse(path.exists())
            reply.iter_content.return_value = [archive]
            fetch_archive(manifest, url, path)
            self.assertEqual(path.read_bytes(), archive)
            get.assert_called_with(url, timeout=(5, 15), allow_redirects=False, stream=True)

    def test_protected_d3_retains_evidence_and_blocks_unaffordable_request(self):
        manifest = json.loads(MANIFEST.read_bytes())
        with TemporaryDirectory() as temp:
            output = Path(temp) / 'results'
            budget = ProtectedD3Budget(output, 'a' * 40, manifest)
            generated = []

            def transport(session, method, url, **kwargs):
                request = kwargs['json']
                research = bool(request.get('tools'))
                if url == API + '/responses/input_tokens':
                    return response({'input_tokens': 10000 if research else 8000})
                self.assertEqual(url, API + '/responses')
                ledger = json.loads(budget.path.read_bytes())
                self.assertLessEqual(Decimal(ledger['metered_usd']) + Decimal(ledger['unsettled_reserve_usd']),
                                     LIVE_CAP)
                generated.append(ledger['attempts'][-1]['step'])
                return (paid_reply(request, RESEARCH, 424000, 5000, 2) if research
                        else paid_reply(request, VISUAL, 8000, 2000, 0))

            send(budget, LOTS[0], 1, transport)
            send(budget, LOTS[0], 1, transport, search=True)
            budget.finish_lot(LOTS[0])
            send(budget, LOTS[1], 1, transport)
            with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
                send(budget, LOTS[1], 1, transport, search=True)
            ledger = json.loads(budget.path.read_bytes())
            self.assertEqual(generated, ['photos', 'research', 'photos'])
            self.assertEqual(ledger['approved_usd'], '1.60')
            self.assertEqual(ledger['metered_usd'], '0.9415')
            self.assertEqual(ledger['denied_reservation'], {'lot': LOTS[1], 'step': 'research',
                             'reserve_usd': '0.9055', 'remaining_usd': '0.6585'})
            self.assertEqual(len(list(output.glob('*-response.json'))), 3)

    def test_gate_reports_real_uncertainty_and_caps_the_escalation(self):
        self.assertTrue(escalation_needed({'identity_status': 'PROBABLE', 'confidence': 100}, {}))
        self.assertTrue(escalation_needed({'identity_status': 'IDENTIFIED'}, {'type': [{'status': 'CONTESTED'}]}))
        self.assertFalse(escalation_needed({'identity_status': 'IDENTIFIED'}, {}))
        self.assertEqual(CAP, Decimal('3.17349'))
        manifest = json.loads(MANIFEST.read_bytes())
        with TemporaryDirectory() as temp:
            budget = DiagnosticBudget(Path(temp) / 'results', 'a' * 40, manifest)
            transport = lambda session, method, url, **kw: (
                response({'input_tokens': 1000}) if url.endswith('/input_tokens') else
                paid_reply(kw['json'], RESEARCH if kw['json'].get('tools') else VISUAL,
                           1000, 200, int(bool(kw['json'].get('tools')))))
            send(budget, LOTS[0], 1, transport)
            send(budget, LOTS[0], 1, transport, search=True)
            unapproved = payload(1, search=True)
            unapproved['input'][0]['content'][0]['text'] = ALTERNATE_RESEARCH_PREFIX
            with self.assertRaisesRegex(StopRun, 'UNAPPROVED_REQUEST_SHAPE'):
                budget.bind(LOTS[0], unapproved)

            details = DiagnosticBudget(Path(temp) / 'details-results', 'a' * 40, manifest)
            send(details, LOTS[0], 1, transport)
            send(details, LOTS[0], 1, transport, search=True)
            request = payload(1, search=True)
            request.update(model=LUNA, reasoning={'effort': 'medium'}, max_output_tokens=2600)
            request['input'][0]['content'][0]['text'] = DETAILS_RESEARCH_PREFIX
            wire = details.bind(LOTS[0], request)
            wire['include'] = ['web_search_call.action.sources']

            def documents(session, method, url, **kwargs):
                if url.endswith('/input_tokens'):
                    return response({'input_tokens': 1000})
                raw = paid_reply(kwargs['json'], 'IDENTITY_CLAIMS_JSON {"claims":[]}', 1000, 200, 1).json()
                return response(raw | {'model': LUNA})

            details.send(documents, None, {'json': wire, 'headers': {}})
            self.assertEqual(details.optional_used('details'), 1)
            self.assertEqual(details.attempts[-2]['status'], 'SKIPPED')
            with self.assertRaisesRegex(StopRun, 'D3_ONE_OPTIONAL_PASS_PER_LOT'):
                details.bind(LOTS[0], unapproved)

    def test_diagnostic_opens_each_sqlite_hold_without_external_transport(self):
        manifest = json.loads(MANIFEST.read_bytes())
        calls = []
        kind = VISUAL['facts']['object_type']

        def transport(session, method, url, **kwargs):
            self.assertFalse(kwargs['allow_redirects'])
            if method.upper() == 'GET':
                self.assertTrue(url.startswith('https://api.ebay.com/commerce/taxonomy/v1/'))
                if url.endswith('/get_default_category_tree_id'):
                    return response({'categoryTreeId': '0', 'categoryTreeVersion': '134'})
                if url.endswith('/get_category_suggestions'):
                    return response({'categorySuggestions': [{'category': {'categoryId': '30097',
                                      'categoryName': kind}, 'categoryTreeNodeLevel': 2,
                                      'categoryTreeNodeAncestors': [{'categoryName': 'Collectibles',
                                                                    'categoryTreeNodeLevel': 1}]}]})
                self.assertTrue(url.endswith('/get_item_aspects_for_category'))
                return response({'aspects': [{'localizedAspectName': 'Type', 'aspectConstraint': {'aspectRequired': True}}]})
            if url == API + '/responses/input_tokens':
                return response({'input_tokens': 1500})
            self.assertEqual(url, API + '/responses')
            request = kwargs['json']
            parts = request['input'][0]['content']
            count = sum(part['type'] == 'input_image' for part in parts)
            instruction = parts[0]['text']
            self.assertNotRegex(instruction, r'D3-0[123]|sealed-evaluator')
            if instruction.startswith(ALTERNATE_RESEARCH_PREFIX):
                self.assertEqual(request['reasoning'], {'effort': 'medium'})
                self.assertEqual(request['max_tool_calls'], 1)
                calls.append('alternate')
                body = ('IDENTITY_JSON {"type":null,"exact_model_confirmed":false}\n'
                        'IDENTITY_CLAIMS_JSON {"claims":[]}')
                return paid_reply(request, body, 1500, 200, 1)
            if request.get('tools'):
                status = 'UNKNOWN' if 'research' not in calls else 'IDENTIFIED'
                calls.append('research')
                if status == 'UNKNOWN':
                    text = RESEARCH.replace(json.dumps(kind), '"UNKNOWN"', 1)
                else:
                    text = RESEARCH
                text = text.replace('{"type":', '{"identity_status":"' + status + '","type":', 1)
                return paid_reply(request, text, 1500, 200, 1)
            calls.append('photos')
            slots = list(range(1, count + 1))
            visual = VISUAL | {'photos': [VISUAL['photos'][0] | {'photo': slot} for slot in slots],
                              'scope': VISUAL['scope'] | {'components': [
                                  {'role': 'PRODUCT', 'label': kind, 'photos': slots, 'quantity': 1}]}}
            return paid_reply(request, visual, 1500, 200, 0)

        with (TemporaryDirectory() as temp, patch.dict('sys.modules', {'app': m}),
              patch.object(m, 'OPENAI_API_KEY', 'local-fixture'), patch.object(m, 'OPENAI_CREDITS_EXHAUSTED', False)):
            root = Path(temp)
            if source := os.environ.get('LOTNEXO_D3_OFFLINE_BLIND_PACKAGE'):
                lots = verified_inputs(Path(source), manifest, root)
            else:
                lots = {}
                for lot, count in manifest['blind']['photo_counts'].items():
                    photos = []
                    for slot in range(1, count + 1):
                        image = Image.new('RGB', (256, 256), '#ebdbc5')
                        ImageDraw.Draw(image).ellipse((25, 30, 180, 195 + slot), fill='#604228')
                        frame = root / f'{lot}-{slot}.jpg'
                        image.save(frame)
                        photos.append(frame)
                    lots[lot] = photos
            out = root / 'results'
            budget = ProtectedD3Budget(out, 'a' * 40, manifest, 'taxonomy-fixture')
            run_diagnostic(budget, lots, out, m, offline_transport=transport)
            self.assertEqual(calls, ['photos', 'research', 'alternate', 'photos', 'research', 'photos', 'research'])
            self.assertEqual(budget.status, 'AWAIT_INDEPENDENT_REVIEW')
            self.assertEqual(sum(row['step'] == 'alternate' and row['status'] == 'COMPLETE' for row in budget.attempts), 1)
            for lot in lots:
                card = json.loads((out / f'{lot}-card.json').read_bytes())
                self.assertEqual(card['stage_http'], {'visual': 200, 'research': 200, 'draft': 200})
                self.assertTrue(card['review_card']['hold_reopened'])
                self.assertEqual(card['review_card']['original_photos_restored'], len(lots[lot]))
                self.assertFalse(card['admitted'])
                self.assertLessEqual(len(card['draft']['title']), 80)
                self.assertEqual(card['draft']['category_review']['status'], 'TAXONOMY_CHECKED')
                self.assertIsNone(card['draft']['market_valuation']['price'])
                self.assertEqual(card['draft']['shipping_status'], 'NEEDS_VERIFIED_MEASUREMENTS')
                self.assertEqual(card['draft']['compliance_review']['status'], 'REVIEW')
