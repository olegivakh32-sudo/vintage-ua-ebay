from contextlib import contextmanager
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import os
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
import requests

from owner_photo_transfer import ArchiveSpec, CHUNK_BYTES, checksum
from owner_photo_trial_live import encrypt_evidence
from owner_photo_trial_relay import (PROBE, call_relay, make_handler, receive_evidence, seal_archive, send_archive,
                                     signed_message, unseal_archive, verify_request)
from s1_acceptance import StopRun


class TrialRelayTests(unittest.TestCase):
    def setUp(self):
        self.recipient = X25519PrivateKey.generate()
        self.signer = Ed25519PrivateKey.generate()
        self.info = {'run_id': '17', 'revision': 'a' * 40, 'challenge': 'b' * 64,
                     'recipient': self.recipient.public_key().public_bytes_raw().hex()}
        self.archive = b'synthetic test archive'
        self.enterContext(patch('owner_photo_trial_live.ARCHIVE_BYTES', len(self.archive)))
        self.enterContext(patch('owner_photo_trial_live.ARCHIVE_SHA', sha256(self.archive).hexdigest()))

    @contextmanager
    def relay(self, runner, spec):
        handler = make_handler(runner, self.info, self.recipient, self.signer.public_key(), spec=spec)
        with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield self.info | {'url': f'http://127.0.0.1:{server.server_port}'}
            finally:
                server.shutdown()
                worker.join(3)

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
            spec = ArchiveSpec(source.stat().st_size, checksum(source))
            with self.relay(runner, spec) as info:
                with call_relay(info, self.signer, 'PUT', '/input/manifest', b'a' * 64) as gated:
                    self.assertEqual(gated.status_code, 412)
                send_archive(info, self.signer, source, spec=spec)
                self.assertEqual((runner / 'blind.zip').read_bytes(), self.archive)
                ready = (runner / 'input.ready').stat().st_mtime_ns
                send_archive(info, self.signer, source, spec=spec)
                self.assertEqual((runner / 'input.ready').stat().st_mtime_ns, ready)
                with call_relay(info, self.signer, 'PUT', '/input/manifest', b'0' * 64) as conflicting:
                    self.assertEqual(conflicting.status_code, 409)
                (runner / 'preflight.json').write_text('{"synthetic":true}')
                evidence_key = X25519PrivateKey.generate()
                keyfile = root / 'evidence.key'
                keyfile.write_bytes(evidence_key.private_bytes_raw())
                encrypt_evidence(runner, runner / 'evidence.enc', evidence_key.public_key().public_bytes_raw().hex())
                (runner / 'evidence.ready').touch()
                with requests.get(info['url'] + '/result/state', timeout=2) as denied:
                    self.assertEqual(denied.status_code, 401)
                receive_evidence(info, self.signer, keyfile, root / 'received', seconds=0)
                with ZipFile(root / 'received' / 'evidence.zip') as bundle:
                    self.assertEqual(bundle.namelist(), ['preflight.json'])
                self.assertTrue((runner / 'evidence.received').exists())

    @unittest.skipUnless(os.environ.get('VINTAGE_RUN_PREVIEW_HTTP_TESTS') == '1', 'Needs loopback HTTP permissions')
    def test_upload_resumes_from_confirmed_block_after_lost_responses(self):
        with TemporaryDirectory() as workspace:
            root = Path(workspace)
            runner = root / 'runner'
            runner.mkdir()
            source = root / 'source.zip'
            with ZipFile(source, 'w') as archive:
                archive.writestr('synthetic.bin', os.urandom(CHUNK_BYTES * 3))
            spec = ArchiveSpec(source.stat().st_size, checksum(source))
            observed = []

            def lose_ack(info, signer, method, path, data=b''):
                response = call_relay(info, signer, method, path, data)
                if path == f'/input/{CHUNK_BYTES}':
                    with response:
                        self.assertEqual(response.status_code, 204)
                    raise requests.ReadTimeout('synthetic acknowledgment loss')
                return response

            with self.relay(runner, spec) as info:
                with (patch('owner_photo_trial_relay.call_relay', side_effect=lose_ack),
                      patch('owner_photo_trial_relay.sleep')):
                    with self.assertRaisesRegex(StopRun, f'PUT /input/{CHUNK_BYTES} ReadTimeout'):
                        send_archive(info, self.signer, source, spec=spec, progress=observed.append)
                self.assertEqual((runner / 'input.part').stat().st_size, CHUNK_BYTES * 2)
                self.assertFalse((runner / 'blind.zip').exists())
                self.assertFalse((runner / 'input.ready').exists())
                with (runner / 'input.part').open('ab') as partial:
                    partial.write(b'incomplete trailing write')
                observed.clear()
                send_archive(info, self.signer, source, spec=spec, progress=observed.append)
                self.assertIn(f'ZIP checkpoint offset {CHUNK_BYTES * 2}/{spec.sealed_size} bytes', observed)
                self.assertEqual(checksum(runner / 'blind.zip'), spec.sha256)

    @unittest.skipUnless(os.environ.get('VINTAGE_RUN_PREVIEW_HTTP_TESTS') == '1', 'Needs loopback HTTP permissions')
    def test_tampered_sealed_archive_never_marks_input_ready(self):
        with TemporaryDirectory() as workspace:
            runner = Path(workspace)
            spec = ArchiveSpec(len(self.archive), sha256(self.archive).hexdigest())
            wire = seal_archive(self.archive, self.info)
            changed = wire[:-1] + bytes([wire[-1] ^ 1])
            digest = sha256(changed).hexdigest().encode()
            with self.relay(runner, spec) as info:
                for method, path, body, status in [('POST', '/probe', PROBE, 200),
                                                   ('PUT', '/input/manifest', digest, 204),
                                                   ('POST', '/input/finish', digest, 409),
                                                   ('PUT', '/input/0', changed, 204),
                                                   ('POST', '/input/finish', digest, 400)]:
                    with call_relay(info, self.signer, method, path, body) as reply:
                        self.assertEqual(reply.status_code, status)
            self.assertFalse((runner / 'blind.zip').exists())
            self.assertFalse((runner / 'input.ready').exists())

    @unittest.skipUnless(os.environ.get('VINTAGE_RUN_PREVIEW_HTTP_TESTS') == '1', 'Needs loopback HTTP permissions')
    def test_result_download_resumes_and_only_acknowledges_verified_evidence(self):
        with TemporaryDirectory() as workspace:
            root = Path(workspace)
            runner = root / 'runner'
            runner.mkdir()
            payload = os.urandom(CHUNK_BYTES * 2)
            (runner / 'pilot.log').write_bytes(payload)
            key = X25519PrivateKey.generate()
            keyfile = root / 'evidence.key'
            keyfile.write_bytes(key.private_bytes_raw())
            encrypted = runner / 'evidence.enc'
            encrypt_evidence(runner, encrypted, key.public_key().public_bytes_raw().hex())
            (runner / 'evidence.ready').touch()
            output = root / 'received'
            spec = ArchiveSpec(len(self.archive), sha256(self.archive).hexdigest())

            def lose_block(info, signer, method, path, data=b''):
                if path == f'/result/{CHUNK_BYTES}':
                    raise requests.ReadTimeout('synthetic download interruption')
                return call_relay(info, signer, method, path, data)

            with self.relay(runner, spec) as info:
                with (patch('owner_photo_trial_relay.call_relay', side_effect=lose_block),
                      patch('owner_photo_trial_relay.sleep')):
                    with self.assertRaisesRegex(StopRun, f'GET /result/{CHUNK_BYTES} ReadTimeout'):
                        receive_evidence(info, self.signer, keyfile, output, seconds=0)
                self.assertEqual((output / 'evidence.part').stat().st_size, CHUNK_BYTES)
                self.assertFalse((runner / 'evidence.received').exists())
                with patch('owner_photo_trial_relay.call_relay', wraps=call_relay) as calls:
                    receive_evidence(info, self.signer, keyfile, output, seconds=0)
                    self.assertNotIn('/result/0', [call.args[3] for call in calls.call_args_list])
                self.assertTrue((runner / 'evidence.received').exists())
                self.assertEqual(checksum(output / 'evidence.enc'), checksum(encrypted))
                with ZipFile(output / 'evidence.zip') as archive:
                    self.assertEqual(archive.read('pilot.log'), payload)

    @unittest.skipUnless(os.environ.get('VINTAGE_RUN_PREVIEW_HTTP_TESTS') == '1', 'Needs loopback HTTP permissions')
    def test_transfer_lot004_size_and_twenty_four_max_size_photo_payloads(self):
        with TemporaryDirectory() as workspace:
            root = Path(workspace)
            for count in (6, 24):
                with self.subTest(photo_count=count), TemporaryDirectory(dir=root) as fixture:
                    lot = Path(fixture)
                    runner = lot / 'runner'
                    runner.mkdir()
                    source = lot / 'source.zip'
                    names = [f'photos/{i:02d}.bin' for i in range(count)]
                    with ZipFile(source, 'w') as archive:
                        for name in names:
                            archive.writestr(name, b'')
                    overhead = source.stat().st_size
                    total = 16_926_770 - overhead if count == 6 else 24 * 10 * 1024 * 1024
                    base, remainder = divmod(total, count)
                    block = os.urandom(CHUNK_BYTES)
                    with ZipFile(source, 'w') as archive:
                        for i, name in enumerate(names):
                            size = base + (remainder if i == 0 else 0)
                            with archive.open(name, 'w') as target:
                                while size:
                                    target.write(block[:min(size, CHUNK_BYTES)])
                                    size -= min(size, CHUNK_BYTES)
                    spec = ArchiveSpec(source.stat().st_size, checksum(source))
                    if count == 6:
                        self.assertEqual(spec.size, 16_926_770)
                    with self.relay(runner, spec) as info:
                        started = monotonic()
                        send_archive(info, self.signer, source, spec=spec)
                        elapsed = monotonic() - started
                    self.assertEqual(checksum(runner / 'blind.zip'), spec.sha256)
                    self.assertTrue((runner / 'input.ready').is_file())
                    print(f'Loopback authenticated ZIP ({count} frames): {spec.size} bytes in {elapsed:.2f}s', flush=True)
