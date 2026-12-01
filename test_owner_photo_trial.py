from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from PIL import Image, ImageDraw
import requests

from customs_evidence import tariff_candidates
from owner_photo_trial import CAP, OwnerPhotoBudget, quote, verified_inputs
from owner_photo_trial_live import (APPROVAL, APPROVED_USD, TAG, TRANSFER_SECRET, decrypt_evidence, encrypt_evidence,
                                    fetch_private_archive, preflight, protected_revision, reserve, seal_lot,
                                    send_private_evidence, transfer_urls)
from s1_acceptance import StopRun, run_lots
from terra_live_plan import API, REPOSITORY, TERRA, billable_input
from test_blind_live_pilot import response
from test_holdout10_acceptance import paid_reply
from test_mobile import m
from test_s1_acceptance import RESEARCH, VISUAL
from visual_protocol import VISUAL_TEXT


class OwnerPhotoTrialTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.photo_names = [f'photos/{slot:02}.jpg' for slot in range(1, 7)]
        self.originals = []
        for i in range(6):
            image = Image.new('RGB', (240, 180), '#e5d2b9')
            draw = ImageDraw.Draw(image)
            draw.rectangle((40 + i, 36, 196, 130 + i), fill='#503418')
            buf = BytesIO()
            image.save(buf, 'JPEG', quality=92)
            self.originals.append(buf.getvalue())

    def archive(self, name='phone', *, extra=False, corrupt=False):
        path = self.root / f'{name}.zip'
        manifest = {'lot': 'LOT 004', 'photos': self.photo_names, 'originals': [
            {'photo': i, 'sha256': sha256(raw).hexdigest()} for i, raw in enumerate(self.originals, 1)]}
        with ZipFile(path, 'w') as package:
            package.writestr('lot.json', json.dumps(manifest))
            for slot, (name, raw) in enumerate(zip(self.photo_names, self.originals), 1):
                package.writestr(name, raw + b'change' if corrupt and slot == 1 else raw)
            if extra:
                package.writestr('reference.json', '{}')
        return path

    def test_phone_intake_keeps_order_and_rejects_tampered_or_labelled_input(self):
        archive = self.archive()
        destination = self.root / 'photos'
        destination.mkdir()
        expected_sha = sha256(archive.read_bytes()).hexdigest()
        seal, images = seal_lot(archive, expected_sha, destination)
        self.assertEqual(seal['lot'], 'LOT-004')
        self.assertEqual([image.read_bytes() for image in images], self.originals)
        self.assertEqual(seal['archive_sha256'], sha256(archive.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, 'Контрольна сума'):
            verified_inputs(self.archive('tampered', corrupt=True))
        with self.assertRaisesRegex(ValueError, 'порядок'):
            verified_inputs(self.archive('labelled', extra=True))
        self.assertEqual(quote()['paid_requests'], 0)
        self.assertEqual(CAP, Decimal('0.9235'))
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaisesRegex(StopRun, 'ORIGINALS_DO_NOT_MATCH'):
            seal_lot(archive, '0' * 64, other)

    def test_approval_is_consumed_before_generation_and_remains_closed(self):
        seal = {'lot': 'LOT-004', 'archive_sha256': 'a' * 64, 'photo_sha256': ['b' * 64] * 6}
        path = self.root / 'private'
        reserved = reserve(path, seal, 'c' * 40)
        self.assertEqual((reserved.stat().st_mode & 0o777), 0o700)
        self.assertEqual(json.loads((reserved / 'reservation.json').read_bytes())['approved_usd'], '0.93')
        with self.assertRaisesRegex(StopRun, 'ALREADY_RESERVED'):
            reserve(path, seal | {'archive_sha256': 'd' * 64}, 'e' * 40)

    def test_simultaneous_workers_can_reserve_the_same_approval_only_once(self):
        seal, _ = verified_inputs(self.archive())
        directory = self.root / 'private'
        barrier = Barrier(2, timeout=5)

        def compete(revision):
            barrier.wait()
            try:
                reserve(directory, seal, revision)
            except StopRun as error:
                self.assertEqual(str(error), 'LOT_004_APPROVAL_ALREADY_RESERVED')
                return None
            return revision

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = [winner for winner in pool.map(compete, ('a' * 40, 'b' * 40)) if winner]

        self.assertEqual(len(winners), 1)
        receipt = json.loads((directory / APPROVAL / 'reservation.json').read_bytes())
        self.assertEqual(receipt['revision'], winners[0])
        self.assertEqual(Decimal(receipt['maximum_reserve_usd']), Decimal('0.92350'))

    def test_owner_budget_blocks_excess_before_generation_and_does_not_retry_timeouts(self):
        seal, _ = verified_inputs(self.archive())
        lot = seal['lot']
        original = {'model': TERRA, 'reasoning': {'effort': 'low'}, 'max_output_tokens': 2000,
                    'text': VISUAL_TEXT, 'input': [{'role': 'user', 'content': [
                        {'type': 'input_image', 'image_url': 'fixture'} for _ in self.originals]}]}

        over_cap = OwnerPhotoBudget(self.root / 'over-cap', 'a' * 40, seal)
        over_cap.cap = Decimal('0.01799')
        count_only = Mock(return_value=response({'input_tokens': 8000}))
        with self.assertRaisesRegex(StopRun, 'APPROVED_BUDGET_EXCEEDED'):
            over_cap.send(count_only, None, {'headers': {}, 'json': over_cap.bind(lot, original)})
        self.assertEqual([call.args[2] for call in count_only.call_args_list], [API + '/responses/input_tokens'])

        uncertain = OwnerPhotoBudget(self.root / 'uncertain', 'a' * 40, seal)
        transport = Mock(side_effect=[response({'input_tokens': 8000}), requests.Timeout('fixture timeout')])
        wire = uncertain.bind(lot, original)
        with self.assertRaisesRegex(StopRun, 'TRANSPORT_UNCERTAIN'):
            uncertain.send(transport, None, {'headers': {}, 'json': wire})
        with self.assertRaises(StopRun):
            uncertain.bind(lot, original)
        with self.assertRaises(StopRun):
            uncertain.send(transport, None, {'headers': {}, 'json': wire})
        self.assertEqual([call.args[2] for call in transport.call_args_list],
                         [API + '/responses/input_tokens', API + '/responses'])
        ledger = json.loads(uncertain.path.read_bytes())
        self.assertEqual(ledger['status'], 'STOPPED')
        self.assertEqual(Decimal(ledger['unsettled_reserve_usd']), Decimal('0.01800'))

    def test_preflight_requires_local_publish_disabled_and_current_taxonomy(self):
        config = {'ALLOW_PAID_AI': '0', 'ENABLE_LIVE_PUBLISH': '0',
                  'P094_PILOT_OPENAI_API_KEY': 'test-key'}
        today = date(2026, 12, 1)
        with patch('owner_photo_trial_live.free_preflight', return_value=({}, True)) as model:
            with self.assertRaisesRegex(StopRun, 'WORKSPACE_OR_BUDGET_GATE'):
                preflight(config | {'ENABLE_LIVE_PUBLISH': '1'}, today)
            model.assert_not_called()
            with patch('owner_photo_trial_live.production_taxonomy_token', return_value=None):
                with self.assertRaisesRegex(StopRun, 'TAXONOMY_ACCESS_UNAVAILABLE'):
                    preflight(config, today)

    def test_actions_requires_exact_tag_first_attempt_and_durable_reservation(self):
        revision = 'a' * 40
        legacy_tag = 'refs/tags/p094-lotnexo-lot004-093'
        config = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'push', 'GITHUB_REPOSITORY': REPOSITORY,
                  'GITHUB_REF': TAG, 'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_SHA': revision}
        self.assertEqual(protected_revision(config), revision)
        for invalid in ({'GITHUB_REF': legacy_tag}, {'GITHUB_REF': f'{legacy_tag}-reserved'},
                        {'GITHUB_REF': 'refs/heads/p094-quality-validation'}, {'GITHUB_RUN_ATTEMPT': '2'},
                        {'GITHUB_ACTIONS': ''}):
            with self.subTest(invalid=invalid), self.assertRaises(StopRun):
                protected_revision(config | invalid)
        with self.assertRaises(StopRun):
            protected_revision(config, execute=True)
        self.assertEqual(protected_revision(config | {'LOTNEXO_LOT004_RESERVED': revision}, execute=True), revision)

    def test_private_download_matches_approved_bytes_and_refuses_http(self):
        data = self.archive().read_bytes()
        url = 'https://files.example.test/lot.zip?signed=fixture'
        out = self.root / 'downloaded.zip'
        wire = requests.Response()
        wire.status_code = 200
        wire._content = data
        wire._content_consumed = True
        with (patch('owner_photo_trial_live.ARCHIVE_BYTES', len(data)),
              patch('owner_photo_trial_live.ARCHIVE_SHA', sha256(data).hexdigest()),
              patch('owner_photo_trial_live.requests.get', return_value=wire) as get):
            with self.assertRaisesRegex(StopRun, 'SIGNED_HTTPS_URL_INVALID'):
                fetch_private_archive(url.replace('https://', 'http://'), out)
            get.assert_not_called()
            fetch_private_archive(url, out)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertEqual(out.read_bytes(), data)
            with patch('owner_photo_trial_live.ARCHIVE_SHA', '0' * 64):
                with self.assertRaisesRegex(StopRun, 'CHECKSUM_MISMATCH'):
                    fetch_private_archive(url, self.root / 'no-output.zip')
            self.assertFalse((self.root / 'no-output.zip').exists())

    def test_encrypted_evidence_preserves_hold_and_excludes_input_zip(self):
        key = X25519PrivateKey.generate()
        key_file = self.root / 'operator.key'
        key_file.write_bytes(key.private_bytes_raw())
        hold = self.root / APPROVAL / 'hold'
        hold.mkdir(parents=True)
        (hold / 'fixture').write_bytes(b'private lot evidence')
        (self.root / 'blind.zip').write_bytes(b'input must stay out of artifacts')
        encrypted = self.root / 'evidence.enc'
        encrypt_evidence(self.root, encrypted, key.public_key().public_bytes_raw().hex())
        self.assertNotIn(b'private lot evidence', encrypted.read_bytes())
        recovered = self.root / 'recovered.zip'
        decrypt_evidence(encrypted, key_file, recovered)
        with ZipFile(recovered) as evidence:
            self.assertEqual(evidence.namelist(), [f'{APPROVAL}/hold/fixture'])
            self.assertEqual(evidence.read(evidence.namelist()[0]), b'private lot evidence')
        wire = bytearray(encrypted.read_bytes())
        wire[-1] ^= 1
        encrypted.write_bytes(wire)
        with self.assertRaises(InvalidTag):
            decrypt_evidence(encrypted, key_file, self.root / 'invalid.zip')

    def test_private_results_cannot_overwrite_input_or_follow_redirects(self):
        source = self.root / 'result.enc'
        source.write_bytes(b'fixture ciphertext')
        urls = {'read_url': 'https://files.example.test/input.zip?get=fixture',
                'write_url': 'https://files.example.test/result.enc?put=fixture'}
        self.assertEqual(transfer_urls({TRANSFER_SECRET: json.dumps(urls)}), urls)
        with self.assertRaisesRegex(StopRun, 'INPUT_AND_OUTPUT_MUST_DIFFER'):
            transfer_urls({TRANSFER_SECRET: json.dumps(urls | {
                'write_url': 'https://files.example.test/%69nput.zip?put=fixture'})})
        redirected = response({}, 302)
        redirected._content_consumed = True
        with patch('owner_photo_trial_live.requests.put', return_value=redirected) as put:
            with self.assertRaisesRegex(StopRun, 'PRIVATE_EVIDENCE_UPLOAD_FAILED'):
                send_private_evidence(urls['write_url'], source)
            self.assertFalse(put.call_args.kwargs['allow_redirects'])

    def test_tariff_leads_require_official_citations_and_never_clear_compliance(self):
        us = 'https://hts.usitc.gov/?query=3926.90.99.50'
        ua = 'https://cabinet.customs.gov.ua/textdoc/12345'
        mirror = 'https://hts.usitc.gov.example.invalid/?query=3926.90.99.50'
        documented = {'system': 'US_HTS', 'code': '3926.90.99.50', 'url': us, 'basis': 'The listed material and use match.'}
        proposed = {'candidates': [documented, documented | {'system': 'UKTZED'},
                      documented | {'url': mirror}, documented | {'system': 'UKTZED', 'url': ua}]}
        review = tariff_candidates(proposed, {us, mirror})
        self.assertEqual([(x['system'], x['code']) for x in review['candidates']], [('US_HTS', '3926909950')])
        compliance = m._p083_compliance({'title': 'Draft item', 'hold_preview': True, 'customs_review': review})
        self.assertEqual((compliance['status'], compliance['customs_code_status']), ('REVIEW', 'SOURCE_REVIEW'))
        conflict = tariff_candidates({'candidates': [documented, documented | {'code': '3926 90 99 60'}]}, {us})
        self.assertEqual(conflict['candidates'], [])
        self.assertEqual(conflict['conflicts'], ['US_HTS'])

    def test_six_frames_to_hold_with_reserved_requests_and_partial_measurements(self):
        out = self.root / 'results'
        destination = self.root / 'photos'
        destination.mkdir()
        seal, photos = verified_inputs(self.archive(), destination)
        lot = seal['lot']
        budget = OwnerPhotoBudget(out, 'a' * 40, seal, taxonomy_token='read-only-fixture')
        budget.hold_directory = out / 'hold'
        budget.hold_directory.mkdir(mode=0o700)
        kind = VISUAL['facts']['object_type']
        scenes = ('REAR_PRODUCT', 'SCALE', 'RULER', 'FRONT_PRODUCT', 'DETAIL', 'MARKINGS')
        roles = ('EBAY_PRODUCT', 'EBAY_PRODUCT', 'EBAY_PRODUCT', 'EBAY_PRODUCT', 'EBAY_EVIDENCE', 'EBAY_EVIDENCE')
        replies = VISUAL | {
            'photos': [dict(photo=i, role=role, scene=scene, confidence=98)
                       for i, (role, scene) in enumerate(zip(roles, scenes), 1)],
            'scope': VISUAL['scope'] | {'components': [
                {'role': 'PRODUCT', 'label': kind, 'photos': [1, 4, 5, 6], 'quantity': 1}]},
            'physical': {
                'scale': dict(source_photo=2, raw_digits='126', unit='g', visible=True, confidence=98),
                'dimension_readings': [dict(source_photo=3, axis='length', start_cm=1.2, end_cm=9.2,
                                            confidence=97, edges_visible=True, scale_marks_visible=True)],
            },
        }
        sends, reads = [], []

        def transport(_session, method, url, **kwargs):
            self.assertFalse(kwargs['allow_redirects'])
            if method == 'GET':
                self.assertTrue(url.startswith('https://api.ebay.com/commerce/taxonomy/v1/'))
                self.assertEqual(kwargs['headers']['Authorization'], 'Bearer read-only-fixture')
                reads.append(url.rsplit('/', 1)[-1])
                if url.endswith('/get_default_category_tree_id'):
                    return response({'categoryTreeId': '0', 'categoryTreeVersion': '134'})
                if url.endswith('/get_category_suggestions'):
                    return response({'categorySuggestions': [{'category': {'categoryId': '30097', 'categoryName': kind},
                        'categoryTreeNodeLevel': 2, 'categoryTreeNodeAncestors': [
                            {'categoryName': 'Collectibles', 'categoryTreeNodeLevel': 1}]}]})
                self.assertTrue(url.endswith('/get_item_aspects_for_category'))
                return response({'aspects': [{'localizedAspectName': 'Type', 'aspectConstraint': {'aspectRequired': True}}]})
            self.assertEqual(method, 'POST')
            request = kwargs['json']
            step = 'research' if request.get('tools') else 'photos'
            _, _, max_base, max_output, max_searches = budget.steps[step]
            if url == API + '/responses/input_tokens':
                return response({'input_tokens': max_base})
            self.assertEqual(url, API + '/responses')
            ledger = json.loads(budget.path.read_bytes())
            self.assertGreater(Decimal(ledger['unsettled_reserve_usd']), 0)
            self.assertLessEqual(Decimal(ledger['metered_usd']) + Decimal(ledger['unsettled_reserve_usd']), CAP)
            sends.append(step)
            content = RESEARCH if step == 'research' else replies
            return paid_reply(request, content, billable_input(max_base, max_output, max_searches),
                              max_output, max_searches)

        with (patch.dict('sys.modules', {'app': m}), patch.object(m, 'OPENAI_API_KEY', 'offline-only'),
              patch.object(m, 'OPENAI_CREDITS_EXHAUSTED', False),
              patch.object(requests.Session, 'request', autospec=True, side_effect=transport)):
            run_lots(budget, {lot: photos}, out)
        card = json.loads((out / f'{lot}-card.json').read_bytes())
        self.assertEqual(sends, ['photos', 'research'])
        ledger = json.loads(budget.path.read_bytes())
        self.assertEqual([Decimal(row['metered_usd']) for row in ledger['attempts']],
                         [Decimal('0.01800'), Decimal('0.90550')])
        self.assertEqual(Decimal(ledger['metered_usd']), Decimal('0.92350'))
        self.assertLessEqual(Decimal(ledger['metered_usd']), APPROVED_USD)
        self.assertEqual(Decimal(ledger['unsettled_reserve_usd']), 0)
        self.assertIn('get_item_aspects_for_category', reads)
        self.assertEqual(card['stage_http'], {'visual': 200, 'research': 200, 'draft': 200})
        self.assertEqual(card['main_photo'], 4)
        self.assertEqual(card['ebay_photo_order'], [4, 1, 5, 6])
        self.assertEqual(card['review_card']['original_photos_restored'], 6)
        with sqlite3.connect(budget.hold_directory / 'hold_queue.sqlite3') as restored:
            self.assertEqual(restored.execute('SELECT sku FROM hold_lots WHERE status="active"').fetchone(), (lot,))
        self.assertFalse(card['admitted'])
        draft = card['draft']
        self.assertEqual(draft['item_specifics']['Item Weight'], '0.126 kg')
        self.assertEqual(draft['item_specifics']['Item Length'], '8 cm')
        self.assertNotIn('Item Width', draft['item_specifics'])
        self.assertEqual(draft['category_review']['status'], 'TAXONOMY_CHECKED')
        self.assertIsNone(draft['market_valuation']['price'])
        self.assertEqual(draft['shipping_status'], 'NEEDS_VERIFIED_MEASUREMENTS')
        self.assertEqual(draft['compliance_review']['status'], 'REVIEW')
        self.assertEqual(draft['compliance_review']['customs_code_status'], 'UNVERIFIED')
