from base64 import urlsafe_b64encode
import json
import time
from unittest import TestCase, mock

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from p115_github_bridge import AUDIENCE, ENVIRONMENT, ISSUER, REF, REPO, SUBJECT, WORKFLOW, github_identity


def b64(raw):
    return urlsafe_b64encode(raw).decode().rstrip('=')


class GithubCountIdentityTests(TestCase):
    def test_verified_claims_bind_the_exact_runner_and_revision(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pub = private.public_key().public_numbers()
        expected_sha = 'a' * 40
        now = int(time.time())
        claims = {'iss': ISSUER, 'aud': AUDIENCE, 'sub': SUBJECT, 'repository': REPO,
                  'repository_id': '1360288723', 'repository_owner_id': '326086844',
                  'environment': ENVIRONMENT, 'ref': REF, 'runner_environment': 'github-hosted',
                  'event_name': 'workflow_dispatch', 'run_attempt': '1', 'run_id': '123',
                  'sha': expected_sha, 'workflow_sha': expected_sha,
                  'workflow_ref': f'{REPO}/.github/workflows/{WORKFLOW}@{REF}',
                  'nbf': now - 1, 'iat': now - 1, 'exp': now + 120}

        def sign(payload):
            message = '.'.join(b64(json.dumps(obj).encode())
                               for obj in ({'alg': 'RS256', 'kid': 'test'}, payload))
            signature = private.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
            return message + '.' + b64(signature)

        with mock.patch('p115_github_bridge.requests.get') as get:
            reply = get.return_value.__enter__.return_value
            reply.status_code = 200
            reply.json.return_value = {'keys': [{'kid': 'test', 'kty': 'RSA',
                                                'n': b64(pub.n.to_bytes(256, 'big')),
                                                'e': b64(pub.e.to_bytes(3, 'big'))}]}
            self.assertEqual(github_identity(sign(claims), expected_sha), '123')
            get.assert_called_with(ISSUER + '/.well-known/jwks', timeout=(4, 8), allow_redirects=False)
            for tampered in ({'ref': 'refs/heads/main'}, {'sha': 'b' * 40},
                             {'run_attempt': '2'}, {'aud': 'different'}, {'exp': now - 1}):
                with self.subTest(tampered=tampered), self.assertRaises(ValueError):
                    github_identity(sign(claims | tampered), expected_sha)

    def test_dispatch_transmits_only_job_id_and_deduplicates_request(self):
        from p115_github_bridge import Bridge
        from p115_hybrid import Prepared

        revision = 'a' * 40
        job = 'b' * 32
        store = mock.Mock()
        store.command.side_effect = [{'id': job, 'new': True}, None, None, {'id': job, 'new': False}]
        bridge = Bridge(store, 'existing-dispatch-binding', revision)
        prepared = Prepared({'private': 'private-photo'}, {}, {'payload_sha256': 'c' * 64})
        with mock.patch('p115_github_bridge.requests.get') as get, mock.patch(
                'p115_github_bridge.requests.post') as post:
            head = get.return_value.__enter__.return_value
            head.status_code = 200
            head.json.return_value = {'object': {'sha': revision}}
            post.return_value.__enter__.return_value.status_code = 204
            self.assertEqual(bridge.stage('d' * 32, prepared), job)
            self.assertEqual(bridge.stage('d' * 32, prepared), job)
            post.assert_called_once()
            self.assertEqual(post.call_args.kwargs['json'],
                             {'ref': 'p115-permanent-automation', 'inputs': {'job': job}})
            self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_dispatch_records_rejection_and_keeps_unknown_delivery_unretriable(self):
        import requests
        from p115_github_bridge import Bridge

        store = mock.Mock()
        revision, job = 'a' * 40, 'b' * 32
        bridge = Bridge(store, 'existing-binding', revision)
        with mock.patch('p115_github_bridge.requests.get') as get, mock.patch(
                'p115_github_bridge.requests.post') as post:
            head = get.return_value.__enter__.return_value
            head.status_code = 200
            head.json.return_value = {'object': {'sha': revision}}
            post.return_value.__enter__.return_value.status_code = 403
            bridge.dispatch(job)
            self.assertEqual(get.call_args.kwargs['headers'], post.call_args.kwargs['headers'])
            self.assertTrue(post.call_args.args[0].endswith('/441387055/dispatches'))
            store.command.assert_any_call('diagnostic', id=job, phase='DISPATCH', http=403)
            store.command.assert_any_call('retryable', id=job)
            store.command.reset_mock()
            post.side_effect = requests.ReadTimeout()
            bridge.dispatch(job)
            store.command.assert_any_call('diagnostic', id=job, phase='DISPATCH_UNCONFIRMED', http=None)
            self.assertFalse(any(call.args[0] == 'retryable' for call in store.command.call_args_list))

    def test_claim_serves_verified_snapshot_without_rebuilding_and_rejects_corruption(self):
        from gzip import decompress
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from p115_github_bridge import Bridge
        from p115_hybrid import Prepared, payload_digest

        store = mock.Mock()
        payload = {'input': [], 'model': 'gpt-6.1-terra'}
        receipt = {'payload_sha256': payload_digest(payload)}
        job = 'b' * 32
        store.command.return_value = {'receipt': receipt}
        with TemporaryDirectory() as work:
            bridge = Bridge(store, 'fixture', 'a' * 40, spool=Path(work) / 'spool')
            bridge.stage_payload(job, Prepared(payload, {}, receipt))
            data, digest = bridge.claim(job, '123')
            self.assertEqual(digest, receipt['payload_sha256'])
            self.assertEqual(json.loads(decompress(data)), payload)
            (bridge.spool / job).write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'unavailable or damaged'):
                bridge.claim(job, '123')
            store.command.assert_any_call('reject', id=job, run='123', revision='a' * 40)
            self.assertFalse((bridge.spool / job).exists())

    def test_free_claim_with_paid_recovery_and_legacy_null_row(self):
        from gzip import decompress
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from p115_github_bridge import Bridge
        from p115_github_paid import Paid
        from p115_hybrid import Prepared, payload_digest

        job, run = 'b' * 32, '123'
        payload = {'input': [], 'model': 'gpt-6.1-terra'}
        receipt = {'payload_sha256': payload_digest(payload)}
        with TemporaryDirectory() as work:
            count_store, paid_store = mock.Mock(), mock.Mock()
            count_store.command.return_value = {'receipt': receipt}
            bridge = Bridge(count_store, 'fixture', 'a' * 40, spool=Path(work))
            bridge.paid = Paid(bridge, paid_store, None)
            bridge.stage_payload(job, Prepared(payload, {}, receipt), record=False)
            for missing in (None, {'id': None, 'state': None, 'digest': None}):
                paid_store.reset_mock()
                paid_store.command.return_value = missing
                data, digest, mode = bridge.claim_transfer(job, run)
                self.assertEqual((json.loads(decompress(data)), digest, mode),
                                 (payload, receipt['payload_sha256'], 'count'))
                paid_store.command.assert_called_once_with('read', id=job)
            count_store.reset_mock()
            paid_store.command.return_value = {'id': job, 'state': 'IN_FLIGHT'}
            with self.assertRaisesRegex(ValueError, 'admission disabled'):
                bridge.claim_transfer(job, run)
            count_store.command.assert_not_called()
