"""Bounded offline photo triage and input adapter for the protected analysis worker."""

from functools import lru_cache
from hashlib import file_digest, sha256
from io import BytesIO
from tempfile import TemporaryFile
import json
from pathlib import Path
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from flask import send_file
from PIL import Image, ImageOps

from lotnexo_p105 import load
from mobile_photos import PHOTO_DECODE_LOCK, duplicate_photo_indices, image_sharpness, measurement_hint
from owner_photo_trial import MAX_FRAMES
from photo_assessment import composition_and_tone
from product_codes import read_retail_codes

INTAKE_LIMIT = 48
TECHNICAL = ('ruler', 'scale', 'display', 'markings', 'defect', 'service')


class PhotoAnalysis:
    def __init__(self, uploads):
        self.uploads = uploads
        self._review = lru_cache(maxsize=8)(self._inspect)

    def __call__(self, directory):
        case = load(directory / 'case.json')
        return self._review(directory, case['archive_sha256'])

    def _inspect(self, directory, digest):
        from p110_photo_evidence import illuminated_display

        case = load(directory / 'case.json')
        draft = self.uploads.drafts.get(directory.name, {})
        hints = [row.get('hint') for row in draft.get('files', [])] or [None] * len(case['photo_sha256'])
        duplicate = duplicate_photo_indices(dict(enumerate(case['photo_sha256'], 1)))
        role_hints = {}
        for index, hint in enumerate(hints, 1):
            if hint:
                role_hints.setdefault(duplicate.get(index, index), hint)
        rows = []
        with ZipFile(directory / 'originals.zip') as package:
            names = json.loads(package.read('lot.json'))['photos']
            for index, name in enumerate(names, 1):
                if index in duplicate:
                    continue
                with PHOTO_DECODE_LOCK, Image.open(BytesIO(package.read(name))) as original:
                    original.draft('RGB', (768, 768))
                    original.thumbnail((768, 768), Image.Resampling.LANCZOS)
                    with ImageOps.exif_transpose(original) as image:
                        sharpness = image_sharpness(image)
                        visual = composition_and_tone(image, sharpness)
                        measurement = 'display' if illuminated_display(image) else measurement_hint(image, '', fine_graduations=True)
                        role = role_hints.get(index) or measurement
                        if not role and read_retail_codes(image):
                            role = 'markings'
                overview = visual['kind'] in {'GENERAL_VIEW', 'GROUP_VIEW'} and sharpness >= .065
                rows.append({'index': index, 'role': role, 'overview': overview, 'score': visual['score']})
        ranked = sorted(rows, key=lambda row: (-row['score'], row['index']))
        eligible = [row['index'] for row in ranked if row['overview'] and not row['role']]
        listed = eligible[:MAX_FRAMES]
        technical = [row['index'] for row in rows if row['role']]
        unknown = [row['index'] for row in rows if not row['role'] and not row['overview']]
        main = duplicate.get(case['main_photo'], case['main_photo'])
        if main in technical:
            main = (listed or unknown or [main])[0]
        chosen = [main]
        # Give each different evidence category a slot before filling remaining capacity.
        for role in TECHNICAL:
            best = next((row['index'] for row in ranked if row['role'] == role), None)
            if best is not None and best not in chosen:
                chosen.append(best)
        chosen.extend(index for index in listed[:8] if index not in chosen)
        chosen.extend(index for index in technical if index not in chosen)
        chosen.extend(row['index'] for row in ranked if row['index'] not in chosen)
        return {'hold_archive_sha256': digest, 'listing': listed, 'listing_eligible': eligible, 'technical': technical, 'review': unknown,
                'duplicates': list(duplicate), 'worker': chosen[:MAX_FRAMES],
                'omitted_from_worker': sorted(set(range(1, len(names) + 1)) - set(chosen[:MAX_FRAMES])),
                'roles': {row['index']: row['role'] for row in rows if row['role']}}

    def export(self, directory, target):
        plan = self(directory)
        selected = plan['worker']
        with ZipFile(directory / 'originals.zip') as source, ZipFile(target, 'w', compression=ZIP_STORED) as result:
            metadata = json.loads(source.read('lot.json'))
            source_names = metadata['photos']
            names, originals = [], []
            for slot, index in enumerate(selected, 1):
                name = source_names[index - 1]
                output = f'photos/{slot:02d}.{name.rsplit(".", 1)[1]}'
                raw = source.read(name)
                digest = sha256(raw).hexdigest()
                if digest != metadata['originals'][index - 1]['sha256']:
                    raise ValueError('Контрольна сума оригіналу не збігається.')
                result.writestr(ZipInfo(output), raw)
                names.append(output)
                originals.append({'photo': slot, 'sha256': digest})
            result.writestr(ZipInfo('lot.json'), json.dumps({
                'lot': metadata['lot'], 'photos': names, 'originals': originals,
            }))
        target.seek(0)
        archive_sha = file_digest(target, 'sha256').hexdigest()
        target.seek(0)
        return {'lot': metadata['lot'], 'archive_sha256': archive_sha,
                'photo_sha256': [row['sha256'] for row in originals]}


def ebay_photo_order(plan, case):
    main = case['main_photo']
    blocked = set(plan['technical']) | set(plan['duplicates'])
    if main in blocked:
        return []
    eligible = set(plan['listing_eligible'])
    # An explicit cover can resolve a composition review, never a technical role.
    return [main, *(index for index in case['photo_order']
                    if index in eligible and index != main)][:MAX_FRAMES]


def ebay_search_image(directory, case, plan):
    """Derive one bounded, metadata-free cover image for an explicitly requested eBay search."""
    from hashlib import file_digest
    from PIL import ImageOps

    order = ebay_photo_order(plan, case)
    if not order:
        raise ValueError('No eligible cover image')
    index = order[0] - 1
    with (directory / 'originals.zip').open('rb') as source:
        if file_digest(source, 'sha256').hexdigest() != case['archive_sha256']:
            raise ValueError('HOLD digest mismatch')
        source.seek(0)
        with ZipFile(source) as archive:
            names = json.loads(archive.read('lot.json'))['photos']
            raw = archive.read(names[index])
    if sha256(raw).hexdigest() != case['photo_sha256'][index]:
        raise ValueError('Cover digest mismatch')
    with Image.open(BytesIO(raw)) as original, BytesIO() as output:
        original.draft('RGB', (1280, 1280))
        with ImageOps.exif_transpose(original) as image:
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            image.convert('RGB').save(output, 'JPEG', quality=85)
        data = output.getvalue()
    if len(data) > 512 * 1024:
        raise ValueError('Search image too large')
    return data


def write_ebay_photos(directory, case, ordered, target):
    with ZipFile(directory / 'originals.zip') as source, ZipFile(target, 'w', compression=ZIP_STORED) as result:
        names = json.loads(source.read('lot.json'))['photos']
        photos = []
        for slot, index in enumerate(ordered, 1):
            name = names[index - 1]
            raw = source.read(name)
            digest = sha256(raw).hexdigest()
            if digest != case['photo_sha256'][index - 1]:
                raise ValueError('Контрольна сума оригіналу не збігається.')
            output = f'photos/{slot:02d}.{name.rsplit(".", 1)[1]}'
            result.writestr(output, raw)
            photos.append({'file': output, 'original_photo': index, 'sha256': digest})
        result.writestr('manifest.json', json.dumps({'lot': case['lot'], 'main_photo': ordered[0], 'photos': photos}))
    target.seek(0)


def register_analysis(app, analysis, get_case, read_case):
    @app.get('/case/<case_id>/ebay-photos.zip')
    def ebay_photos(case_id):
        directory = get_case(case_id)
        case = read_case(directory)
        ordered = ebay_photo_order(analysis(directory), case)
        if not ordered:
            return 'Виберіть головне фото без технічних деталей і дублікатів.', 409
        output = TemporaryFile()
        try:
            write_ebay_photos(directory, case, ordered, output)
            return send_file(output, mimetype='application/zip', as_attachment=True,
                             download_name=case['lot'] + '-ebay-photos.zip')
        except (OSError, ValueError, KeyError, IndexError, BadZipFile):
            output.close()
            return 'Не вдалося перевірити цілісність фотографій.', 409

    @app.get('/case/<case_id>/analysis.zip')
    def analysis_archive(case_id):
        directory = get_case(case_id)
        output = TemporaryFile()
        try:
            analysis.export(directory, output)
        except BaseException:
            output.close()
            raise
        return send_file(output, mimetype='application/zip', as_attachment=True,
                         download_name=f"{load(directory / 'case.json')['lot']}-analysis.zip")
