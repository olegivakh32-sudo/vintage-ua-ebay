from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from PIL import Image

from lotnexo_p105 import create_app, ingest, load
from p106_storage import CASE_LIMIT, StorageUnavailable, TestStorage


class MemoryStorage(TestStorage):
    def __init__(self):
        self.objects = {}
        self.fail = False

    def names(self):
        return set(self.objects)

    def get(self, name, limit):
        return self.objects[name]

    def put(self, case, member, data):
        if self.fail:
            raise StorageUnavailable('fixture failure')
        self.objects[f'{case}-{member}'] = data


class P106PersistenceTests(TestCase):
    origin = 'https://p106-test.onrender.com'
    password = 'local-test-only-long-passphrase'
    headers = {'Authorization': 'Basic ' + b64encode(('owner:' + password).encode()).decode(),
               'Origin': origin}

    def client(self, root, storage):
        return create_app(root, self.password, storage=storage, render_origin=self.origin).test_client()

    def upload(self, client):
        files = []
        for color in ('red', 'blue'):
            image = BytesIO()
            with Image.new('RGB', (12, 12), color) as photo:
                photo.save(image, 'PNG')
            image.seek(0)
            files.append((image, color + '.png'))
        return client.post('/', base_url=self.origin, headers=self.headers,
                           data={'lot': 'LOT-104', 'main_photo': '1', 'photos': files})

    def test_recover_archive_hold_selection_and_analysis_after_empty_restart(self):
        store = MemoryStorage()
        with TemporaryDirectory() as first:
            root = Path(first)
            web = self.client(root, store)
            created = self.upload(web)
            self.assertEqual(created.status_code, 303)
            endpoint = created.location
            self.assertEqual(web.post(endpoint + '/selection', base_url=self.origin, headers=self.headers,
                                      data={'order': '2,1', 'main_photo': '2'}).status_code, 303)
            self.assertEqual(web.post(endpoint + '/validate-local', base_url=self.origin,
                                      headers=self.headers).status_code, 303)
            case = root / endpoint.rsplit('/', 1)[-1]
            originals = (case / 'originals.zip').read_bytes()
            details = load(case / 'case.json')
            with ZipFile(root / 'receipt.zip', 'w') as archive:
                archive.writestr('intake.json', json.dumps({
                    'seal': {key: details[key] for key in ('lot', 'archive_sha256', 'photo_sha256')},
                    'status': 'VALIDATED_WITHOUT_GENERATION', 'paid_requests': 0, 'budget_reserved': False,
                }))
            ingest(case, root / 'receipt.zip', storage=store)
            store.put(case.name, 'commercial.json', b'{"status":"REVIEW","fields":{},"commercial":{},"seo":null,"leads":[],"manufacturer_reference":{}}')
        with TemporaryDirectory() as second:
            fresh = Path(second)
            store.restore(fresh)
            web = self.client(fresh, store)
            self.assertEqual(web.get(endpoint, base_url=self.origin).status_code, 401)
            self.assertEqual(web.get(endpoint + '/originals.zip', base_url=self.origin).status_code, 401)
            self.assertEqual(web.get(endpoint, headers=self.headers).status_code, 403)
            self.assertEqual(web.post(endpoint + '/validate-local', base_url=self.origin,
                                      headers=self.headers | {'Origin': 'https://other.example'}).status_code, 403)
            with web.get(endpoint + '/originals.zip', base_url=self.origin, headers=self.headers) as reply:
                self.assertEqual(reply.get_data(), originals)
            page = web.get(endpoint, base_url=self.origin, headers=self.headers).get_data(as_text=True)
            self.assertIn('HOLD · цілісність підтверджено', page)
            self.assertIn('P095 підтвердив цілісність', page)
            card = web.get(endpoint + '/card.json', base_url=self.origin, headers=self.headers).json
            self.assertEqual(card['case']['main_photo'], 2)
            self.assertEqual(card['case']['photo_order'], [2, 1])
            self.assertEqual(card['commercial']['status'], 'REVIEW')

    def test_ambiguous_storage_failure_blocks_future_requests(self):
        store = MemoryStorage()
        store.fail = True
        with TemporaryDirectory() as directory:
            web = self.client(Path(directory), store)
            self.assertEqual(self.upload(web).status_code, 503)
            self.assertEqual(web.get('/', base_url=self.origin, headers=self.headers).status_code, 503)
            self.assertFalse(store.objects)

    def test_limit_blocks_ninth_upload(self):
        store = MemoryStorage()
        with TemporaryDirectory() as directory:
            web = self.client(Path(directory), store)
            for _ in range(CASE_LIMIT):
                self.assertEqual(self.upload(web).status_code, 303)
            self.assertEqual(self.upload(web).status_code, 409)
            self.assertEqual(len(store.objects), CASE_LIMIT)

    def test_persistent_budget_denial_precedes_remote_download(self):
        from unittest.mock import Mock, patch

        store = TestStorage('https://abcdefghijklmnopqrst.supabase.co', 'fixture', 'owner', 'fixture',
                            '00000000-0000-0000-0000-000000000000')
        store.egress = Mock()
        store.egress.command.return_value = None
        with patch.object(store, '_request') as request, self.assertRaisesRegex(StorageUnavailable, 'BUDGET_LIMIT'):
            store.get('a' * 32 + '-00-0.part', 12)
        request.assert_not_called()
        store.egress.command.assert_called_once_with('reserve', case='a' * 32, module='photo_part', bytes=12)
