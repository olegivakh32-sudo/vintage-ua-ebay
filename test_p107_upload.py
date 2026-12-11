from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from PIL import Image

from lotnexo_p105 import create_app, load
from p107_upload import PART, Uploads
import test_p106_storage


class Remote(test_p106_storage.MemoryStorage):
    def objects(self):
        return set(self.objects_by_name)

    def __init__(self):
        super().__init__()
        self.objects_by_name = self.__dict__.pop('objects')

    def get(self, name, limit):
        return self.objects_by_name[name]

    def save_member(self, name, data):
        if name in self.objects_by_name:
            assert self.objects_by_name[name] == data
        self.objects_by_name[name] = data

    def put(self, case, member, data):
        self.objects_by_name[f'{case}-{member}'] = data

    def discard(self, names):
        for name in names:
            self.objects_by_name.pop(name, None)


class P107UploadTests(TestCase):
    origin = test_p106_storage.P106PersistenceTests.origin
    headers = test_p106_storage.P106PersistenceTests.headers
    password = test_p106_storage.P106PersistenceTests.password

    def client(self, root, store):
        uploads = Uploads(Path(root), store)
        uploads.restore()
        return create_app(Path(root), self.password, storage=store, render_origin=self.origin,
                          uploads=uploads).test_client()

    @staticmethod
    def pictures(count, padding=0):
        originals = []
        for index in range(count):
            with BytesIO() as raw, Image.new('RGB', (12, 12), (index, 10, 10)) as image:
                image.save(raw, 'PNG')
                originals.append(raw.getvalue() + b'x' * padding)
        return originals

    def post(self, client, path, **arguments):
        return client.post(path, base_url=self.origin, headers=self.headers, **arguments)

    def part(self, client, path, data):
        return client.post(path, base_url=self.origin, data=data,
                           headers=self.headers | {'X-Part-SHA256': sha256(data).hexdigest()})

    @staticmethod
    def description(originals):
        return {'files': [{'size': len(data), 'sha256': sha256(data).hexdigest()} for data in originals]}

    def test_11_photo_batch_exceeds_old_cap_and_resumes_with_hold(self):
        store = Remote()
        originals = self.pictures(11, 2_500_000)
        self.assertGreater(sum(map(len, originals)), 26_214_400)
        path = '/uploads/' + 'a' * 32
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            self.assertEqual(web.get('/uploads/active', base_url=self.origin).status_code, 401)
            self.assertEqual(self.post(web, path + '/begin', json=self.description(originals)).json['lot'], 'LOT-001')
            self.assertEqual(self.part(web, path + '/0/0', originals[0][:PART]).status_code, 200)
            self.assertEqual(self.part(web, path + '/0/0', b'x' * PART).status_code, 400)
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            self.assertEqual(self.post(web, path + '/begin', json=self.description(originals)).json['parts'][0], [0])
            for index, image in enumerate(originals):
                if index:
                    self.assertEqual(self.part(web, f'{path}/{index}/0', image[:PART]).status_code, 200)
                self.assertEqual(self.part(web, f'{path}/{index}/1', image[PART:]).status_code, 200)
            location = self.post(web, path + '/finish', json={'main_photo': 5}).json['location']
            self.assertEqual(self.post(web, path + '/finish', json={'main_photo': 5}).json['location'], location)
            self.assertFalse((Path(directory) / '.p107-parts').exists())
            self.assertEqual(len([key for key in store.objects() if key.endswith('.part')]), 22)
            self.assertEqual(self.post(web, location + '/validate-local').status_code, 303)
            self.assertEqual(self.post(web, path + '/cancel').status_code, 400)
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            with web.get(location + '/originals.zip', base_url=self.origin, headers=self.headers) as response:
                with ZipFile(BytesIO(response.get_data())) as package:
                    self.assertEqual([package.read(f'photos/{i:02}.png') for i in range(1, 12)], originals)
            page = web.get(location, base_url=self.origin, headers=self.headers).get_data(as_text=True)
            self.assertIn('цілісність підтверджено', page)
            card = web.get(location + '/card.json', base_url=self.origin, headers=self.headers).json['case']
            self.assertEqual(card['main_photo'], 5)
            self.assertEqual(card['photo_order'], list(range(1, 12)))
            next_path = '/uploads/' + 'b' * 32
            self.assertEqual(self.post(web, next_path + '/begin', json=self.description(self.pictures(24))).json['lot'],
                             'LOT-002')
            self.assertEqual(self.post(web, next_path + '/cancel').status_code, 200)

    def test_24_originals_and_quota(self):
        store = Remote()
        originals = self.pictures(24)
        path = '/uploads/' + 'c' * 32
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            with patch('p107_upload.TOTAL', 1):
                self.assertEqual(self.post(web, path + '/begin', json=self.description(originals)).status_code, 400)
                self.assertFalse(store.objects_by_name)
            self.assertEqual(self.post(web, path + '/begin', json=self.description(originals)).status_code, 200)
            for index, data in enumerate(originals):
                self.assertEqual(self.part(web, f'{path}/{index}/0', data).status_code, 200)
            url = self.post(web, path + '/finish', json={'main_photo': 24}).json['location']
            card = web.get(url + '/card.json', base_url=self.origin, headers=self.headers).json['case']
            self.assertEqual(len(card['photo_sha256']), 24)
            self.assertEqual(card['main_photo'], 24)

    def test_thumbnails_revalidate_without_regeneration_and_require_authentication(self):
        store = Remote()
        original, = self.pictures(1)
        case = 'd' * 32
        path = '/uploads/' + case
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            self.assertEqual(self.post(web, path + '/begin', json=self.description([original])).status_code, 200)
            self.assertEqual(self.part(web, path + '/0/0', original).status_code, 200)
            location = self.post(web, path + '/finish', json={'main_photo': 1}).json['location']
            image = location + '/photo/1?thumbnail=1'
            with web.get(image, base_url=self.origin, headers=self.headers) as initial:
                self.assertEqual(initial.status_code, 200)
                self.assertEqual(initial.mimetype, 'image/jpeg')
                self.assertEqual(initial.headers['Cache-Control'], 'private, no-cache')
                etag = initial.headers['ETag']
            directory = Path(directory)
            cache, = (directory / case / '.thumbnails').glob('*.jpg')
            before = cache.stat().st_mtime_ns
            authenticated = self.headers | {'If-None-Match': etag}
            with web.get(image, base_url=self.origin, headers=authenticated) as reply:
                self.assertEqual(reply.status_code, 304)
                self.assertEqual(reply.headers['Cache-Control'], 'private, no-cache')
            with web.head(image, base_url=self.origin, headers=authenticated) as reply:
                self.assertEqual(reply.status_code, 304)
            with web.get(image, base_url=self.origin, headers={'If-None-Match': etag}) as reply:
                self.assertEqual(reply.status_code, 401)
                self.assertEqual(reply.headers['Cache-Control'], 'no-store')
            self.assertEqual(cache.stat().st_mtime_ns, before)

    def test_authoritative_photo_survives_local_part_cache_error(self):
        store = Remote()
        original, = self.pictures(1)
        case = 'e' * 32
        path = '/uploads/' + case
        with TemporaryDirectory() as directory:
            web = self.client(directory, store)
            self.assertEqual(self.post(web, path + '/begin', json=self.description([original])).status_code, 200)
            with patch('p107_upload.NamedTemporaryFile', side_effect=OSError):
                self.assertEqual(self.part(web, path + '/0/0', original).status_code, 200)
            location = self.post(web, path + '/finish', json={'main_photo': 1}).json['location']
            self.assertEqual(store.get(case + '-00-0.part', PART), original)
            self.assertFalse((Path(directory) / '.p107-parts').exists())
            with web.get(location + '/originals.zip', base_url=self.origin, headers=self.headers) as reply:
                with ZipFile(BytesIO(reply.get_data())) as package:
                    self.assertEqual(package.read('photos/01.png'), original)

    def test_verified_warm_hold_and_upload_retry_use_no_remote_photo_reads(self):
        from unittest.mock import patch

        store = Remote()
        case = 'a' * 32
        photo = self.pictures(1)[0]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            uploads = Uploads(root, store)
            uploads.restore()
            uploads.begin(case, self.description([photo])['files'])
            uploads.accept(case, 0, 0, photo, sha256(photo).hexdigest())
            with patch.object(store, 'get', wraps=store.get) as remote:
                uploads.accept(case, 0, 0, photo, sha256(photo).hexdigest())
                remote.assert_not_called()
            uploads.finish(case, 1)
            saved = (root / case / 'originals.zip').read_bytes()
            with patch.object(store, 'get', wraps=store.get) as remote:
                Uploads(root, store).restore()
                self.assertFalse(any(call.args[0].endswith('.part') for call in remote.call_args_list))
            (root / case / 'originals.zip').write_bytes(b'damaged')
            with patch.object(store, 'get', wraps=store.get) as remote:
                Uploads(root, store).restore()
                self.assertEqual(sum(call.args[0].endswith('.part') for call in remote.call_args_list), 1)
            self.assertEqual((root / case / 'originals.zip').read_bytes(), saved)

    def test_lazy_intake_loads_only_requested_photo_and_card(self):
        store = Remote()
        case = 'a' * 32
        photos = self.pictures(2)
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            uploads = Uploads(Path(first), store)
            uploads.restore()
            uploads.begin(case, self.description(photos)['files'])
            for index, photo in enumerate(photos):
                uploads.accept(case, index, 0, photo, sha256(photo).hexdigest())
            uploads.finish(case, 2)
            store.put(case, 'commercial.json', b'{"status":"REVIEW"}')
            restored = Uploads(Path(second), store, lazy=True)
            with patch.object(store, 'get', wraps=store.get) as reads:
                restored.restore()
                self.assertFalse(any(call.args[0].endswith(('.part', 'commercial.json')) for call in reads.call_args_list))
                client = create_app(restored.root, self.password, storage=store, render_origin=self.origin,
                                    uploads=restored).test_client()
                url = '/case/' + case
                with client.get(url + '/card.json', base_url=self.origin, headers=self.headers) as report:
                    self.assertEqual(report.json['commercial']['status'], 'REVIEW')
                self.assertFalse(any(call.args[0].endswith('.part') for call in reads.call_args_list))
                with client.get(url + '/photo/2?thumbnail=1', base_url=self.origin, headers=self.headers) as picture:
                    self.assertEqual(picture.status_code, 200)
                    etag = picture.headers['ETag']
                with client.get(url + '/photo/2?thumbnail=1', base_url=self.origin,
                                headers=self.headers | {'If-None-Match': etag}) as cached:
                    self.assertEqual(cached.status_code, 304)
                self.assertEqual([call.args[0] for call in reads.call_args_list if call.args[0].endswith('.part')],
                                 [f'{case}-01-0.part'])
                self.assertFalse((restored.root / case / 'originals.zip').exists())
                restored.ensure_archive(case)
                self.assertEqual(load(restored.root / case / 'case.json')['main_photo'], 2)

    def test_legacy_card_index_defers_archive_until_requested(self):
        from lotnexo_p105 import save_case

        store = Remote()
        with TemporaryDirectory() as old, TemporaryDirectory() as fresh:
            photo = self.pictures(1)[0]
            original = Path(old)
            case = save_case(original, 'LOT-710', [BytesIO(photo)], 1)
            archive = (original / case / 'originals.zip').read_bytes()
            store.put(case, 'originals.zip', archive)
            restored = Uploads(Path(fresh), store, lazy=True)
            with patch.object(store, 'get', wraps=store.get) as reads:
                restored.restore()
                reads.assert_not_called()
                client = create_app(restored.root, self.password, storage=store,
                                    render_origin=self.origin, uploads=restored).test_client()
                with client.get('/', base_url=self.origin, headers=self.headers) as index:
                    self.assertIn('Архівний HOLD', index.get_data(as_text=True))
                reads.assert_not_called()
                for _ in range(2):
                    with client.get('/case/' + case + '/originals.zip',
                                    base_url=self.origin, headers=self.headers) as backup:
                        self.assertEqual(backup.get_data(), archive)
                reads.assert_called_once()
