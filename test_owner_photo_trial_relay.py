from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import os
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
import requests

from owner_photo_trial_live import encrypt_evidence
from owner_photo_trial_relay import (call_relay, make_handler, receive_evidence, seal_archive, send_archive,
                                     signed_message, unseal_archive, verify_request)


class TrialRelayTests(unittest.TestCase):
    def setUp(self):
        self.recipient = X25519PrivateKey.generate()
        self.signer = Ed25519PrivateKey.generate()
        self.info = {'run_id': '17', 'revision': 'a' * 40, 'challenge': 'b' * 64,
                     'recipient': self.recipient.public_key().public_bytes_raw().hex()}
        self.archive = b'synthetic test archive'
        self.enterContext(patch('owner_photo_trial_live.ARCHIVE_BYTES', len(self.archive)))
        self.enterContext(patch('owner_photo_trial_live.ARCHIVE_SHA', sha256(self.archive).hexdigest()))
        self.enterContext(patch('owner_photo_trial_relay.SEALED_BYTES', len(self.archive) + 60))

    def test_signature_binds_method_path_run_and_body_and_payload_is_end_to_end_sealed(self):
        wire = seal_archive(self.archive, self.info)
        self.assertNotIn(self.archive, wire)
        self.assertEqual(unseal_archive(wire, self.recipient, self.info), self.archive)
        with self.assertRaises(InvalidTag):
            unseal_archive(wire, X25519PrivateKey.generate(), self.info)
        digest = sha256(wire).hexdigest()
        signature = self.signer.sign(signed_message(self.info, 'PUT', '/input', digest)).hex()
        public = self.signer.public_key()
        self.assertTrue(verify_request(public, self.info, 'PUT', '/input', digest, signature))
        self.assertFalse(verify_request(public, self.info | {'run_id': '18'}, 'PUT', '/input', digest, signature))
        self.assertFalse(verify_request(public, self.info, 'PUT', '/result', digest, signature))
        self.assertFalse(verify_request(public, self.info, 'GET', '/input', digest, signature))
        self.assertFalse(verify_request(public, self.info, 'PUT', '/input', '1' * 64, signature))

    @unittest.skipUnless(os.environ.get('VINTAGE_RUN_PREVIEW_HTTP_TESTS') == '1', 'Needs loopback HTTP permissions')
    def test_private_round_trip_preserves_exact_input_and_encrypts_and_acknowledges_result(self):
        with TemporaryDirectory() as workspace:
            root = Path(workspace)
            runner = root / 'runner'
            runner.mkdir()
            source = root / 'source.zip'
            source.write_bytes(self.archive)
            handler = make_handler(runner, self.info, self.recipient, self.signer.public_key())
            with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    info = self.info | {'url': f'http://127.0.0.1:{server.server_port}'}
                    wire = seal_archive(self.archive, info)
                    with call_relay(info, self.signer, 'PUT', '/input', wire) as gated:
                        self.assertEqual(gated.status_code, 412)
                    send_archive(info, self.signer, source)
                    self.assertEqual((runner / 'blind.zip').read_bytes(), self.archive)
                    self.assertTrue((runner / 'input.ready').exists())
                    with call_relay(info, self.signer, 'PUT', '/input', wire) as duplicate:
                        self.assertEqual(duplicate.status_code, 409)
                    (runner / 'preflight.json').write_text('{"synthetic":true}')
                    evidence_key = X25519PrivateKey.generate()
                    keyfile = root / 'evidence.key'
                    keyfile.write_bytes(evidence_key.private_bytes_raw())
                    encrypt_evidence(runner, runner / 'evidence.enc', evidence_key.public_key().public_bytes_raw().hex())
                    (runner / 'evidence.ready').touch()
                    self.assertEqual(requests.get(info['url'] + '/result', timeout=2).status_code, 401)
                    receive_evidence(info, self.signer, keyfile, root / 'received', seconds=0)
                    with ZipFile(root / 'received' / 'evidence.zip') as bundle:
                        self.assertEqual(bundle.namelist(), ['preflight.json'])
                    self.assertTrue((runner / 'evidence.received').exists())
                finally:
                    server.shutdown()
                    worker.join(3)
