"""Local integration coverage for the permanent transport operator and worker."""
import base64
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit
from zipfile import ZipFile

import lotnexo_managed_transport as transport
from test_owner_photo_supabase import FakeStorage, PROJECT, REVISION


class StorageFixture(FakeStorage):
    @staticmethod
    def token():
        claim = base64.urlsafe_b64encode(json.dumps({'exp': int(time()) + 1800}).encode()).decode().rstrip('=')
        return 'fixture.' + claim + '.signature'

    def request(self, verb, url, **kwargs):
        route = urlsplit(url)
        if verb == 'DELETE':
            for name in kwargs['json']['prefixes']:
                (self.directory / Path(name).name).unlink(missing_ok=True)
            return self.reply(200, value=[])
        if route.path.endswith('/object/list/lotnexo-transfer'):
            return self.reply(200, value=[{'name': entry.name} for entry in self.directory.iterdir()])
        if route.query.startswith('token=fixture.') and route.query.endswith('.signature'):
            url = url.replace(route.query, 'token=fixture.jwt')
        reply = super().request(verb, url, **kwargs)
        if verb == 'POST' and reply.ok:
            payload = reply.json()
            for field in ('url', 'signedURL'):
                if field in payload:
                    payload[field] = payload[field].replace('fixture.jwt', self.token())
            return self.reply(200, value=payload)
        return reply


class ManagedTransportTests(TestCase):
    def test_stage_worker_collect_and_retry_cleanup(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            remote = root/'remote'
            remote.mkdir()
            fixture = StorageFixture(remote)
            registry = {}

            def control(method, url, *, headers=None, body=None, allowed=(200,)):
                if '/functions/' in url:
                    self.assertEqual(headers['Authorization'], 'Bearer github-oidc-fixture')
                    self.assertEqual(headers['X-LOTNEXO-Job'], registry['id'])
                    self.assertNotIn('apikey', headers)
                    registry['run_id'] = '25'
                    return registry['payload']
                if method == 'POST':
                    registry.update(body, run_id=None)
                elif method == 'GET':
                    return [registry] if registry else []
                elif method == 'DELETE':
                    registry.clear()
                elif method == 'PATCH':
                    self.assertIn('run_id=eq.25', url)
                    registry.update(body)

            source = root/'source.zip'
            with ZipFile(source, 'w') as archive:
                archive.writestr('synthetic.txt', 'transport fixture')
            with (
                patch.object(transport.storage, 'PART_BYTES', 5 * 1024**2 - 28),
                patch.object(transport.storage.requests, 'request', fixture.request),
                patch.object(transport.storage.requests, 'get', lambda url, **kw: fixture.request('GET',url,**kw)),
                patch.object(transport, 'read_json', side_effect=control),
                patch.object(transport, 'oidc_token', return_value='github-oidc-fixture'),
                patch.dict(os.environ, {'LOTNEXO_SUPABASE_KEY': 'test-signer-only'}),
            ):
                operator = transport.Operator(PROJECT)
                transport.stage(operator, root/'operator', source, REVISION)
                self.assertTrue(registry['payload'])
                with patch.dict(os.environ, {
                    'LOTNEXO_JOB': registry['id'], 'GITHUB_RUN_ID': '25',
                    'GITHUB_SHA': REVISION, 'GITHUB_RUN_ATTEMPT': '1',
                    'GITHUB_REPOSITORY': transport.REPO,
                }):
                    del os.environ['LOTNEXO_SUPABASE_KEY']
                    transport.worker(PROJECT, root/'worker')
                transport.collect(operator, root/'operator')
                transport.collect(operator, root/'operator')
                self.assertIsNone(registry['payload'])
                self.assertFalse(list(remote.iterdir()))
                self.assertNotIn('key', transport.load(root/'operator'/'job.json'))
                expired = root/'abandoned'
                registry.clear()
                transport.stage(operator, expired, source, REVISION)
                with self.assertRaisesRegex(transport.StopRun, 'STILL_HAS_VALID_URLS'):
                    transport.expire(operator, expired)
                with patch.object(transport, 'time', return_value=time()+7201):
                    transport.expire(operator, expired)
                    transport.expire(operator, expired)
                self.assertFalse(registry)
                self.assertFalse(list(remote.iterdir()))
