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
