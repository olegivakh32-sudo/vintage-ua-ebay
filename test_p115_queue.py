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
