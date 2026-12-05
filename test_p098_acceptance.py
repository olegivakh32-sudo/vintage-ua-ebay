"""Offline acceptance of the stable worker. RFC test keys are never deployed."""

from base64 import b64encode
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PIL import Image

import lotnexo_managed_transport as transport
import lotnexo_signed_analysis as signed
from analysis_admission import VALIDATION_AUDIENCE
from s1_acceptance import StopRun


# Public RFC 8032 test vector, scoped only to offline tests.
TEST_KEY = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(
    '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60'))
REVISION = 'f' * 40
JOB = 'b33a5740-042f-4c05-9459-feb773482662'


def archive_at(root):
    path = root / 'input.zip'
    image = BytesIO()
    Image.new('RGB', (8, 8), 'navy').save(image, format='PNG')
    raw = image.getvalue()
    with ZipFile(path, 'w') as archive:
        archive.writestr('photos/01.png', raw)
        archive.writestr('lot.json', json.dumps({'lot': 'LOT-011', 'photos': ['photos/01.png'],
                                              'originals': [{'photo': 1, 'sha256': sha256(raw).hexdigest()}]}))
    return path


def grant_for(digest, *, lot='LOT-011'):
    data = json.dumps({'audience': VALIDATION_AUDIENCE, 'lot': lot, 'id': JOB,
                       'archive_sha256': digest, 'revision': REVISION, 'maximum_usd': '0',
                       'expires_at': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}).encode()
    return {'payload': b64encode(data).decode(), 'signature': b64encode(TEST_KEY.sign(data)).decode(),
            'validation_only': True}


class StableAcceptance(TestCase):
    def test_no_spend_worker_returns_authenticated_private_result(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            original = archive_at(root)
            digest = transport.checksum(original)
            spec = transport.ArchiveSpec(original.stat().st_size, digest)
            key = b'\x55' * 32
            ref = 'refs/tags/' + transport.SIGNED_TAG
            env = {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': ref, 'GITHUB_SHA': REVISION,
                   'GITHUB_WORKFLOW_SHA': REVISION, 'LOTNEXO_VALIDATION_ONLY': 'true',
                   'GITHUB_WORKFLOW_REF': f'{transport.REPO}/.github/workflows/{transport.SIGNED_WORKFLOW}@{ref}',
                   'LOTNEXO_GRANT_PUBLIC_KEY': TEST_KEY.public_key().public_bytes_raw().hex()}

            def receive(project, directory, *, analysis, authorize):
                self.assertTrue(analysis)
                authorize({'grant': grant_for(digest), 'sha256': digest}, REVISION)
                return JOB, '1', REVISION, spec, {}, key, original

            with patch.dict(os.environ, env), patch.object(transport, 'receive_archive', side_effect=receive),                     patch.object(transport.storage, 'deliver_result') as deliver,                     patch.object(signed, 'preflight') as preflight, patch.object(signed, 'reserve_grant') as reserve:
                signed.worker('project', root)
                preflight.assert_not_called()
                reserve.assert_not_called()
                deliver.assert_called_once()
            wire = (root / 'evidence.enc').read_bytes()
            with ZipFile(BytesIO(transport.AESGCM(key).decrypt(
                    wire[:12], wire[12:], transport.analysis_aad(JOB, '1', REVISION)))) as result:
                report = json.loads(result.read('intake.json'))
                self.assertEqual(report['seal']['archive_sha256'], digest)
                self.assertFalse(report['budget_reserved'])
                self.assertEqual(report['paid_requests'], 0)

    def test_zero_budget_cannot_be_promoted_and_archive_substitution_fails(self):
        digest = 'a' * 64
        envelope = grant_for(digest)
        key = TEST_KEY.public_key().public_bytes_raw()
        with self.assertRaises(StopRun):
            signed.authorize(envelope | {'validation_only': False}, key, digest, REVISION)
        with self.assertRaises(StopRun):
            signed.authorize(envelope, key, 'b' * 64, REVISION)

    def test_ambiguous_prior_dispatch_is_not_sent_again(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            transport.save(root / 'job.json', {'id': JOB, 'revision': REVISION})
            transport.save(root / 'dispatch.json', {'ref': transport.SIGNED_TAG})
            operator = type('Operator', (), {'row': lambda self, _: {'revision': REVISION, 'run_id': None,
                                                                    'payload': {'plan': {}}}})()
            with patch.object(transport, 'transfer_expiry', return_value=10**12),                     patch.object(transport.subprocess, 'run', return_value=type('Result', (), {'stdout': REVISION})()) as gh:
                with self.assertRaisesRegex(StopRun, 'ALREADY_ATTEMPTED'):
                    transport.dispatch(operator, root, transport.SIGNED_TAG, workflow=transport.SIGNED_WORKFLOW)
                self.assertEqual(gh.call_count, 1)
                self.assertNotIn('workflow', gh.call_args.args[0])
