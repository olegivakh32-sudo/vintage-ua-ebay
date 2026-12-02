from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
import requests

from lot004_transport_only import create_fixture
import owner_photo_supabase as storage
from owner_photo_transfer import ArchiveSpec, checksum
import owner_photo_trial_live as trial
from s1_acceptance import StopRun


PROJECT = 'a' * 20
SCOPE = 'b' * 24
KEY = bytes(range(32))
REVISION = 'c' * 40


class FakeStorage:
    """Confined to the requested API shape, with disk-backed synthetic objects."""

    def __init__(self, directory):
        self.directory = directory
        self.calls = []
        self.blocked = None
        self.expose = False

    def reply(self, status, *, data=None, value=None):
        reply = requests.Response()
        reply.status_code = status
        reply._content = data if value is None else json.dumps(value).encode()
        reply._content_consumed = True
        return reply

    def request(self, verb, url, *, headers=None, allow_redirects=False, data=None, **kwargs):
        assert not allow_redirects
        route = urlsplit(url)
        assert route.hostname == f'{PROJECT}.supabase.co'
        if route.path.endswith('/bucket/lotnexo-transfer'):
            assert headers.get('apikey') == 'test-signer-only'
            return self.reply(200, value={'public': False})
        name = Path(route.path).name
        local = self.directory / name
        self.calls.append((verb, name))
        if verb == 'POST':
            assert headers.get('apikey') == 'test-signer-only'
            upload = '/upload/sign/' in route.path
            if upload:
                assert headers.get('x-upsert') == 'true'
                field = 'url'
            else:
                assert kwargs['json'] == {'expiresIn': 1800}
                assert local.is_file()
                field = 'signedURL'
            return self.reply(200, value={field: route.path.split('/storage/v1')[1] + '?token=fixture.jwt'})
        assert 'apikey' not in (headers or {})
        if '/object/public/' in route.path:
            assert headers['Range'] == 'bytes=0-0'
            return self.reply(206 if self.expose else 400, data=b'')
        assert route.query == 'token=fixture.jwt'
        if name == self.blocked:
            raise requests.ReadTimeout
        if verb == 'PUT':
            assert headers.get('x-upsert') == 'true'
            assert headers.get('Content-Type') == 'application/octet-stream'
            local.write_bytes(data)
            return self.reply(200, value={})
        if verb == 'GET' and local.exists():
            return self.reply(200, data=local.read_bytes())
        return self.reply(404, value={})


class SupabasePrivateTransferTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        remote = self.root / 'storage'
        remote.mkdir()
        self.fake = FakeStorage(remote)
        self.enterContext(patch('owner_photo_supabase.requests.request', self.fake.request))
        self.enterContext(patch('owner_photo_supabase.requests.get', lambda url, **kw: self.fake.request('GET', url, **kw)))
        self.enterContext(patch('owner_photo_supabase.sleep'))
        self.signer = storage.Signer(PROJECT, 'test-signer-only')

    def stage(self, source, spec):
        target = self.root / 'stage'
        storage.stage_inputs(self.signer, SCOPE, KEY, source, spec, target)
        self.assertEqual((target / 'github-transfer.json').stat().st_mode & 0o777, 0o600)
        return json.loads((target / 'github-transfer.json').read_bytes())

    def test_lot_size_zip_is_encrypted_and_reassembled_exactly(self):
        source = self.root / 'synthetic.zip'
        spec = create_fixture(source, 'lot-size')
        self.assertEqual(spec.size, 16_926_770)
        plan = self.stage(source, spec)
        self.assertEqual(len(plan['input']), 4)
        self.assertEqual((self.fake.directory / 'in-00').stat().st_size, storage.PART_BYTES + 28)
        archive = self.root / 'blind.zip'
        storage.fetch_input(plan, spec, archive)
        self.assertTrue(spec.matches(archive))

    def test_24_photo_zip_uses_signed_parts_and_bridges_worker(self):
        source = self.root / 'synthetic.zip'
        spec = create_fixture(source, '24-max')
        self.assertEqual(spec.size, 251_660_854)
        plan = self.stage(source, spec)
        self.assertGreater(len(plan['input']), 1)
        self.assertEqual(len(plan['input']), len(storage.part_sizes(spec.size)))
        runner = self.root / 'runner'
        runner.mkdir()
        config = {trial.TRANSFER_SECRET: json.dumps(plan), 'GITHUB_RUN_ID': '1234'}
        with patch.multiple('owner_photo_trial_live', ARCHIVE_BYTES=spec.size, ARCHIVE_SHA=spec.sha256):
            trial.storage_operation('fetch', runner, REVISION, config)
            trial.storage_operation('probe', runner, REVISION, config)
        self.assertTrue(spec.matches(runner / 'blind.zip'))
        self.assertTrue(all(p.stat().st_size <= storage.PART_BYTES + 28 for p in self.fake.directory.iterdir()))
        self.assertNotIn('test-signer-only', json.dumps(plan))

    def test_interrupted_input_and_result_skip_confirmed_parts(self):
        with patch.multiple('owner_photo_supabase', PART_BYTES=1024, MAX_RESULT=4096):
            source = self.root / 'synthetic.zip'
            source.write_bytes(b'fixture' * 410)
            spec = ArchiveSpec(source.stat().st_size, checksum(source))
            plan = self.stage(source, spec)
            calls_before = len(self.fake.calls)
            self.stage(source, spec)
            self.assertFalse(any(verb == 'PUT' for verb, _ in self.fake.calls[calls_before:]))
            runner = self.root / 'runner'
            runner.mkdir()
            self.fake.blocked = 'in-01'
            with self.assertRaisesRegex(StopRun, 'SUPABASE_GET_TRANSPORT_FAILED'):
                storage.fetch_input(plan, spec, runner / 'blind.zip')
            self.assertFalse((runner / 'blind.zip').exists())
            self.assertEqual((runner / 'supabase-input.part').stat().st_size, 1024)
            self.fake.blocked = None
            log = len(self.fake.calls)
            storage.fetch_input(plan, spec, runner / 'blind.zip')
            self.assertEqual(self.fake.calls[log:].count(('GET', 'in-00')), 1)  # anonymous privacy check only
            self.assertTrue(spec.matches(runner / 'blind.zip'))

            # A genuine encrypted evidence envelope, with deterministic incompressible test content.
            (runner / 'pilot.log').write_bytes(b''.join(sha256(str(i).encode()).digest() for i in range(80)))
            recipient = X25519PrivateKey.generate()
            keyfile = self.root / 'fixture-key'
            keyfile.write_bytes(recipient.private_bytes_raw())
            result = runner / 'encrypted.enc'
            trial.encrypt_evidence(runner, result, recipient.public_key().public_bytes_raw().hex())
            self.fake.blocked = 'out-01'
            with self.assertRaisesRegex(StopRun, 'SUPABASE_PUT_TRANSPORT_FAILED'):
                storage.deliver_result(plan, spec, result, '1234', REVISION)
            self.assertFalse((self.fake.directory / 'receipt').exists())
            self.fake.blocked = None
            log = len(self.fake.calls)
            storage.deliver_result(plan, spec, result, '1234', REVISION)
            self.assertNotIn(('PUT', 'out-00'), self.fake.calls[log:])
            self.fake.blocked = 'out-01'
            local = self.root / 'download'
            with self.assertRaisesRegex(StopRun, 'SUPABASE_GET_TRANSPORT_FAILED'):
                storage.receive_result(self.signer, SCOPE, KEY, local, '1234', REVISION)
            self.assertEqual((local / 'supabase-result.part').stat().st_size, 1024)
            self.fake.blocked = None
            log = len(self.fake.calls)
            received, receipt = storage.receive_result(self.signer, SCOPE, KEY, local, '1234', REVISION)
            self.assertNotIn(('GET', 'out-00'), self.fake.calls[log:])
            self.assertEqual(checksum(received), receipt['sha256'])
            trial.decrypt_evidence(received, keyfile, local / 'evidence.zip')
            self.assertTrue((local / 'evidence.zip').is_file())

    def test_public_objects_foreign_signed_paths_and_corrupt_parts_fail_closed(self):
        source = self.root / 'synthetic.zip'
        source.write_bytes(b'fixture')
        spec = ArchiveSpec(source.stat().st_size, checksum(source))
        plan = self.stage(source, spec)
        for replacement in ('https://elsewhere.invalid/storage', plan['input'][0]['url'].replace('in-00', 'in-01')):
            changed = plan | {'input': [plan['input'][0] | {'url': replacement}]}
            with self.assertRaisesRegex(StopRun, 'SUPABASE_SIGNED_OBJECT_INVALID'):
                storage.fetch_input(changed, spec, self.root / 'blind.zip')
        with self.assertRaisesRegex(StopRun, 'SUPABASE_INPUT_LINK_EXPIRED'):
            storage.fetch_input(plan | {'read_until': 0}, spec, self.root / 'blind.zip')
        self.fake.expose = True
        with self.assertRaisesRegex(StopRun, 'SUPABASE_ANONYMOUS_ACCESS_NOT_BLOCKED'):
            storage.fetch_input(plan, spec, self.root / 'blind.zip')
        self.fake.expose = False
        part = self.fake.directory / 'in-00'
        data = part.read_bytes()
        part.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with self.assertRaisesRegex(StopRun, 'SUPABASE_INPUT_PART_CHECKSUM_MISMATCH'):
            storage.fetch_input(plan, spec, self.root / 'blind.zip')
        self.assertFalse((self.root / 'blind.zip').exists())
