from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from p115_research import apply_research, research
from p115_worker import RECOGNITION_REVISION, process


class P115ResearchTests(TestCase):
    def test_documented_markings_enrich_card_with_reviewable_estimates(self):
        hashes = ['a' * 64, 'b' * 64]
        album = {'seal': {'photo_sha256': hashes}, 'ocr_available': True, 'ocr_attempts': 2,
                 'frames': [{'photo': n, 'ocr_candidates': ['Raspberry', 'Pi', 'Zero', '2', 'W', 'SERIAL-SECRET']}
                            for n in (1, 2)]}
        card = {'status': 'REVIEW', 'fields': {},
                'research': {'verified_analogues': {'measurements': {'width_cm': {'low': '3', 'high': '3.1'}}}},
                'estimates': {'length_cm': {'value': '6', 'status': 'PHOTO_ESTIMATE'}}}
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'LOTNEXO_FREE_RESEARCH': '0'}):
            result = research(Path(tmp), {'lot': 'LOT-901', 'photo_sha256': hashes}, album, card)
        self.assertEqual(result['research']['archive_search']['status'], 'DISABLED_BY_CONFIGURATION')
        apply_research(card, result)
        self.assertTrue(card['research']['photo_audit']['ocr_available'])
        self.assertNotIn('SERIAL-SECRET', str(card['research']['source_plan']))
        self.assertEqual(card['estimates']['type']['value'], 'single-board computer')
        self.assertEqual(card['estimates']['model']['status'], 'CATALOGUE_ESTIMATE')
        self.assertEqual(card['estimates']['length_cm']['value'], '6.5')
        self.assertEqual(card['estimates']['width_cm']['status'], 'ANALOGUE_ESTIMATE')
        self.assertEqual(card['estimates']['width_cm']['value'], '3–3.1')
        self.assertNotIn('type', card['fields'])
        self.assertEqual(card['commercial']['compliance']['status'], 'REVIEW')
        self.assertEqual(card['commercial']['shipping']['packed_weight_basis'], 'ASSUMED_500_G')
        self.assertIsNone(card['commercial']['valuation']['price'])

    def test_absent_markings_do_not_become_fields_money_or_outbound_queries(self):
        hashes = ['a' * 64]
        album = {'seal': {'photo_sha256': hashes}, 'frames': [{'photo': 1, 'ocr_candidates': ['PRIVATE-SERIAL']}]}
        card = {'fields': {'material': 'wood'}, 'owner_fields': {'type': 'Storage box'}}
        with TemporaryDirectory() as tmp, patch('p115_research.taxonomy') as request, \
                patch.dict('os.environ', {'LOTNEXO_FREE_RESEARCH': '1'}):
            result = research(Path(tmp), {'lot': 'LOT-902', 'photo_sha256': hashes}, album, card)
            request.assert_not_called()
        self.assertEqual(result['research']['archive_search']['status'], 'NO_VERIFIED_QUERY')
        apply_research(card, result)
        self.assertEqual(card['fields'], {'material': 'wood'})
        self.assertEqual(card['seo']['title'], 'Storage box')
        self.assertEqual(card['research']['regional_queries'], [])
        self.assertEqual(card['commercial']['customs']['status'], 'UNVERIFIED')

    def test_refresh_can_never_enter_paid_preparation(self):
        from unittest.mock import Mock

        queue, adapter = Mock(), Mock()
        job = {'owner': 'owner', 'result': '{}'}
        queue.claim.return_value = job
        output = {'recognition_revision': RECOGNITION_REVISION}
        with patch('p115_worker.free_result', return_value=output):
            self.assertTrue(process(queue, None, adapter))
        queue.enabled.assert_not_called()
        adapter.prepare.assert_not_called()
        queue.finish.assert_called_once_with(job, output)

    def test_restart_recovers_failed_card_save_without_provider_or_hold_change(self):
        from hashlib import sha256
        from io import BytesIO
        from lotnexo_p105 import load, save_case
        from p115_queue import AnalysisQueue
        from p115_worker import import_results
        from s1_acceptance import durable_report
        from test_p107_upload import P107UploadTests

        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'LOTNEXO_FREE_RESEARCH': '0'}):
            root = Path(tmp)
            case_id = save_case(root, 'LOT-903', list(map(BytesIO, P107UploadTests.pictures(2))), 2, preserve_order=True)
            directory = root / case_id
            hold = directory / 'originals.zip'
            original_hash = sha256(hold.read_bytes()).hexdigest()
            queue_path = root / 'jobs.sqlite'
            queue = AnalysisQueue(queue_path)
            queue.enqueue('owner', case_id, original_hash)

            def failed_save(*_args):
                raise OSError('write interrupted')

            with self.assertRaises(OSError):
                process(queue, root, save=failed_save)
            self.assertEqual(queue.lookup('owner', case_id, original_hash)['status'], 'RESULT_READY')

            def save(path, member, content):
                durable_report(path / member, content)

            restarted = AnalysisQueue(queue_path)
            import_results(restarted, root, save, 'owner', case_id)
            self.assertEqual(restarted.lookup('owner', case_id, original_hash)['status'], 'IMPORTED')
            self.assertEqual(sha256(hold.read_bytes()).hexdigest(), original_hash)
            self.assertEqual(load(directory / 'case.json')['main_photo'], 2)
            self.assertEqual(load(directory / 'commercial.json')['p115_analysis']['status'], 'FREE_COMPLETE')

    def test_verified_identity_is_searchable_and_previous_market_evidence_survives(self):
        hashes = ['a' * 64]
        album = {'seal': {'photo_sha256': hashes}, 'frames': [{'photo': 1}]}
        card = {'fields': {'type': 'Film camera', 'brand': 'Canon', 'model': 'AE-1'},
                'owner_fields': {'type': 'PRIVATE PERSONAL TEXT'},
                'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'}, 'brand': {'status': 'DIRECT_EVIDENCE'},
                                     'model': {'status': 'DOCUMENTED_REFERENCE'}},
                'commercial': {'valuation': {'price': '40', 'status': 'MEDIAN_COMPLETED_SALES'}}}
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'LOTNEXO_FREE_RESEARCH': '0'}):
            result = research(Path(tmp), {'lot': 'LOT-904', 'photo_sha256': hashes}, album, card)
        self.assertIn('Canon+AE-1+Film+camera', str(result['research']['source_plan']))
        self.assertNotIn('PRIVATE', str(result['research']['source_plan']))
        apply_research(card, result)
        self.assertEqual(card['commercial']['valuation']['price'], '40')

    def test_seo_uses_checked_fields_and_owner_overrides(self):
        discovery = {'research': {}, 'candidate': {}, 'reference': {}}
        card = {
            'fields': {'type': 'Film camera', 'brand': 'Canon', 'model': 'AE-1', 'material': 'Silver',
                       'length_cm': 11.2, 'weight_kg': 0.5},
            'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'},
                                 'brand': {'status': 'DIRECT_EVIDENCE'},
                                 'model': {'status': 'DOCUMENTED_REFERENCE'},
                                 'length_cm': {'status': 'DIRECT_EVIDENCE'}},
            'owner_fields': {'model': 'AE-1 Program'},
        }
        apply_research(card, discovery)
        self.assertIn('Canon', card['seo']['title'])
        self.assertIn('AE-1 Program', card['seo']['title'])
        self.assertNotIn('Silver', str(card['seo']))
        self.assertEqual(card['seo']['item_specifics']['Item Length'], '11.2 cm')
        self.assertNotIn('Item Weight', card['seo']['item_specifics'])
        unverified = {'fields': {'type': 'Film camera'}}
        apply_research(unverified, discovery)
        self.assertFalse(unverified['seo'].get('title'))

    def test_saved_visual_symbols_generate_leads_only_for_bound_hold(self):
        hashes = ['a' * 64]
        album = {'seal': {'photo_sha256': hashes}, 'frames': [{'photo': 1}]}
        case = {'lot': 'LOT-905', 'archive_sha256': 'hold', 'photo_sha256': hashes}
        card = {'hold_archive_sha256': 'hold', 'recognition_evidence': {
            'symbol': [{'value': 'Crowned eagle emblem', 'status': 'PHOTO_OBSERVATION', 'photos': [1]},
                       {'value': 'Guessed crest', 'status': 'HYPOTHESIS', 'photos': [1]},
                       {'value': 'Wrong frame', 'status': 'PHOTO_OBSERVATION', 'photos': [2]}],
            'marking': [{'value': 'PRIVATE-SERIAL', 'status': 'PHOTO_OBSERVATION', 'photos': [1],
                         'marking_kind': 'SERIAL_NUMBER'}],
        }}
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'LOTNEXO_FREE_RESEARCH': '0'}):
            discovery = research(Path(tmp), case, album, card)
            wrong = research(Path(tmp), case, album, card | {'hold_archive_sha256': 'other'})
        self.assertIn('Crowned+eagle+emblem', str(discovery['research']['source_plan']))
        for excluded in ('Guessed', 'PRIVATE', 'Wrong'):
            self.assertNotIn(excluded, str(discovery['research']['source_plan']))
        self.assertEqual(wrong['research']['source_plan'], [])
        self.assertFalse(discovery['candidate'])
        self.assertIsNone(discovery['category'])

    def test_free_enrichment_preserves_imported_paid_job_and_updates_evidence(self):
        from hashlib import sha256
        from io import BytesIO
        from unittest.mock import Mock
        from lotnexo_p105 import load, save_case
        from p115_queue import AnalysisQueue
        from s1_acceptance import durable_report
        from test_p107_upload import P107UploadTests

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            case_id = save_case(root, 'LOT-906', list(map(BytesIO, P107UploadTests.pictures(2))), 2)
            directory = root / case_id
            hold = (directory / 'originals.zip').read_bytes()
            seal = sha256(hold).hexdigest()
            paid = {'job': 'paid-original', 'status': 'PAID_COMPLETE', 'spent_usd_micros': 18783}
            evidence = {'material': [{'value': 'wood', 'photos': [1], 'status': 'PHOTO_OBSERVATION'}]}
            existing_us = {'status': 'MEDIAN_COMPLETED_SALES', 'price': '35', 'sales': [{'url': 'https://www.ebay.com/itm/123'}]}
            durable_report(directory / 'commercial.json', {
                'p115_analysis': paid, 'cost_usd': '0.018783', 'hold_archive_sha256': seal,
                'analysis_archive_sha256': 'a' * 64, 'recognition_evidence': evidence,
                'fields': {'material': 'wood'}, 'owner_fields': {'type': 'Box'},
                'commercial': {'valuation': {'price': None}, 'market_comparison': {'US': existing_us},
                               'customs': {'status': 'UNVERIFIED'}},
            })
            incoming_us = existing_us | {'price': '40'}
            incoming_ua = existing_us | {'price': '1200', 'currency': 'UAH'}
            customs = {'status': 'SOURCE_REVIEW', 'candidates': [{'code': '4420909900'}]}
            discovery = {'research': {}, 'candidate': {}, 'reference': {}, 'commercial': {
                'valuation': incoming_us, 'market_comparison': {'US': incoming_us, 'UA': incoming_ua},
                'customs': customs,
            }}
            queue = AnalysisQueue(root / 'queue.db')
            queue.authorize('owner', lot=30000, day=60000, month=60000)
            job = queue.enqueue('owner', case_id, seal)
            adapter = Mock()
            with patch('p115_worker.research', return_value=discovery), patch('p115_worker.scan', return_value={}):
                process(queue, root, adapter, save=lambda path, name, data: durable_report(path / name, data))
            loaded = load(directory / 'commercial.json')
            self.assertEqual(queue.lookup('owner', case_id, seal)['status'], 'IMPORTED')
            self.assertEqual(loaded['p115_analysis'], paid)
            self.assertEqual(loaded['p115_enrichment']['job'], job['id'])
            self.assertEqual(loaded['cost_usd'], '0.018783')
            self.assertEqual(loaded['recognition_evidence'], evidence)
            self.assertEqual(loaded['fields']['material'], 'wood')
            self.assertEqual(loaded['owner_fields']['type'], 'Box')
            self.assertEqual((directory / 'originals.zip').read_bytes(), hold)
            self.assertEqual(loaded['commercial']['valuation'], incoming_us)
            self.assertEqual(loaded['commercial']['market_comparison']['US'], existing_us)
            self.assertEqual(loaded['commercial']['market_comparison']['UA'], incoming_ua)
            self.assertEqual(loaded['commercial']['customs'], customs)
            self.assertFalse(adapter.mock_calls)

    def test_observed_features_refine_search_without_changing_verified_identity(self):
        from p115_research import verified_search_phrase
        card = {'fields': {'type': 'Pair of shoulder boards'},
                'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'}},
                'recognition_evidence': {'feature': [
                    {'value': 'Anchor-design round buttons', 'photos': [3], 'status': 'PHOTO_OBSERVATION'},
                    {'value': 'Gold-tone textile', 'photos': [4], 'status': 'PHOTO_OBSERVATION'},
                    {'value': 'Solid gold', 'photos': [4], 'status': 'HYPOTHESIS'},
                ]}}
        self.assertEqual(verified_search_phrase(card, include_visual=False), 'shoulder boards')
        self.assertEqual(verified_search_phrase(card), 'shoulder boards Anchor-design round buttons Gold-tone textile')
