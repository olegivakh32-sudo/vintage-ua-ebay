"""Freeze public-photo development and holdout cohorts and count only sealed requests."""

import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from PIL import Image

from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT, payload_for
from p114_economy_prep import prepare
from p115_hybrid import CountOnly, Prepared, exact_count, payload_digest
from scripts.p1182_preflight import digest

COCO_SHA = '61e5e3028863d8ffc3b81d6a514603954889f0edd5e4b44c4ce60b2da99aeb8e'
F50_SHA = 'ea96a8f8c68bd9e107261c29036a6d904aa7476cc9e9c79c71558548299fc32c'
# One available non-overlapping source image per consumer-product group.
GROUPS = {'carried': {24, 25, 26, 27, 28}, 'sporting': set(range(29, 39)),
          'kitchen': set(range(39, 46)), 'furniture': {56, 57, 59, 60},
          'personal': set(range(73, 80)), 'home-fixtures': {61, 71}}
INPUT_CAP = 18_000


def small_pack(coco, excluded, output):
    if digest(coco) != COCO_SHA:
        raise ValueError('COCO source ZIP SHA-256 differs')
    output.mkdir(mode=0o700)
    refs, manifest = [], []
    with ZipFile(coco) as source, ZipFile(output / 'blind.zip', 'x') as blind:
        paths = sorted(name for name in source.namelist() if name.endswith('.txt') and '/labels/' in name)
        picked = set(excluded)
        for group, categories in GROUPS.items():
            selection = None
            for path in paths:
                subject = Path(path).stem
                if subject in picked:
                    continue
                annotations = [line.split() for line in source.read(path).decode().splitlines() if line.strip()]
                for row in annotations:
                    label, (x, y, w, h) = int(row[0]), map(float, row[1:])
                    if label in categories and min(w, h) >= .09 and w * h >= .018:
                        selection = (path, subject, label, x, y, w, h)
                        break
                if selection:
                    break
            if not selection:
                raise ValueError(f'No disjoint product photo in group {group}')
            path, subject, label, x, y, w, h = selection
            picked.add(subject)
            image_name = path.replace('/labels/', '/images/').removesuffix('.txt') + '.jpg'
            original = source.read(image_name)
            with Image.open(BytesIO(original)) as image, BytesIO() as jpeg:
                dw, dh = image.size
                box = (max(0, round((x-w/2)*dw)), max(0, round((y-h/2)*dh)),
                       min(dw, round((x+w/2)*dw)), min(dh, round((y+h/2)*dh)))
                image.crop(box).convert('RGB').save(jpeg, 'JPEG', quality=94)
                raw = jpeg.getvalue()
            lot = f'MV-{601 + len(refs)}'
            name = f'{lot}/01.jpg'
            checksum = sha256(raw).hexdigest()
            blind.writestr(ZipInfo(name), raw)
            manifest.append({'file': name, 'sha256': checksum})
            refs.append({'lot': lot, 'group': group, 'coco_class_id': label, 'source_subject_id': subject,
                         'photo_sha256': checksum, 'source_photo_sha256': sha256(original).hexdigest(),
                         'source': f'https://cocodataset.org/#explore?id={int(subject)}', 'crop': box})
        blind.writestr(ZipInfo('photos.json'), json.dumps(manifest))
    (output / 'reference.json').write_text(json.dumps(refs, indent=2) + '\n')


def quote_set(path, *, expected, key=None, on_payload=None):
    if digest(path) != expected:
        raise ValueError('Blind dataset SHA-256 differs')
    count = CountOnly(key) if key else None
    rows = []
    with ZipFile(path) as blind, TemporaryDirectory() as tmp:
        index = defaultdict(list)
        for row in json.loads(blind.read('photos.json')):
            index[row['file'].split('/')[0]].append(row)
        for label, photos in sorted(index.items()):
            case = Path(tmp) / label
            case.mkdir()
            original = case / 'originals.zip'
            names, originals = [], []
            with ZipFile(original, 'x') as archive:
                for slot, row in enumerate(sorted(photos, key=lambda row: row['file']), 1):
                    raw = blind.read(row['file'])
                    checksum = sha256(raw).hexdigest()
                    if checksum != row['sha256']:
                        raise ValueError(f'{label}: original SHA-256 mismatch')
                    name = f'photos/{slot:02d}.jpg'
                    names.append(name)
                    originals.append({'photo': slot, 'sha256': checksum})
                    archive.writestr(ZipInfo(name), raw)
                archive.writestr(ZipInfo('lot.json'), json.dumps({
                    'lot': 'LOT-' + label.split('-')[1], 'photos': names, 'originals': originals}))
            seal = verified_inputs(original)[0]
            pack = case / 'optimized'
            report = prepare(case, pack, {'seal': seal}, selected_indices=list(range(1, len(names)+1)),
                             photo_plan={'hold_archive_sha256': seal['archive_sha256'], 'technical': [], 'roles': {}})
            derived, paths = verified_inputs(pack / 'candidate.zip', case)
            payload = payload_for(paths, evidence_first=True)
            checksum = payload_digest(payload)
            if on_payload:
                on_payload(label, payload, derived, len(names))
            tokens = exact_count(Prepared(payload, {}, {'payload_sha256': checksum}), count.post_count) if count else None
            rows.append({'lot': label, 'photos': len(names), 'payload_sha256': checksum,
                         'candidate_sha256': derived['archive_sha256'], 'input_tokens': tokens,
                         'maximum_micros': tokens + OUTPUT_LIMIT * 5 if tokens is not None else None})
    return {'lots': rows, 'input_cap_per_lot': INPUT_CAP, 'output_cap_per_lot': OUTPUT_LIMIT,
            'conditional_cap_micros': len(rows) * (INPUT_CAP + OUTPUT_LIMIT * 5),
            'counted_maximum_micros': sum(row['maximum_micros'] for row in rows) if count else None,
            'eligible_under_cap': all(row['input_tokens'] <= INPUT_CAP for row in rows) if count else None,
            'paid_requests': 0, 'reserved_micros': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('blind', type=Path)
    parser.add_argument('--expected', required=True)
    parser.add_argument('--count-only', action='store_true')
    parser.add_argument('--publish-check-receipts', action='store_true')
    args = parser.parse_args()
    key = os.environ.get('P094_PILOT_OPENAI_API_KEY') if args.count_only else None
    if args.count_only and not key:
        parser.error('Protected count-only key is unavailable')
    report = quote_set(args.blind, expected=args.expected, key=key)
    if args.publish_check_receipts:
        rows = report['lots']
        for start in range(0, len(rows), 7):
            part = json.dumps(rows[start:start + 7], separators=(',', ':'))
            print(f'::notice title=P118.6 count part {start // 7 + 1:02}::{part}', flush=True)
        print('::notice title=P118.6 count summary::' + json.dumps(
            {name: value for name, value in report.items() if name != 'lots'}, separators=(',', ':')), flush=True)
    else:
        print(json.dumps(report, separators=(',', ':')))


if __name__ == '__main__':
    main()
