from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from PIL import Image

from lotnexo_p105 import create_app, ingest, load


class MobileIsolationTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.app = create_app(self.root, 'fixture-owner-password')
        self.client = self.app.test_client()
        self.headers = {'Authorization': 'Basic ' + b64encode(b'owner:fixture-owner-password').decode(),
                        'Origin': 'http://localhost'}

    def upload(self, lot, count, main=1):
        originals = []
        for i in range(count):
            image = BytesIO()
            Image.new('RGB', (60, 60), (i, 20, 40)).save(image, 'PNG')
            originals.append((BytesIO(image.getvalue()), f'{i}.png'))
        return self.client.post('/', data={'lot': lot, 'photos': originals, 'main_photo': str(main)},
                                headers=self.headers)

    def test_sealed_archive_photo_order_and_restart(self):
        created = self.upload('LOT-007', 24, 5)
        self.assertEqual(created.status_code, 303)
        url = created.location
        case = self.client.get(url + '/card.json', headers=self.headers).json['case']
        self.assertEqual(case['photo_order'], [5, 1, 2, 3, 4, *range(6, 25)])
        original = self.client.get(url + '/originals.zip', headers=self.headers)
        sealed = original.get_data()
        original.close()
        self.assertEqual(self.client.post(url + '/selection', data={'order': ','.join(map(str, range(24, 0, -1))),
                              'main_photo': '24'}, headers=self.headers).status_code, 303)
        restarted = create_app(self.root, 'fixture-owner-password').test_client()
        after = restarted.get(url + '/card.json', headers=self.headers).json
        self.assertEqual(after['case']['photo_order'], list(range(24, 0, -1)))
        output = restarted.get(url + '/originals.zip', headers=self.headers)
        self.assertEqual(output.get_data(), sealed)
        output.close()
        self.assertEqual(restarted.get(url + '/photo/24', headers=self.headers).status_code, 200)
        self.assertIsNone(after['commercial'])

    def test_two_lots_are_isolated_and_unsigned_upload_has_no_generation(self):
        a = self.upload('LOT-008', 1).location
        b = self.upload('LOT-009', 2).location
        d1, d2 = (self.root / location.rsplit('/', 1)[-1] for location in (a, b))
        source = load(d1 / 'case.json')
        receipt = d1 / 'fixture.zip'
        with ZipFile(receipt, 'w') as package:
            package.writestr('intake.json', json.dumps({'seal': {field: source[field] for field in
                            ('lot', 'archive_sha256', 'photo_sha256')}, 'paid_requests': 0,
                            'budget_reserved': False, 'status': 'VALIDATED_WITHOUT_GENERATION'}))
        ingest(d1, receipt)
        with self.assertRaises(ValueError):
            ingest(d2, receipt)
        self.assertFalse((d2 / 'validation.json').exists())
        self.assertEqual(self.client.get(a).status_code, 401)
        self.assertEqual(self.client.post(a + '/selection', headers=self.headers | {'Origin': 'https://example.org'}).status_code, 403)
        self.assertEqual(self.upload('LOT-009', 25).status_code, 400)

    def test_p113_zero_cost_action_and_manual_values_preserve_hold(self):
        url = self.upload('LOT-010', 1).location
        path = self.root / url.rsplit('/', 1)[-1] / 'originals.zip'
        before = path.read_bytes()
        self.assertEqual(self.client.post(url + '/analyse-card').status_code, 401)
        self.assertEqual(self.client.post(url + '/analyse-card', headers=self.headers).status_code, 303)
        self.assertEqual(self.client.post(url + '/analyse-card', data={
            'manual': '1', 'type': 'Camera', 'package_length_cm': '12',
        }, headers=self.headers).status_code, 303)
        result = self.client.get(url + '/card.json', headers=self.headers).json['commercial']
        self.assertEqual(result['owner_fields'], {'type': 'Camera'})
        self.assertEqual(result['commercial']['shipping']['packed_weight_kg'], 0.5)
        self.assertEqual(result['cost_usd'], '0')
        page = self.client.get(url, headers=self.headers).get_data(as_text=True)
        self.assertIn('500 г (розрахункова вага посилки)', page)
        self.assertIn('Внесено власником', page)
        self.assertEqual(path.read_bytes(), before)

    def test_follow_collects_existing_run_without_dispatch(self):
        from unittest.mock import patch
        from lotnexo_p105 import REVISION, follow

        case = self.root / self.upload('LOT-010', 1).location.rsplit('/', 1)[-1]
        work = case / 'transport'
        work.mkdir()
        (work / 'dispatch.json').write_text('{}')
        with (patch('lotnexo_p105.subprocess.check_output', side_effect=[
                  json.dumps({'state': 'CLAIMED_CHECK_RUN', 'run_id': '41'}),
                  json.dumps({'head_sha': REVISION, 'run_attempt': 1, 'status': 'completed',
                              'path': '.github/workflows/lotnexo-signed-analysis.yml', 'conclusion': 'success'})
              ]) as read, patch('lotnexo_p105.subprocess.run') as launch,
              patch('lotnexo_p105.ingest') as ingest_result):
            follow(case, ['worker'])
        self.assertEqual(read.call_count, 2)
        launch.assert_called_once_with(['worker', 'collect', str(work)], check=True, timeout=90)
        ingest_result.assert_called_once_with(case, work / 'result/analysis-evidence.zip')

    def test_preview_origin_and_local_hold_integrity(self):
        origin = 'https://example--3000--preview.chatgpt.site'
        url = self.upload('LOT-011', 1).location
        client = create_app(self.root, '', preview_origin=origin).test_client()
        self.assertEqual(client.get(url).status_code, 403)
        endpoint = url + '/validate-local'
        self.assertEqual(client.post(endpoint, base_url=origin).status_code, 403)
        self.assertEqual(client.post(endpoint, base_url=origin, headers={'Origin': origin}).status_code, 303)
        self.assertIn('цілісність підтверджено', client.get(url, base_url=origin).get_data(as_text=True))
        case = self.root / url.rsplit('/', 1)[-1]
        with (case / 'originals.zip').open('ab') as stream:
            stream.write(b'tamper')
        self.assertEqual(client.post(endpoint, base_url=origin, headers={'Origin': origin}).status_code, 409)
        self.assertNotIn('цілісність підтверджено', client.get(url, base_url=origin).get_data(as_text=True))
