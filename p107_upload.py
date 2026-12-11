"""Resumable owner-only photo intake for the P107 test server."""

from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import re
from shutil import rmtree
from tempfile import NamedTemporaryFile
from threading import Lock, RLock
from zipfile import ZipFile

from flask import abort, jsonify, request, send_file, url_for
from PIL import Image, ImageOps

from lotnexo_p105 import load, save_case
from mobile_photos import PHOTO_DECODE_LOCK
from owner_photo_trial import FILE_LIMIT, MAX_FRAMES
from s1_acceptance import durable_report
from p106_storage import ARCHIVE_LIMIT, CASE_ID, CASE_LIMIT, STATE_FILES, STATE_LIMIT, StorageUnavailable, TestStorage

PART = 2 * 1024 * 1024
TOTAL = 256 * 1024 * 1024
HASH = re.compile(r'[0-9a-f]{64}')
MEMBER = re.compile(r'[0-9a-f]{32}-(?:draft\.json|final\.json|[0-9]{2}-[0-9]\.part)')


class UploadStorage(TestStorage):
    def objects(self):
        names = set()
        last = ''
        for offset in range(0, getattr(self, 'object_limit', 1500) + 500, 500):
            with self._request('POST', 'object/list/' + self.bucket,
                               json={'prefix': '', 'limit': 500, 'offset': offset,
                                     'sortBy': {'column': 'name', 'order': 'asc'}}) as response:
                rows = response.json()
            for row in rows:
                name = row['name']
                case, sep, member = name.partition('-')
                if name <= last or len(names) >= getattr(self, 'object_limit', 1500) or not (MEMBER.fullmatch(name) or
                        (sep and CASE_ID.fullmatch(case) and member in {'originals.zip', *STATE_FILES})):
                    raise StorageUnavailable('P107_UNEXPECTED_OBJECT')
                names.add(name)
                last = name
            if len(rows) < 500:
                return names
        raise StorageUnavailable('P107_OBJECT_LIMIT')

    def save_member(self, name, data):
        if not MEMBER.fullmatch(name) or not 0 < len(data) <= (PART if name.endswith('.part') else STATE_LIMIT):
            raise ValueError('Некоректна частина завантаження.')
        try:
            with self._request('POST', f'object/{self.bucket}/{name}', data=data,
                               headers={'Content-Type': 'application/octet-stream' if name.endswith('.part')
                                        else 'application/json', 'x-upsert': 'false'}):
                self.record_traffic('write', name, len(data))
        except StorageUnavailable:
            # A connection may have dropped after Supabase committed the object.
            if self.get(name, len(data)) != data:
                raise StorageUnavailable('P107_OBJECT_MISMATCH') from None

    def discard(self, names):
        with self._request('DELETE', 'object/' + self.bucket, json={'prefixes': sorted(names)}):
            pass


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def manifest(rows, max_frames=MAX_FRAMES):
    if not isinstance(rows, list) or not 1 <= len(rows) <= max_frames:
        raise ValueError(f'Виберіть від 1 до {max_frames} фотографій.')
    for row in rows:
        if (not isinstance(row, dict) or not {'size', 'sha256'} <= set(row)
                or set(row) - ({'size', 'sha256', 'hint'} if max_frames > MAX_FRAMES else {'size', 'sha256'})
                or row.get('hint') not in (None, 'ruler', 'scale', 'markings', 'defect', 'service')
                or type(row['size']) is not int or not 0 < row['size'] <= FILE_LIMIT
                or not isinstance(row['sha256'], str) or not HASH.fullmatch(row['sha256'])):
            raise ValueError('Кожне фото має бути до 10 МіБ і мати контрольну суму.')
    if max_frames == MAX_FRAMES and len({row['sha256'] for row in rows}) != len(rows):
        raise ValueError('Приберіть дублікати фотографій.')
    return rows


class Uploads:
    def __init__(self, root, store, *, max_frames=MAX_FRAMES, lazy=False, case_limit=None):
        self.root = root
        self.max_frames = max_frames
        self.store = store
        self.drafts = {}
        self.completed = {}
        self.names = set()
        self.lazy = lazy
        self.case_limit = CASE_LIMIT if case_limit is None else case_limit
        self.legacy = {}
        self.legacy_loaded = set()
        self.loaded_state = set()
        self.cache_lock = RLock()

    def restore(self):
        self.names = self.store.objects()
        drafts = {name[:32] for name in self.names if name.endswith('-draft.json')}
        new = {name[:32] for name in self.names if name.endswith('-final.json')}
        stage_ids = {name[:32] for name in self.names if MEMBER.fullmatch(name)}
        if not new <= drafts or not stage_ids <= drafts or len(drafts - new) > 1:
            raise StorageUnavailable('P107_INCOMPLETE_STORAGE')
        legacy_ids = {name[:32] for name in self.names if name.endswith('-originals.zip')} - new
        if legacy_ids & drafts:
            raise StorageUnavailable('P107_INCOMPLETE_STORAGE')
        if any(path.parent.name not in new | legacy_ids for path in self.root.glob('*/case.json')):
            raise StorageUnavailable('P107_CACHE_SCOPE_MISMATCH')
        legacy = {name for name in self.names if not MEMBER.fullmatch(name) and name[:32] not in new}
        if len(drafts) + len(legacy_ids) > self.case_limit:
            raise StorageUnavailable('P107_CASE_LIMIT')
        if self.lazy:
            if any(name[:32] not in legacy_ids for name in legacy):
                raise StorageUnavailable('P107_INCOMPLETE_STORAGE')
            self.legacy = {case: set() for case in legacy_ids}
            for name in legacy:
                self.legacy[name[:32]].add(name)
        else:
            self.store.restore(self.root, legacy)
        for case in sorted(drafts):
            draft = json.loads(self.store.get(f'{case}-draft.json', STATE_LIMIT))
            manifest(draft['files'], self.max_frames)
            self.drafts[case] = draft
        if self.used() > TOTAL:
            raise StorageUnavailable('P107_QUOTA_LIMIT')
        for case in sorted(new):
            final = json.loads(self.store.get(f'{case}-final.json', STATE_LIMIT))
            self.completed[case] = final
            if not self.lazy:
                self.ensure_archive(case)
                self.load_state(case)
                continue
            draft = self.drafts[case]
            hashes = [row['sha256'] for row in draft['files']]
            if (type(final['main_photo']) is not int or not 1 <= final['main_photo'] <= len(hashes)
                    or not HASH.fullmatch(final['archive_sha256'])):
                raise StorageUnavailable('P107_RESTORE_HASH_MISMATCH')
            directory = self.root / case
            directory.mkdir(mode=0o700, exist_ok=True)
            durable_report(directory / 'case.json', {
                'id': case, 'lot': draft['lot'], 'archive_sha256': final['archive_sha256'],
                'photo_sha256': hashes, 'main_photo': final['main_photo'],
                'photo_order': list(range(1, len(hashes) + 1)),
            })

    def ensure_legacy(self, case):
        if case in self.legacy:
            with self.cache_lock:
                if case not in self.legacy_loaded:
                    self.store.restore(self.root, self.legacy[case])
                    self.legacy_loaded.add(case)

    def load_state(self, case):
        if case not in self.completed:
            return
        with self.cache_lock:
            if case in self.loaded_state:
                return
            for member in STATE_FILES:
                name = f'{case}-{member}'
                if name in self.names:
                    durable_report(self.root / case / member, json.loads(self.store.get(name, STATE_LIMIT)))
            self.loaded_state.add(case)

    def ensure_archive(self, case):
        final = self.completed.get(case)
        if final is None:
            return
        with self.cache_lock:
            archive = self.root / case / 'originals.zip'
            if not archive.is_file() or not self.cached_hold_matches(case, final):
                self.assemble(case, final['main_photo'], expected=final['archive_sha256'])
                if self.lazy:
                    self.clear_parts(case)

    def photo_bytes(self, directory, index):
        with self.cache_lock:
            if (directory / 'originals.zip').is_file():
                with ZipFile(directory / 'originals.zip') as archive:
                    name = json.loads(archive.read('lot.json'))['photos'][index - 1]
                    return archive.read(name)
            return self.read_photo(directory.name, index - 1, self.drafts[directory.name]['files'][index - 1])

    def cached_hold_matches(self, case, final):
        directory = self.root / case
        try:
            card = load(directory / 'case.json')
            draft = self.drafts[case]
            if (card['id'] != case or card['lot'] != draft['lot']
                    or card['main_photo'] != final['main_photo']
                    or card['archive_sha256'] != final['archive_sha256']
                    or card['photo_sha256'] != [row['sha256'] for row in draft['files']]):
                return False
            with (directory / 'originals.zip').open('rb') as stream:
                return file_digest(stream, 'sha256').hexdigest() == final['archive_sha256']
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def used(self):
        legacy = (len(self.legacy.keys() - self.legacy_loaded) * ARCHIVE_LIMIT
                  + sum(path.stat().st_size for path in self.root.glob('*/originals.zip')
                     if path.parent.name not in self.drafts and
                     (path.parent.name not in self.legacy or path.parent.name in self.legacy_loaded)))
        return (legacy + sum(row['size'] for draft in self.drafts.values() for row in draft['files'])
                + (len(self.drafts) + len(list(self.root.glob('*/case.json')))) * 1024 * 1024)

    def status(self, case):
        if case in self.completed:
            return {'lot': self.drafts[case]['lot'], 'location': url_for('display', case_id=case)}
        draft = self.drafts[case]
        return {'lot': draft['lot'], 'files': draft['files'], 'parts': [
            [part for part in range((row['size'] + PART - 1) // PART) if self.key(case, i, part) in self.names]
            for i, row in enumerate(draft['files'])]}

    @staticmethod
    def key(case, index, part):
        return f'{case}-{index:02d}-{part}.part'

    def begin(self, case, rows):
        rows = manifest(rows, self.max_frames)
        if case in self.drafts:
            saved = self.drafts[case]['files']
            if [(row['sha256'], row['size']) for row in saved] != [(row['sha256'], row['size']) for row in rows]:
                raise ValueError('Виберіть ті самі фотографії в початковому порядку.')
            return
        remote_drafts = {name[:32] for name in self.store.objects() if name.endswith('-draft.json')}
        if remote_drafts - self.drafts.keys():
            raise StorageUnavailable('P107_RESTART_REQUIRED')
        if self.drafts.keys() - self.completed.keys():
            raise ValueError('Спочатку відновіть або скасуйте попереднє завантаження.')
        for legacy in self.legacy:
            self.ensure_legacy(legacy)
        cards = [load(path) for path in self.root.glob('*/case.json')]
        if len(cards) >= self.case_limit or self.used() + sum(row['size'] for row in rows) + 2 * 1024**2 > TOTAL:
            raise ValueError('Досягнуто ліміту приватного тестового сховища.')
        number = max((int(card['lot'][4:]) for card in cards), default=0) + 1
        if number > 99999999:
            raise ValueError('Діапазон номерів лотів вичерпано.')
        draft = {'lot': f'LOT-{number:03d}', 'files': rows}
        name = f'{case}-draft.json'
        self.store.save_member(name, encode(draft))
        self.names.add(name)
        self.drafts[case] = draft

    def accept(self, case, index, part, raw, digest):
        if case in self.completed:
            raise ValueError('Лот уже збережено.')
        rows = self.drafts[case]['files']
        if (index >= len(rows) or not 0 <= part < 5
                or len(raw) != min(PART, rows[index]['size'] - part * PART)
                or not raw or sha256(raw).hexdigest() != digest):
            raise ValueError('Частина фото пошкоджена або має неправильний розмір.')
        name = self.key(case, index, part)
        cached = self.root / '.p107-parts' / name
        if name in self.names:
            if cached.is_file() and cached.read_bytes() == raw:
                return
            if self.store.get(name, PART) != raw:
                raise ValueError('Цю частину вже збережено з іншою контрольною сумою.')
        else:
            self.store.save_member(name, raw)
            self.names.add(name)
        self.cache_part(name, raw)

    def cache_part(self, name, raw):
        cache = self.root / '.p107-parts'
        try:
            cache.mkdir(exist_ok=True, mode=0o700)
            with NamedTemporaryFile(dir=cache, delete=False) as stream:
                pending = Path(stream.name)
                try:
                    stream.write(raw)
                    stream.close()
                    pending.replace(cache / name)
                finally:
                    pending.unlink(missing_ok=True)
        except OSError:
            # The canonical part is already durable in Supabase.
            pass

    def read_photo(self, case, index, row):
        digest = sha256()
        output = bytearray()
        to_cache = []
        for part in range((row['size'] + PART - 1) // PART):
            name = self.key(case, index, part)
            if name not in self.names:
                raise ValueError('Деякі частини ще не завантажено.')
            cached = self.root / '.p107-parts' / name
            from_cache = cached.is_file()
            expected = min(PART, row['size'] - part * PART)
            data = cached.read_bytes() if from_cache else self.store.get(name, expected)
            if len(data) != expected:
                raise ValueError('Розмір збереженої частини не збігається.')
            if self.lazy and not from_cache:
                to_cache.append((name, len(output), len(data)))
            digest.update(data)
            output.extend(data)
        if digest.hexdigest() != row['sha256']:
            raise ValueError('Контрольна сума фото не збігається. Скасуйте й виберіть оригінали знову.')
        for name, offset, length in to_cache:
            self.cache_part(name, bytes(output[offset:offset + length]))
        return bytes(output)

    def assemble(self, case, main, *, expected=None):
        draft = self.drafts[case]
        files = [UploadPhoto(self, case, index, row) for index, row in enumerate(draft['files'])]
        from tempfile import TemporaryDirectory

        destination = self.root / case
        if not destination.exists() and expected is None:
            save_case(self.root, draft['lot'], files, main, case_id=case, preserve_order=True,
                      max_frames=self.max_frames, allow_duplicates=self.max_frames > MAX_FRAMES)
            return
        with TemporaryDirectory(dir=self.root, prefix='.p107-rebuild-') as work:
            staging = Path(work)
            save_case(staging, draft['lot'], files, main, case_id=case, preserve_order=True,
                      max_frames=self.max_frames, allow_duplicates=self.max_frames > MAX_FRAMES)
            if expected and load(staging / case / 'case.json')['archive_sha256'] != expected:
                raise StorageUnavailable('P107_RESTORE_HASH_MISMATCH')
            destination.mkdir(mode=0o700, exist_ok=True)
            for member in ('originals.zip', 'case.json'):
                (staging / case / member).replace(destination / member)

    def finish(self, case, main):
        if case in self.completed:
            self.clear_parts(case)
            return
        if type(main) is not int or not 1 <= main <= len(self.drafts[case]['files']):
            raise ValueError('Виберіть головне фото.')
        name = f'{case}-final.json'
        remote = self.store.objects()
        committed = json.loads(self.store.get(name, STATE_LIMIT)) if name in remote else None
        self.assemble(case, committed['main_photo'] if committed else main)
        try:
            final = {'main_photo': main, 'archive_sha256': load(self.root / case / 'case.json')['archive_sha256']}
            if committed:
                if final['archive_sha256'] != committed['archive_sha256']:
                    raise StorageUnavailable('P107_RESTORE_HASH_MISMATCH')
                final = committed
            else:
                self.store.save_member(name, encode(final))
        except StorageUnavailable:
            rmtree(self.root / case)
            raise
        self.names.add(name)
        self.completed[case] = final
        self.clear_parts(case)

    def clear_parts(self, case):
        # Supabase parts are the authoritative content of a finalized HOLD.
        cache = self.root / '.p107-parts'
        for path in cache.glob(case + '-*.part'):
            path.unlink(missing_ok=True)
        if cache.is_dir() and not any(cache.iterdir()):
            cache.rmdir()

    def cancel(self, case):
        if case in self.completed:
            raise ValueError('Збережений лот захищено від видалення.')
        prefix = {name for name in self.store.objects() if name.startswith(case + '-')}
        if f'{case}-final.json' in prefix:
            raise ValueError('Лот уже збережено. Оновіть сторінку.')
        # Delete staging parts before the draft so a failure remains recoverable.
        parts = {name for name in prefix if name.endswith('.part')}
        for names in (parts, {f'{case}-draft.json'}):
            if names:
                self.store.discard(names)
                if names & self.store.objects():
                    raise StorageUnavailable('P107_CANCEL_INCOMPLETE')
                self.names.difference_update(names)
        del self.drafts[case]
        self.clear_parts(case)



class UploadPhoto:
    """Read one verified original directly into save_case, without a scratch file."""
    def __init__(self, uploads, case, index, row):
        self.uploads = uploads
        self.case = case
        self.index = index
        self.row = row

    def read(self, limit):
        if self.row['size'] > limit:
            raise ValueError('Оригінал перевищує ліміт розміру.')
        return self.uploads.read_photo(self.case, self.index, self.row)


_thumbnail_lock = Lock()


def build_thumbnail(directory, index, expected, target, read_photo=None):
    if target.is_file():
        return
    if read_photo is None:
        with ZipFile(directory / 'originals.zip') as archive:
            name = json.loads(archive.read('lot.json'))['photos'][index - 1]
            raw = archive.read(name)
    else:
        raw = read_photo(directory, index)
    if sha256(raw).hexdigest() != expected:
        abort(409, 'Контрольна сума оригіналу не збігається.')
    cache = target.parent
    cache.mkdir(mode=0o700, exist_ok=True)
    with NamedTemporaryFile(dir=cache, delete=False) as stream:
        pending = Path(stream.name)
        try:
            with PHOTO_DECODE_LOCK, Image.open(BytesIO(raw)) as original:
                original.draft('RGB', (480, 480))
                with ImageOps.exif_transpose(original) as image:
                    image.thumbnail((360, 360))
                    image.convert('RGB').save(stream, 'JPEG', quality=82)
            stream.close()
            pending.replace(target)
        finally:
            pending.unlink(missing_ok=True)


def thumbnail_response(directory, index, read_photo=None):
    case = load(directory / 'case.json')
    if not 1 <= index <= len(case['photo_sha256']):
        abort(404)
    etag = 'thumbnail-v1-' + case['photo_sha256'][index - 1]
    if request.if_none_match.contains_weak(etag):
        response = send_file(BytesIO(), mimetype='image/jpeg', conditional=False, etag=etag)
        response.status_code = 304
        response.headers['Cache-Control'] = 'private, no-cache'
        return response
    cache = directory / '.thumbnails'
    target = cache / f'{index:02d}-{etag}.jpg'
    if not target.is_file():
        with _thumbnail_lock:
            build_thumbnail(directory, index, case['photo_sha256'][index - 1], target, read_photo)
    response = send_file(target, mimetype='image/jpeg', conditional=True, etag=etag)
    response.headers['Cache-Control'] = 'private, no-cache'
    return response


def register_uploads(app, uploads):
    upload_lock = Lock()

    def operation(fn):
        from functools import wraps

        @wraps(fn)
        def route(case=None, **kwargs):
            if case is not None and not CASE_ID.fullmatch(case):
                return jsonify(error='Завантаження не знайдено.'), 404
            try:
                with upload_lock:
                    return fn(case, **kwargs)
            except KeyError:
                return jsonify(error='Завантаження не знайдено.'), 404
            except AttributeError:
                return jsonify(error='Некоректні параметри завантаження.'), 400
            except ValueError as error:
                return jsonify(error=str(error)), 400
            except (OSError, Image.DecompressionBombError):
                return jsonify(error='Не вдалося прочитати оригінал. Перевірте формат фото.'), 400
            except StorageUnavailable:
                return jsonify(error='Сховище не підтвердило запис. Спробуйте продовжити завантаження.'), 503

        return route

    @app.get('/assets/p107-upload.js')
    def p107_script():
        return send_file(Path(__file__).with_name('p107_upload.js'), mimetype='application/javascript')

    @app.get('/uploads/active')
    @operation
    def active(_case):
        case = next(iter(uploads.drafts.keys() - uploads.completed.keys()), None)
        return jsonify(id=case, chunk=PART)

    @app.post('/uploads/<case>/begin')
    @operation
    def begin(case):
        uploads.begin(case, (request.get_json(silent=True) or {}).get('files'))
        return jsonify(uploads.status(case))

    @app.post('/uploads/<case>/<int:index>/<int:part>')
    @operation
    def part(case, index, part):
        if request.content_length is None or request.content_length > PART:
            return jsonify(error='Частина фото перевищує 2 МіБ.'), 413
        uploads.accept(case, index, part, request.get_data(), request.headers.get('X-Part-SHA256'))
        return jsonify(saved=True)

    @app.post('/uploads/<case>/finish')
    @operation
    def finish(case):
        uploads.finish(case, (request.get_json(silent=True) or {}).get('main_photo'))
        return jsonify(uploads.status(case))

    @app.post('/uploads/<case>/cancel')
    @operation
    def cancel(case):
        uploads.cancel(case)
        return jsonify(cancelled=True)
