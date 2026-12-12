from unittest import TestCase, mock

from p109_economy import TERRA
from p115_github_paid import Paid


class PaidRecoveryTests(TestCase):
    def test_response_is_persisted_before_processing_even_without_local_spool(self):
        bridge, store = mock.Mock(), mock.Mock()
        bridge.revision = 'r' * 40
        store.command.return_value = True
        paid = Paid(bridge, store, None)
        reply = {'id': 'resp_fixture'}
        paid.receive('job', 'run', reply)
        store.command.assert_called_once_with('receive', id='job', run='run', revision=bridge.revision, response=reply)
        bridge.discard.assert_called_once_with('job')
        with self.assertRaisesRegex(ValueError, 'admission disabled'):
            paid.approval()

    def test_billed_incomplete_response_settles_only_verified_usage(self):
        bridge, store = mock.Mock(), mock.Mock()
        paid = Paid(bridge, store, None)
        row = {'provider_response': {'model': TERRA, 'service_tier': 'default', 'status': 'incomplete',
                                     'usage': {'input_tokens': 15485, 'output_tokens': 1700}},
               'tokens': 15485, 'ceiling': 27485, 'count_id': 'quote', 'digest': 'digest',
               'lineage': {'candidate': {'archive_sha256': 'candidate'}}}
        paid.prepare_result('job', row)
        store.command.assert_any_call('settle_unusable', id='job', spent=23985)
        store.command.reset_mock()
        row['provider_response']['usage'] = {}
        with self.assertRaisesRegex(ValueError, 'needs reconciliation'):
            paid.prepare_result('job', row)
        store.command.assert_not_called()

    def test_imported_card_recovers_evidence_without_mutating_ledger_or_fields(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        bridge, store = mock.Mock(), mock.Mock()
        evidence = {'material': [{'value': 'wood', 'photos': [7], 'status': 'HYPOTHESIS'}]}
        current = {'hold_archive_sha256': 'hold', 'analysis_archive_sha256': 'candidate',
                   'p115_analysis': {'job': 'job'}, 'owner_fields': {'type': 'Box'}}
        store.command.return_value = {
            'state': 'IMPORTED', 'case_id': 'case', 'hold_sha': 'hold',
            'lineage': {'candidate': {'archive_sha256': 'candidate'}},
            'result': {'ledger': {}, 'review': {}, 'card': {}},
        }

        def ingest(work, bundle, **kwargs):
            (work / 'commercial.json').write_text(json.dumps({'recognition_evidence': evidence}))

        with TemporaryDirectory() as tmp, mock.patch('lotnexo_p105.ingest', side_effect=ingest):
            directory = Path(tmp)
            (directory / 'case.json').write_text(json.dumps({'archive_sha256': 'hold', 'lot': 'LOT-002'}))
            (directory / 'commercial.json').write_text(json.dumps(current))
            save = mock.Mock()
            Paid(bridge, store, None).import_ready('job', lambda _: directory, save)
        save.assert_called_once_with(directory, 'commercial.json', current | {'recognition_evidence': evidence})
        self.assertTrue(all(call == mock.call('read', id='job') for call in store.command.call_args_list))
        bridge.assert_not_called()

    def test_saved_provider_scope_replays_through_real_importer_and_context(self):
        import json
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from lotnexo_p105 import load, save_case
        from p109_economy import product_card
        from p115_ebay_metadata import analogue_context, category_facts
        from s1_acceptance import durable_report
        from test_p107_upload import P107UploadTests

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            case_id = save_case(root, 'LOT-906', list(map(BytesIO, P107UploadTests.pictures(2))), 1)
            directory = root / case_id
            case = load(directory / 'case.json')
            original = (directory / 'originals.zip').read_bytes()
            seal = {key: case[key] for key in ('lot', 'archive_sha256', 'photo_sha256')}
            lineage = {'source': seal, 'candidate': seal, 'frames': [
                {'source_index': i, 'analysis_index': i, 'original_sha256': digest, 'analysis_sha256': digest}
                for i, digest in enumerate(seal['photo_sha256'], 1)
            ]}
            def observed(field, value, **extra):
                return {'field': field, 'value': value, 'photos': [1, 2], 'confidence': 96,
                        'basis': 'Visible in both frames', **extra}
            response = {'output_text': json.dumps({
                'photos': [{'photo': i, 'role': 'FRONT', 'scene': 'product', 'confidence': 96} for i in (1, 2)],
                'observations': [observed('type', 'Dinner plates'), observed('material', 'Ceramic'),
                                 observed('feature', 'Blue floral border', name='Pattern')],
                'scope': {'scope': 'MULTIPLE_PHYSICAL_ITEMS', 'physical_item_count': 2, 'confidence': 96,
                          'components': [{'role': 'PRODUCT', 'label': 'Dinner plates', 'photos': [1, 2], 'quantity': 2}]},
            })}
            ledger = {'profile': 'P109_ECONOMY', 'blind_sha256': seal['archive_sha256'],
                      'attempts': [{'metered_usd': '0.018783'}], 'metered_usd': '0.018783'}
            raw, review = product_card(response, seal, ledger)
            self.assertEqual(raw.pop('sellable_scope')['physical_item_count'], 2)
            payment = {'job': 'job', 'status': 'PAID_COMPLETE', 'spent_usd_micros': 18783}
            destination = directory / 'commercial.json'
            durable_report(destination, {
                'hold_archive_sha256': seal['archive_sha256'], 'analysis_archive_sha256': seal['archive_sha256'],
                'p115_analysis': payment, 'cost_usd': '0.018783', 'recognition_evidence': raw['review_card']['evidence'],
                'fields': {'material': 'Ceramic'}, 'field_assessment': {'material': {'status': 'DIRECT_EVIDENCE'}},
            })
            store, bridge = mock.Mock(), mock.Mock()
            store.command.return_value = {
                'state': 'IMPORTED', 'case_id': case_id, 'hold_sha': seal['archive_sha256'],
                'lineage': lineage, 'provider_response': response,
                'result': {'ledger': ledger, 'review': review, 'card': raw},
            }
            paid = Paid(bridge, store, None)
            save = mock.Mock(side_effect=lambda path, name, data: durable_report(path / name, data))
            for _ in range(2):
                paid.import_ready('job', lambda _: directory, save)
            updated = load(destination)
            self.assertEqual(updated['fields']['inventory'][0]['photos'], [1, 2])
            self.assertEqual(analogue_context(updated)['quantity'], 2)
            self.assertEqual(updated['fields']['type'], 'Dinner plates')
            self.assertEqual(updated['field_assessment']['type']['photos'], [1, 2])
            self.assertEqual(analogue_context(updated)['aspects']['material'], 'Ceramic')
            self.assertIn('Blue floral border', category_facts(updated))
            self.assertEqual(updated['p115_analysis'], payment)
            self.assertEqual(updated['cost_usd'], '0.018783')
            self.assertEqual((directory / 'originals.zip').read_bytes(), original)
            save.assert_called_once()
            self.assertTrue(all(call == mock.call('read', id='job') for call in store.command.call_args_list))
            bridge.assert_not_called()
