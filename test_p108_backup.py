from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from PIL import Image

from lotnexo_p105 import create_app, save_case


class BackupExportTests(TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        password = 'isolated-backup-test-password'
        self.client = create_app(self.root, password).test_client()
        self.headers = {'Authorization': 'Basic ' + b64encode(f'owner:{password}'.encode()).decode(),
                        'Origin': 'http://localhost'}

    def add_lot(self, lot):
        files = [BytesIO() for _ in range(3)]
        for index, file in enumerate(files):
            with Image.new('RGB', (12, 12), (index, 30, 40)) as photo:
                photo.save(file, 'PNG')
            file.seek(0)
        case = save_case(self.root, lot, files, 1)
        return case, (self.root / case / 'originals.zip').read_bytes()

    def test_individual_android_download_names_and_authentication(self):
        for lot in ('LOT-001', 'LOT-002'):
            case, originals = self.add_lot(lot)
            for path, extension in (('originals.zip', 'zip'), ('card.json', 'json')):
                url = f'/case/{case}/{path}'
                self.assertEqual(self.client.get(url).status_code, 401)
                with self.client.get(url, headers=self.headers) as response:
                    self.assertEqual(response.headers['Content-Disposition'],
                                     f'attachment; filename={lot}.{extension}')
                    if extension == 'zip':
                        self.assertEqual(response.data, originals)
                    else:
                        self.assertEqual(response.json['case']['lot'], lot)

    def test_bulk_backup_contains_sealed_archives_and_current_selection(self):
        first, first_bytes = self.add_lot('LOT-001')
        _, second_bytes = self.add_lot('LOT-002')
        edited = self.client.post(f'/case/{first}/selection', headers=self.headers,
                                  data={'order': '3,2,1', 'main_photo': '3'})
        self.assertEqual(edited.status_code, 303)
        self.assertEqual(self.client.get('/backup.zip').status_code, 401)
        with self.client.get('/backup.zip', headers=self.headers) as response:
            self.assertEqual(response.status_code, 200)
            self.assertRegex(response.headers['Content-Disposition'],
                             r'attachment; filename=LOTNEXO-backup-\d{8}-\d{6}-\d{6}[+-]\d{4}\.zip')
            self.assertEqual(response.content_length, len(response.data))
            with ZipFile(BytesIO(response.data)) as backup:
                self.assertEqual(backup.read('LOT-001.zip'), first_bytes)
                self.assertEqual(backup.read('LOT-002.zip'), second_bytes)
                records = {row['lot']: row for row in json.loads(backup.read('manifest.json'))['lots']}
                selected = records['LOT-001']
                self.assertEqual(selected['archive_sha256'], sha256(first_bytes).hexdigest())
                card = backup.read('LOT-001.json')
                self.assertEqual(selected['card_sha256'], sha256(card).hexdigest())
                self.assertEqual(selected['photo_sha256'], json.loads(card)['case']['photo_sha256'])
                self.assertEqual(selected['photo_order'], [3, 2, 1])
                self.assertEqual(selected['main_photo'], 3)
        self.assertEqual((self.root / first / 'originals.zip').read_bytes(), first_bytes)

    def test_duplicate_lot_numbers_get_separate_paths_and_tampering_stops_export(self):
        first, _ = self.add_lot('LOT-001')
        self.add_lot('LOT-001')
        with self.client.get('/backup.zip', headers=self.headers) as response:
            with ZipFile(BytesIO(response.data)) as archive:
                members = json.loads(archive.read('manifest.json'))['lots']
                self.assertEqual(len({row['card'] for row in members}), 2)
                self.assertEqual(len({row['originals'] for row in members}), 2)
        with (self.root / first / 'originals.zip').open('ab') as archive:
            archive.write(b'changed')
        self.assertEqual(self.client.get('/backup.zip', headers=self.headers).status_code, 409)
