"""Seal licensed historical photo candidates and quote ten requests without generation."""

import argparse
from decimal import Decimal
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT, require_rate_check
from p115_hybrid import CountOnly, exact_count, prepare_hold
from p1188_photo_quality import VisionQualityReview
from scripts.p1182_preflight import digest

DATA = Path('test_artifacts/recognition')
ARCHIVES = {
    'multiview-independent': ('2ef832650531ccf18fe956258d221082ef5772a50471082c3d47f688b514a53f',
                              '35487099f1fd36ca6a27b82a4f4d1877de28bce294ac2e723d43a21d82763037'),
    'next12': ('4898d82950c5f76997550df21ff89e296498211f72cbb2aae00d58402055bf7f',
               '5b224303e51912dba9e3af39fb61e69087454fb2124f49cf5d362b0d9b619d7c'),
    'terra-live6': ('3a088e9789aeb3315c82384c00256231cd6de2bd696bee5c3667269de0abf1a1',
                    '3e64c8f6b7c96c8c38663e172d58088faf501df8bd9f395c697ef741d3f9c024'),
}
F50 = ('ea96a8f8c68bd9e107261c29036a6d904aa7476cc9e9c79c71558548299fc32c',
       'c6c0fe3ee33bee8adf8311c3a0a60b13da625a8aff1fd7c09a702421fe682d94')
# Prefer independently documented consumer devices and then distinct vintage types.
PREF = ('MV-311', 'TL-406', 'MV-312', 'MV-201', 'MV-202', 'MV-203', 'MV-205',
        'MV-207', 'MV-208', 'MV-209', 'MV-204', 'MV-210', 'MV-301', 'MV-302',
        'MV-303', 'MV-304', 'MV-305', 'MV-306', 'MV-307', 'MV-308', 'MV-309', 'MV-310')
LICENSES = {
    'CC0': 'https://www.clevelandart.org/open-access',
    'CC0 1.0': 'https://creativecommons.org/publicdomain/zero/1.0/',
    'CC BY 2.0': 'https://creativecommons.org/licenses/by/2.0/',
    'Public domain': 'https://commons.wikimedia.org/wiki/Commons:Public_domain',
}


def files(stem, pins):
    zip_path, refs_path = [DATA / f'lotnexo-{stem}-{suffix}' for suffix in ('blind.zip', 'reference.json')]
    if (digest(zip_path), digest(refs_path)) != pins:
        raise ValueError(f'{stem}: source archive or reference changed')
    return zip_path, json.loads(refs_path.read_bytes())


def photos_in(path):
    with ZipFile(path) as archive:
        return {row['file']: row['sha256'] for row in json.loads(archive.read('photos.json'))}


def seal_originals(archive_path, rows, directory, label):
    with ZipFile(archive_path) as archive, ZipFile(directory / 'originals.zip', 'x') as original:
        names, records = [], []
        for i, (member, checksum) in enumerate(rows, 1):
            raw = archive.read(member)
            if sha256(raw).hexdigest() != checksum:
                raise ValueError(f'{label}: changed byte stream')
            name = f'photos/{i:02}.jpg'
            original.writestr(ZipInfo(name), raw)
            names.append(name)
            records.append({'photo': i, 'sha256': checksum})
        original.writestr(ZipInfo('lot.json'), json.dumps(
            {'lot': 'LOT-' + label.split('-')[1], 'photos': names, 'originals': records}))


def prepare():
    holdout, references = files('f50', F50)
    held_ids = {row['reference_id'] for row in references}
    held_photos = set(photos_in(holdout).values()) | {row['source_sha256'] for row in references if row.get('source_sha256')}
    collector = {}
    for stem, pins in ARCHIVES.items():
        archive, rows = files(stem, pins)
        manifest = photos_in(archive)
        for row in rows:
            source_lot = row['lot']
            if source_lot in PREF:
                selected = sorted((name, checksum) for name, checksum in manifest.items() if name.split('/')[0] == source_lot)
                collector[source_lot] = (stem, archive, row, selected)
    accepted, audits, used, used_ids = [], [], set(), set()
    with TemporaryDirectory() as work:
        for source_lot in PREF:
            stem, archive, record, rows = collector[source_lot]
            hashes = {checksum for _, checksum in rows} | {photo['sha256'] for photo in record['photos']}
            reason = None
            if (record['licence'] not in LICENSES or record['licence_url'] != LICENSES[record['licence']]
                    or not record['credit'] or len(record['photos']) != len(rows)):
                reason = 'LICENCE_OR_SOURCE_UNVERIFIED'
            elif (record['reference_id'] in held_ids | used_ids or hashes & (used | held_photos)
                  or len({checksum for _, checksum in rows}) != len(rows)):
                reason = 'OVERLAP_OR_DUPLICATE'
            if reason:
                audits.append({'source_lot': source_lot, 'status': reason})
                continue
            label = f'MV-{901 + len(accepted)}'
            directory = Path(work) / source_lot
            directory.mkdir()
            seal_originals(archive, rows, directory, label)
            seal = verified_inputs(directory / 'originals.zip')[0]
            plan = {'hold_archive_sha256': seal['archive_sha256'],
                    'worker': list(range(1, len(rows) + 1)), 'roles': {}}
            try:
                chosen = prepare_hold(directory, plan, directory,
                    role_overrides={str(slot): 'product' for slot in plan['worker']})
            except VisionQualityReview as error:
                audits.append({'source_lot': source_lot, 'status': error.report['status'], 'quality': error.report})
                continue
            reference = {key: record[key] for key in ('reference_id', 'identity', 'source', 'brand', 'model', 'period',
                                                        'material', 'documentary_dimensions') if record.get(key)}
            reference |= {'lot': label, 'source_lot': source_lot, 'archive': stem,
                          'licence': record['licence'], 'licence_url': record['licence_url'],
                          'credit': record['credit'], 'photos': [
                              {'source': photo.get('source_page', photo['url']), 'source_sha256': photo['sha256'],
                               'archive_sha256': rows[i][1]} for i, photo in enumerate(record['photos'])],
                          'previously_paid_archive': True, 'quality': chosen.receipt['vision_quality']}
            accepted.append((reference, chosen))
            used.update(hashes)
            used_ids.add(record['reference_id'])
            if len(accepted) == 10:
                break
    if len(accepted) != 10 or sum(row['archive'] != 'multiview-independent' and
            not row['reference_id'].startswith('CMA-') for row, _ in accepted) < 2:
        raise ValueError(f'Incomplete eligible cohort: {[(row["source_lot"], row["status"]) for row in audits]}')
    return accepted, audits


def run(output, key=None):
    accepted, audit = prepare()
    if key:
        require_rate_check(json.loads(Path('deploy/p115/p1184-rate.json').read_bytes()),
                           datetime.now(timezone.utc))
        frozen = json.loads(Path('deploy/p115/p1189-payload-pins.json').read_bytes())
        actual = {row['lot']: {field: prepared.receipt[field] for field in ('payload_sha256', 'candidate_sha256')}
                  for row, prepared in accepted}
        if actual != frozen:
            raise ValueError('Prepared payloads differ from the locally verified cohort')
    counter = CountOnly(key) if key else None
    results = []
    for label, prepared in accepted:
        photos = [item for row in prepared.payload['input'] for item in row['content'] if item['type'] == 'input_image']
        count = exact_count(prepared, counter.post_count) if counter else None
        row = {'lot': label['lot'], 'photos': len(photos), 'payload_sha256': prepared.receipt['payload_sha256'],
               'candidate_sha256': prepared.receipt['candidate_sha256'], 'input_tokens': count,
               'maximum_micros': count + 5 * OUTPUT_LIMIT if count else None,
               'paid_requests': 0, 'budget_reserved': False}
        results.append(row)
        if counter:
            print('::notice title=P118.9 count receipt::' + json.dumps(row, separators=(',', ':')), flush=True)
    total = sum(row['maximum_micros'] for row in results) if counter else None
    summary = {'lots': len(results), 'photos': sum(row['photos'] for row in results),
               'input_tokens': sum(row['input_tokens'] for row in results) if counter else None,
               'maximum_usd': str(Decimal(total) / 1_000_000) if counter else None,
               'eligible_under_18000': all(row['input_tokens'] <= 18_000 for row in results) if counter else None,
               'paid_requests': 0, 'budget_reserved': False}
    output.mkdir(mode=0o700)
    for name, data in [('references', [row for row, _ in accepted]), ('excluded', audit), ('receipts', results), ('summary', summary)]:
        (output / f'{name}.json').write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--count-only', action='store_true')
    args = parser.parse_args()
    key = os.environ['P094_PILOT_OPENAI_API_KEY'] if args.count_only else None
    if args.count_only and not key:
        raise ValueError('P094 is unavailable')
    run(args.output, key)
