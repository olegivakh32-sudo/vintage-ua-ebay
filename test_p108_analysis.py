from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from lotnexo_p105 import create_app, ingest, load
from owner_photo_trial import verified_inputs
from p107_upload import Uploads
from p108_analysis import INTAKE_LIMIT, PhotoAnalysis
import test_p107_upload


class PhotoAnalysisTests(TestCase):
    def test_preserves_p107_and_restores_large_album_with_technical_and_duplicate_frames(self):
        store = test_p107_upload.Remote()
        fake = test_p107_upload.P107UploadTests()
        archive = self._new_album(store, fake, 10)
        second = self._new_album(store, fake, 24, key='c')
        second_before = json.loads(store.objects_by_name[second + '-final.json'])
        initial = json.loads(store.objects_by_name[archive + '-final.json'])
        new = self._new_album(store, fake, 48, duplicate=True, key='b')

        with TemporaryDirectory() as directory:
            root = Path(directory)
            uploads = Uploads(root, store, max_frames=INTAKE_LIMIT)
            uploads.restore()
            self.assertEqual(load(root / archive / 'case.json')['archive_sha256'], initial['archive_sha256'])
            self.assertEqual(load(root / second / 'case.json')['archive_sha256'], second_before['archive_sha256'])
            case = root / new
            original = load(case / 'case.json')
            self.assertEqual(len(original['photo_sha256']), 48)
            self.assertEqual(original['photo_sha256'][-1], original['photo_sha256'][0])
            analysis = PhotoAnalysis(uploads)
            with patch('p108_analysis.composition_and_tone', return_value={'kind': 'GENERAL_VIEW', 'score': 1}), \
                    patch('p108_analysis.image_sharpness', return_value=.3), \
                    patch('p108_analysis.measurement_hint', return_value=None), \
                    patch('p108_analysis.read_retail_codes', return_value=[]):
                plan = analysis(case)
            self.assertEqual(plan['technical'], [1, 2, 3, 4, 5])
            self.assertEqual(plan['duplicates'], [48])
            self.assertEqual(len(plan['worker']), 24)
            self.assertTrue(set(plan['technical']) <= set(plan['worker']))
            self.assertEqual(len(plan['listing']), 24)
            self.assertTrue(set(plan['listing']).isdisjoint([1, 2, 3, 4, 5, 48]))
            with (root / 'analysis.zip').open('w+b') as bundle:
                seal = analysis.export(case, bundle)
            self.assertEqual(verified_inputs(root / 'analysis.zip')[0], seal)
            self.assertEqual(seal['photo_sha256'], [original['photo_sha256'][index - 1]
                                                   for index in plan['worker']])
            self.assertNotEqual(seal['archive_sha256'], original['archive_sha256'])
            client = create_app(root, fake.password, uploads=uploads, storage=store,
                                render_origin=fake.origin, photo_analysis=analysis).test_client()
            route = '/case/' + new
            self.assertEqual(client.get(route + '/analysis.zip', base_url=fake.origin).status_code, 401)
            with client.get(route + '/analysis.zip', base_url=fake.origin, headers=fake.headers) as response:
                self.assertEqual(response.get_data(), (root / 'analysis.zip').read_bytes())
            export_route = route + '/ebay-photos.zip'
            self.assertEqual(client.get(export_route, base_url=fake.origin).status_code, 401)
            self.assertEqual(fake.post(client, route + '/selection', data={
                'order': ','.join(map(str, range(48, 0, -1))), 'main_photo': '25',
            }).status_code, 303)
            with client.get(export_route, base_url=fake.origin, headers=fake.headers) as response:
                self.assertEqual(response.status_code, 200)
                with ZipFile(BytesIO(response.get_data())) as exported:
                    entries = json.loads(exported.read('manifest.json'))['photos']
                    order = [row['original_photo'] for row in entries]
                    self.assertEqual(order, [25, *range(47, 25, -1), 24])
                    self.assertEqual([row['sha256'] for row in entries],
                                     [original['photo_sha256'][number - 1] for number in order])
            self.assertEqual(load(case / 'case.json'), original)
            self.assertEqual(fake.post(client, route + '/validate-local').status_code, 303)
            result = root / 'receipt.zip'
            with ZipFile(result, 'w') as output:
                output.writestr('intake.json', json.dumps({
                    'seal': seal, 'status': 'VALIDATED_WITHOUT_GENERATION',
                    'paid_requests': 0, 'budget_reserved': False,
                }))
            with self.assertRaises(ValueError):
                ingest(case, result, storage=store)
            ingest(case, result, storage=store, analysis_seal=seal)
            self.assertEqual(load(case / 'validation.json')['seal'], seal)

    def _new_album(self, store, fake, count, duplicate=False, key='a'):
        identifier = key * 32
        originals = fake.pictures(count)
        if duplicate:
            originals[-1] = originals[0]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            uploads = Uploads(root, store, max_frames=INTAKE_LIMIT if duplicate else 24)
            uploads.restore()
            info = fake.description(originals)['files']
            if duplicate:
                for row, hint in zip(info, ('ruler', 'scale', 'markings', 'defect', 'service')):
                    row['hint'] = hint
            uploads.begin(identifier, info)
            for index, raw in enumerate(originals):
                uploads.accept(identifier, index, 0, raw, info[index]['sha256'])
            uploads.finish(identifier, 2)
        return identifier

    def test_image_search_uses_only_the_checked_cover_and_preserves_hold(self):
        from PIL import Image
        from lotnexo_p105 import save_case
        from p108_analysis import ebay_search_image

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = list(map(BytesIO, test_p107_upload.P107UploadTests.pictures(2)))
            directory = root / save_case(root, 'LOT-901', files, 2)
            case = load(directory / 'case.json')
            hold = (directory / 'originals.zip').read_bytes()
            plan = {'technical': [], 'duplicates': [], 'listing_eligible': [1, 2]}
            with Image.open(BytesIO(ebay_search_image(directory, case, plan))) as image:
                self.assertEqual(image.format, 'JPEG')
                self.assertFalse(image.getexif())
            with self.assertRaises(ValueError):
                ebay_search_image(directory, case, plan | {'technical': [2]})
            self.assertEqual((directory / 'originals.zip').read_bytes(), hold)
