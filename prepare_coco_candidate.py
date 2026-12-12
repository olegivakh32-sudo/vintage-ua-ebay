"""Build a photo-only candidate cohort from the published COCO128 repack."""
from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random
import re
from zipfile import ZipFile

from PIL import Image
from prepare_multiview_cohort import blind_jpeg


STRATA = {
    'accessories': {24: 'backpack', 25: 'umbrella', 26: 'handbag', 27: 'tie', 28: 'suitcase'},
    'sports': {29: 'frisbee', 30: 'skis', 31: 'snowboard', 32: 'sports ball', 33: 'kite',
                   34: 'baseball bat', 35: 'baseball glove', 36: 'skateboard', 37: 'surfboard', 38: 'tennis racket'},
    'tableware': {39: 'bottle', 40: 'wine glass', 41: 'cup', 42: 'fork', 43: 'knife', 44: 'spoon', 45: 'bowl'},
    'furniture': {56: 'chair', 57: 'couch', 59: 'bed', 60: 'dining table'},
    'electronics': {62: 'tv', 63: 'laptop', 64: 'mouse', 65: 'remote', 66: 'keyboard', 67: 'cell phone'},
    'appliances': {68: 'microwave', 69: 'oven', 70: 'toaster', 72: 'refrigerator'},
    'books-toys-and-decor': {73: 'book', 74: 'clock', 75: 'vase', 77: 'teddy bear'},
}
SOURCE = 'https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip'


def prepare(source, expected, destination):
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError('Source archive digest mismatch')
    rng = random.Random(20261212)
    chosen = []
    used = set()
    with ZipFile(BytesIO(raw)) as archive:
        names = sorted(name for name in archive.namelist()
                       if re.fullmatch(r'coco128/images/train2017/\d{12}\.jpg', name))
        rng.shuffle(names)
        candidates = {group: [] for group in STRATA}
        for name in names:
            jpeg = archive.read(name)
            with Image.open(BytesIO(jpeg)) as frame:
                width, height = frame.size
            label_file = name.replace('/images/', '/labels/').removesuffix('.jpg') + '.txt'
            if label_file not in archive.namelist():
                continue
            boxes = {}
            for row in archive.read(label_file).decode().splitlines():
                code, x, y, w, h = row.split()
                code = int(code)
                x, y, w, h = map(float, (x, y, w, h))
                if w * h < .015 or min(w * width, h * height) < 64:
                    continue
                for group, labels in STRATA.items():
                    if code not in labels or w * h <= boxes.get(group, (0,))[0]:
                        continue
                    crop = [max(0, round((x - w / 2) * width)), max(0, round((y - h / 2) * height)),
                            min(width, round((x + w / 2) * width)), min(height, round((y + h / 2) * height))]
                    boxes[group] = (w * h, labels[code], crop)
            for group, (_, identity, crop) in boxes.items():
                candidates[group].append((name, identity, crop))

        groups = sorted(candidates, key=lambda group: len(candidates[group]))
        represented = set()
        while len(chosen) < 50:
            before = len(chosen)
            for group in groups:
                match = next((row for row in candidates[group] if row[0] not in used), None)
                if match is None:
                    continue
                name, identity, crop = match
                jpeg = archive.read(name)
                chosen.append((blind_jpeg(jpeg, crop), {
                    'identity': [identity], 'stratum': group, 'source_subject_id': Path(name).stem,
                    'source_url': f'https://cocodataset.org/#explore?id={int(Path(name).stem)}',
                    'source_photo_sha256': sha256(jpeg).hexdigest(), 'source_crop': crop,
                }))
                used.add(name)
                represented.add(group)
                if len(chosen) == 50:
                    break
            if len(chosen) == before:
                break
        if len(represented) < 6:
            raise ValueError('Expected at least six product strata')
    rng.shuffle(chosen)
    if len(chosen) != 50 or len({sha256(photo).digest() for photo, _ in chosen}) != 50:
        raise ValueError(f'Expected 50 distinct candidate photos, selected {len(chosen)}')
    destination.mkdir(parents=True, exist_ok=True)
    reference = []
    with ZipFile(destination / 'blind-photos.zip', 'x') as archive:
        for number, (photo, row) in enumerate(chosen, 1):
            lot = f'CO-{number:03}'
            archive.writestr(f'{lot}/01.jpg', photo)
            reference.append(row | {'lot': lot, 'photo_sha256': sha256(photo).hexdigest()})
    with (destination / 'referee-reference.json').open('x', encoding='utf-8') as stream:
        json.dump({'status': 'IDENTITY_SCREENING_ONLY', 'source': SOURCE, 'source_sha256': expected,
                   'reference': reference}, stream, ensure_ascii=False, indent=2)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('sha256')
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    try:
        prepare(args.source, args.sha256, args.destination)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f'{error}\n')
