from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from p115_queue import AnalysisQueue, QueueBlocked


class PermanentQueueTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / 'queue.db'
        self.queue = AnalysisQueue(self.path)

    def add(self, number):
        return self.queue.enqueue('owner', f'{number:032x}', 'a' * 64)

    def test_restart_and_duplicate_button_preserve_one_job(self):
        first = self.add(1)
        reopened = AnalysisQueue(self.path)
        self.assertEqual(reopened.enqueue('owner', '0'*31+'1', 'a'*64)['id'], first['id'])
        claimed = reopened.claim()
        reopened.finish(claimed, {'ok': True})
        result = self.queue.results('owner', first['case_id'])[0]
        self.assertEqual(result['id'], first['id'])
        self.queue.imported(result)
        self.assertIsNone(reopened.claim())

    def test_free_upgrade_reuses_hold_and_job_and_cannot_bill(self):
        earlier = self.add(1)
        self.queue.finish(self.queue.claim(), {'free_analysis': {}})
        self.assertEqual(self.queue.ready_cases('owner'), [earlier['case_id']])
        self.queue.imported(earlier)
        self.assertEqual(self.queue.ready_cases('owner'), [])
        self.queue.authorize('owner', lot=30000, day=50000, month=90000)
        args = ('owner', earlier['case_id'], earlier['seal'])
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=2)['id'], earlier['id'])
        refreshed = self.queue.claim()
        self.assertEqual(refreshed['id'], earlier['id'])
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=2)['status'], 'PREPARING')
        with self.assertRaisesRegex(QueueBlocked, 'NOT_AUTHORIZED'):
            self.queue.begin_paid(refreshed, 30000)
        self.queue.finish(refreshed, {'recognition_revision': 2})
        self.queue.imported(refreshed)
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=2)['status'], 'IMPORTED')
        self.assertIsNone(self.queue.claim())
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=3)['status'], 'QUEUED')
        upgraded = self.queue.claim()
        with self.assertRaisesRegex(QueueBlocked, 'NOT_AUTHORIZED'):
            self.queue.begin_paid(upgraded, 30000)
        self.queue.finish(upgraded, {'recognition_revision': 3})
        self.queue.imported(upgraded)
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=3)['status'], 'IMPORTED')
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=4)['status'], 'QUEUED')
        recovered = self.queue.claim()
        self.assertEqual(recovered['id'], earlier['id'])
        with self.assertRaisesRegex(QueueBlocked, 'NOT_AUTHORIZED'):
            self.queue.begin_paid(recovered, 30000)
        self.queue.finish(recovered, {'recognition_revision': 4})
        self.queue.imported(recovered)
        self.assertEqual(self.queue.enqueue(*args, refresh_revision=4)['status'], 'IMPORTED')


    def test_revoke_and_uncertain_paid_attempt_cannot_be_retried(self):
        self.queue.authorize('owner', lot=30000, day=50000, month=90000)
        self.add(1)
        claim = self.queue.claim()
        self.queue.begin_paid(claim, 28000)
        with patch('p115_queue.time', return_value=10**10):
            self.assertIsNone(self.queue.claim())
        self.assertEqual(self.add(1)['status'], 'RECONCILE')
        self.add(2)
        second = self.queue.claim()
        with self.assertRaisesRegex(QueueBlocked, 'BUDGET_LIMIT'):
            self.queue.begin_paid(second, 28000)
        self.queue.revoke('owner')
        with self.assertRaisesRegex(QueueBlocked, 'NOT_AUTHORIZED'):
            self.queue.begin_paid(second, 10000)

    def test_expired_preparing_lease_requeues_without_duplicating_paid_attempts(self):
        self.add(1)
        with patch('p115_queue.time', return_value=100):
            first = self.queue.claim()
        with patch('p115_queue.time', return_value=701):
            second = self.queue.claim()
            self.assertEqual(first['id'], second['id'])
            self.assertNotEqual(first['lease'], second['lease'])
            with self.assertRaisesRegex(QueueBlocked, 'LEASE_LOST'):
                self.queue.finish(first, {})


class CloudReservationTests(TestCase):
    def test_cloud_worker_requires_matching_reservation_acknowledgement(self):
        from p115_cloud_queue import CloudQueue

        queue = CloudQueue('a'*20, 'test-binding')
        job = {'id': 'job-id', 'lease': 'lease-id', 'owner': 'owner'}
        with patch.object(queue, 'command', return_value=None):
            with self.assertRaisesRegex(QueueBlocked, 'RESERVATION_UNVERIFIED'):
                queue.begin_paid(job, 28000)
        with patch.object(queue, 'command', return_value={'reservation':'job-id','ceiling':28000}) as call:
            queue.begin_paid(job, 28000)
            call.assert_called_once_with('begin_paid', id='job-id', lease='lease-id', ceiling=28000)

    def test_paid_adapter_rejects_wrong_or_previously_processed_hold_before_preflight(self):
        from p115_economy import Economy

        case_id, seal = 'a' * 32, 'b' * 64
        with patch('p115_economy.provider'):
            adapter = Economy('test-binding', '/unused', '{"' + case_id + '":"' + seal + '"}')
        with patch.object(adapter, 'check_rates', side_effect=AssertionError('No preflight outside approved HOLD')):
            self.assertIsNone(adapter.prepare({'case_id': case_id, 'seal': 'c' * 64}, None, None, {}))
            self.assertIsNone(adapter.prepare({'case_id': 'd' * 32, 'seal': seal}, None, None, {}))
            self.assertIsNone(adapter.prepare({'case_id': case_id, 'seal': seal, 'result': '{}'}, None, None, {}))
