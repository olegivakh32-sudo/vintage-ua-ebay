"""Collect licensed, explicitly different views of catalogue models for a free count."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zipfile import ZipFile, ZipInfo

from PIL import Image
import requests

from owner_photo_trial import verified_inputs
from p1188_photo_quality import choose, VisionQualityReview

MODELS = (
    ('Canon EOS 600D', 'camera'), ('Canon EOS 5D Mark II', 'camera'),
    ('Nikon D7000', 'camera'), ('Olympus OM-D E-M5', 'camera'),
    ('iPhone 12', 'phone'), ('IPhone 4', 'phone'), ('Nokia 3310', 'phone'),
    ('Samsung Galaxy S III', 'phone'), ('Google Pixel 2', 'phone'),
    ('Nintendo Switch', 'game console'), ('Nintendo DS Lite', 'game console'),
    ('Game Boy Advance SP', 'game console'), ('PlayStation Vita', 'game console'),
    ('Nintendo Wii', 'game console'), ('Sega Dreamcast', 'game console'),
    ('Raspberry Pi 4 Model B', 'single-board computer'), ('Raspberry Pi 3 Model B', 'single-board computer'),
    ('Arduino Uno', 'microcontroller board'), ('HP-12C', 'calculator'), ('TI-83 Plus', 'calculator'),
    ('Apple Magic Mouse', 'mouse'), ('Xbox 360 controllers', 'game controller'),
    ('ThinkPad X220', 'laptop'), ('PowerBook G4', 'laptop'), ('MacBook Air', 'laptop'),
    ('LEGO Mindstorms NXT', 'robotics kit'), ('Bosch IXO', 'cordless screwdriver'),
    ('Sony WH-1000XM4', 'headphones'), ('iPod Classic', 'portable media player'),
)
ANGLES = (
    ('front', r'front|face|avant|frontal|vorderseite'),
    ('back', r'back|rear|arrière|rückseite|underside|bottom'),
    ('side', r'side|profile|côté|seitlich|right|left'),
    ('top', r'top|above|oben'),
)
API = 'https://commons.wikimedia.org/w/api.php'
USER_AGENT = 'LOTNEXO/1.0 benchmark (github.com/olegivakh32-sudo/vintage-ua-ebay)'
LIMIT = 7_000_000


def get(url, *, params=None, maximum=LIMIT):
    target = urlsplit(url)
    if target.scheme != 'https' or target.hostname not in {'commons.wikimedia.org', 'upload.wikimedia.org'}:
        raise ValueError('Unapproved source')
    with requests.get(url, params=params, stream=True, timeout=(5, 15), allow_redirects=False,
                      headers={'User-Agent': USER_AGENT}) as response:
        if response.status_code != 200:
            raise ValueError(f'HTTP {response.status_code}')
        parts = bytearray()
        for chunk in response.iter_content(262144):
            parts.extend(chunk)
            if len(parts) > maximum:
                raise ValueError('Source exceeds byte limit')
    return bytes(parts)


def view(name):
    found = [label for label, pattern in ANGLES
             if re.search(r'(?<![a-z])(?:' + pattern + r')(?![a-z])', name, re.I)]
    return found[0] if len(found) == 1 else None


def collect(category, kind):
    try:
        data = json.loads(get(API, params={
            'action': 'query', 'generator': 'categorymembers', 'gcmtitle': 'Category:' + category,
            'gcmtype': 'file', 'gcmlimit': 50, 'prop': 'imageinfo', 'iiprop': 'url|size|mime|extmetadata',
            'iiextmetadatafilter': 'LicenseShortName|LicenseUrl|Artist', 'format': 'json',
        }, maximum=4_000_000))
        pages = list(data.get('query', {}).get('pages', {}).values())
        candidates = {}
        for page in sorted(pages, key=lambda value: value['title']):
            name = page['title']
            angle = view(name)
            info = (page.get('imageinfo') or [{}])[0]
            meta = info.get('extmetadata', {})
            license_name = (meta.get('LicenseShortName') or {}).get('value', '')
            if (not angle or info.get('mime') != 'image/jpeg'
                    or min(info.get('width', 0), info.get('height', 0)) < 512
                    or not 0 < info.get('size', 0) <= LIMIT
                    or not re.fullmatch(r'CC0|Public domain|CC BY(?:-SA)? [\d.]+', license_name, re.I)):
                continue
            # Category names with a family but no exact retail model remain type-only references.
            detail = {'view': angle, 'file': name, 'license': license_name, 'source': info['descriptionurl'],
                      'asset': info['url'], 'license_url': (meta.get('LicenseUrl') or {}).get('value'),
                      'creator': re.sub(r'<[^>]+>', '', (meta.get('Artist') or {}).get('value', ''))[:180]}
            candidates.setdefault(angle, []).append(detail)
        if len(candidates) < 2:
            return {'category': category, 'result': 'INSUFFICIENT_LICENCED_VIEWS', 'views': sorted(candidates)}, []
        photos = []
        for angle in ('front', 'back', 'side', 'top'):
            for item in candidates.get(angle, [])[:2]:
                raw = get(item['asset'])
                with Image.open(BytesIO(raw)) as image:
                    image.verify()
                photos.append((raw, item | {'sha256': sha256(raw).hexdigest()}))
                break
            if len(photos) == 3:
                break
        return {'category': category, 'type': kind, 'result': 'CANDIDATE', 'photos': [
            item for _, item in photos]}, photos
    except (ValueError, OSError, requests.RequestException, KeyError) as exc:
        return {'category': category, 'result': 'SOURCE_FAILED', 'reason': str(exc)[:110]}, []


def build(output):
    output.mkdir(mode=0o700)
    audit, selected, sources = [], [], set()
    with ThreadPoolExecutor(max_workers=3) as executor:
        matches = executor.map(lambda item: collect(*item), MODELS)
        for metadata, frames in matches:
            audit.append(metadata)
            if not frames or len(selected) == 10:
                continue
            if any(item['sha256'] in sources for _, item in frames):
                metadata['result'] = 'DUPLICATE_SOURCE'
                continue
            label = f'MV-{801 + len(selected)}'
            case = output / label
            case.mkdir(exist_ok=True)
            path = case / 'originals.zip'
            names = [f'photos/{i:02}.jpg' for i in range(1, len(frames) + 1)]
            with ZipFile(path, 'w') as archive:
                for (raw, _), name in zip(frames, names):
                    archive.writestr(ZipInfo(name), raw)
                archive.writestr(ZipInfo('lot.json'), json.dumps({'lot': 'LOT-' + label.split('-')[1],
                     'photos': names, 'originals': [{'photo': i, 'sha256': item['sha256']}
                        for i, (_, item) in enumerate(frames, 1)]}))
            seal = verified_inputs(path)[0]
            try:
                quality = choose(path, seal, {}, range(1, len(frames) + 1))
            except VisionQualityReview:
                metadata['result'] = 'PHOTO_QUALITY_REVIEW'
                continue
            sources.update(item['sha256'] for _, item in frames)
            metadata.update(lot=label, result='ACCEPTED', quality=quality, seal=seal)
            selected.append(metadata)
    for name, record in [('audit', audit), ('cohort', selected)]:
        (output / (name + '.json')).write_text(json.dumps(record, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    build(args.output)
