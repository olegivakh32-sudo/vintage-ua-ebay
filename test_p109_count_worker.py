from unittest import TestCase
from unittest.mock import MagicMock, Mock

from p109_count_worker import COUNT_URL, count_receipt
from p109_economy import TERRA
from s1_acceptance import StopRun


class CountOnlyTests(TestCase):
    def fake(self, count=1000, status=200):
        response = MagicMock()
        response.status_code = status
        response.json.return_value = {'input_tokens': count}
        context = MagicMock()
        context.__enter__.return_value = response
        return Mock(return_value=context)

    def test_reports_count_and_bound_using_only_the_free_endpoint(self):
        send = self.fake()
        report = count_receipt({'model': TERRA, 'input': [], 'max_output_tokens': 2400}, 'fixture', send=send)
        send.assert_called_once_with(COUNT_URL, headers={'Authorization': 'Bearer fixture'},
                                     json={'model': TERRA, 'input': []}, timeout=(5, 60), allow_redirects=False)
        self.assertEqual(report['input_tokens'], 1000)
        self.assertEqual(report['max_quote_usd'], '0.013')
        self.assertEqual(report['paid_requests'], 0)
        self.assertIs(report['budget_reserved'], False)

    def test_over_limit_is_reported_as_unfit_without_any_second_call(self):
        send = self.fake(12001)
        report = count_receipt({'model': TERRA, 'input': []}, 'fixture', send=send)
        self.assertEqual(report['input_tokens'], 12001)
        self.assertFalse(report['fits'])
        self.assertIsNone(report['max_quote_usd'])
        self.assertEqual(send.call_count, 1)

    def test_invalid_credential_tools_and_provider_failure_stop(self):
        send = self.fake(status=403)
        for data, key in (({'model': TERRA}, ''), ({'model': TERRA, 'tools': []}, 'fixture')):
            with self.assertRaises(StopRun):
                count_receipt(data, key, send=send)
        send.assert_not_called()
        with self.assertRaisesRegex(StopRun, 'P109_COUNT_HTTP_403'):
            count_receipt({'model': TERRA}, 'fixture', send=send)
        self.assertEqual(send.call_count, 1)
