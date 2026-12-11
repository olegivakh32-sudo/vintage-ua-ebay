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
