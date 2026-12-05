"""Prepare a bounded zero-budget batch and exercise local transport in isolation."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile

from PIL import Image, ImageDraw

import lotnexo_managed_transport as transport
from lotnexo_p100_capacity import replay
from owner_photo_trial import verified_inputs
from s1_acceptance import durable_report

REVISION = 'a7214462f7ec74107f69cb4aa7e34c995f81abb3'
WAVES = ((('LOT-004', 6), ('LOT-902', 24)),
         (('LOT-903', 6), ('LOT-904', 24), ('LOT-905', 6), ('LOT-906', 24)))


def fixture(path, lot, count):
    names = []
    originals = []
    with ZipFile(path, 'x') as package:
        for number in range(1, count + 1):
            image = Image.effect_noise((1024, 768), 32).convert('RGB')
            ImageDraw.Draw(image).text((24, 24), f'LOTNEXO TEST {lot} / {number}', fill='white')
            buffer = BytesIO()
            image.save(buffer, 'JPEG', quality=88)
            raw = buffer.getvalue()
            name = f'photos/{number:02d}.jpg'
            package.writestr(name, raw)
            names.append(name)
            originals.append({'photo': number, 'sha256': sha256(raw).hexdigest()})
        package.writestr('lot.json', json.dumps({'lot': lot, 'photos': names, 'originals': originals}))


def prepare(directory, real_archive):
    directory.mkdir(mode=0o700, exist_ok=False)
    batches = []
    expiry = (datetime.now(timezone.utc) + timedelta(days=6)).isoformat(timespec='seconds')
    for wave in WAVES:
        entries = []
        for lot, count in wave:
            archive = directory / f'{lot}.zip'
            if lot == 'LOT-004':
                if transport.checksum(real_archive) != 'e0f24e7a58a65e1c63caa3d283f40538604c4e750ee781ef4ba82fc2ffd9061f':
                    raise ValueError('LOT004_ARCHIVE_MISMATCH')
                copyfile(real_archive, archive)
            else:
                fixture(archive, lot, count)
            seal, _ = verified_inputs(archive)
            if seal['lot'] != lot or len(set(seal['photo_sha256'])) != count:
                raise ValueError('INVALID_BATCH_ARCHIVE')
            grant = {'audience': 'lotnexo-managed-validation-v1', 'id': str(uuid4()), 'lot': lot,
                     'archive_sha256': seal['archive_sha256'], 'revision': REVISION, 'maximum_usd': '0',
                     'expires_at': expiry}
            grant_file = f'{lot}.grant.json'
            durable_report(directory / grant_file, grant)
            entries.append({'lot': lot, 'archive': archive.name, 'grant': grant_file, 'bytes': archive.stat().st_size,
                            'sha256': seal['archive_sha256'], 'photos': count, 'synthetic': lot != 'LOT-004'})
        batches.append(entries)
    durable_report(directory / 'batch.json', {'waves': batches, 'revision': REVISION, 'expires_at': expiry})


def exercise(item):
    transport.configure_storage()
    path, row = item
    if transport.checksum(path) != row['sha256']:
        raise ValueError('BATCH_DIGEST_CHANGED')
    return row | {'seconds': replay(path, None, None, None, REVISION, transport_only=True)}


def measure(directory, *, iterations):
    manifest = json.loads((directory / 'batch.json').read_bytes())
    all_rows = [row for wave in manifest['waves'] for row in wave]
    if len({row['lot'] for row in all_rows}) != len(all_rows) or len({row['sha256'] for row in all_rows}) != len(all_rows):
        raise ValueError('BATCH_ISOLATION_REQUIRED')
    results = []
    for wave in manifest['waves']:
        started = perf_counter()
        inputs = [(directory / row['archive'], row) for _ in range(iterations) for row in wave]
        with ProcessPoolExecutor(max_workers=len(wave)) as pool:
            rows = list(pool.map(exercise, inputs))
        duration = perf_counter() - started
        results.append({'parallelism': len(wave), 'successful': len(rows), 'seconds': round(duration, 3),
                        'modelled_jobs_per_hour': round(len(rows) * 3600 / duration, 1), 'jobs': rows})
    return {'scope': 'LOCAL_TRANSPORT_PROVIDER_BOUNDARIES_SIMULATED', 'waves': results, 'paid_requests': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--prepare-from', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--iterations', type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.iterations <= 25:
        parser.error('iterations must be between 1 and 25')
    if args.prepare_from:
        prepare(args.directory, args.prepare_from)
    durable_report(args.report, measure(args.directory, iterations=args.iterations))


if __name__ == '__main__':
    main()
