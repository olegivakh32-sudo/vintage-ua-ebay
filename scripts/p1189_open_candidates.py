"""Find additional CC0 catalogue photos without altering the counted cohort."""
from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.parse import urlencode, urlsplit

from PIL import Image
import requests

from museum_photo_evidence import ACCESSION, API, IMAGE_HOST, _read
from p110_photo_evidence import image_signature
from scripts.p1189_cohort import ARCHIVES, F50, files, photos_in

QUERIES = ('chair', 'clock', 'camera', 'teapot', 'radio', 'bicycle')


def picture_urls(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from picture_urls(child)
    elif isinstance(value, list):
        for child in value:
            yield from picture_urls(child)
    elif isinstance(value, str) and value.endswith('.jpg'):
        yield value


def additional():
    used_ids, used_hashes = set(), set()
    for stem, pins in (ARCHIVES | {'f50': F50}).items():
        archive, records = files(stem, pins)
        used_ids.update(row['reference_id'] for row in records)
        used_hashes.update(photos_in(archive).values())
        used_hashes.update(photo['sha256'] for row in records for photo in row.get('photos', ()))
    for query in QUERIES:
        try:
            records = json.loads(_read(API + '?' + urlencode({'q': query, 'has_image': 1, 'limit': 12}),
                                       2_000_000))['data']
        except (requests.RequestException, ValueError, KeyError) as error:
            yield {'query': query, 'status': 'UNAVAILABLE', 'reason': type(error).__name__}
            continue
        verified = []
        for row in records:
            object_id = f"CMA-{row.get('id')}"
            accession = row.get('accession_number') or ''
            if (row.get('share_license_status') != 'CC0' or not re.fullmatch(ACCESSION, accession)
                    or object_id in used_ids):
                continue
            urls = list(dict.fromkeys(picture_urls(row.get('alternate_images') or [])))
            main = (row.get('images', {}).get('web') or {}).get('url')
            candidates = [main, *urls[:4]]
            signatures, photos = [], []
            for url in candidates:
                if not isinstance(url, str):
                    continue
                parsed = urlsplit(url)
                if (parsed.scheme != 'https' or parsed.netloc != IMAGE_HOST or parsed.query or parsed.fragment
                        or not re.fullmatch('/' + re.escape(accession) + r'/[A-Za-z0-9._-]+_web\.jpg', parsed.path)):
                    continue
                try:
                    raw = _read(url, 5_000_000)
                    checksum = sha256(raw).hexdigest()
                    if checksum in used_hashes or checksum in {p['sha256'] for p in photos}:
                        continue
                    with Image.open(BytesIO(raw)) as image:
                        if min(image.size) < 512 or image.width * image.height > 16_000_000:
                            continue
                        signature = image_signature(image)
                        if any((signature ^ previous).bit_count() < 6 for previous in signatures):
                            continue
                        photos.append({'url': url, 'sha256': checksum, 'size': list(image.size)})
                        signatures.append(signature)
                except (OSError, requests.RequestException, ValueError):
                    continue
                if len(photos) >= 2:
                    break
            if len(photos) == 2:
                used_ids.add(object_id)
                used_hashes.update(photo['sha256'] for photo in photos)
                verified.append({'reference_id': object_id, 'title': row['title'], 'licence': 'CC0',
                                 'source': f'https://www.clevelandart.org/art/{accession}', 'photos': photos})
                break
        yield {'query': query, 'status': 'CANDIDATES' if verified else 'NO_MULTIVIEW_CANDIDATE', 'records': verified}


if __name__ == '__main__':
    for result in additional():
        print('::notice title=P118.9 additional catalogue source::' +
              json.dumps(result, ensure_ascii=True, separators=(',', ':')).replace('%', '%25'), flush=True)
