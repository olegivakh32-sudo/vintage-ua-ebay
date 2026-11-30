"""Validate and quote a private owner photo trial. This CLI has no paid execution mode."""

import argparse
from datetime import datetime
from decimal import Decimal
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from PIL import Image

from hold_package import FILE_LIMIT
from terra_live_plan import RATES_EXPIRE, STEPS, TERRA, Live6Budget, billable_input, cost


PROFILES = {name: STEPS[name] for name in ('photos', 'research')}
MAX_FRAMES = 8  # Scope of this quote; the app supports a larger album.
FORMATS = {'jpg': {'JPEG', 'MPO'}, 'png': {'PNG'}, 'webp': {'WEBP'}}


def reserves():
    return {step: cost(model, billable_input(base, output, searches), output, searches)
            for step, (model, _, base, output, searches) in PROFILES.items()}


CAP = sum(reserves().values(), Decimal(0))


def quote():
    return {
        'model': TERRA, 'effort': 'low', 'generation_calls_max': 2, 'web_search_calls_max': 2,
        'budget_usd_max': str(CAP), 'rate_review_date': RATES_EXPIRE.isoformat(),
        'request_reserve_usd': {step: str(value) for step, value in reserves().items()},
        'estimated_usd': [
            str(cost(TERRA, 3200, 1000, 0) + cost(TERRA, 16500, 1100, 1)),
            str(cost(TERRA, 8000, 2000, 0) + cost(TERRA, 40000, 2400, 2)),
        ],
        'paid_requests': 0, 'approval': 'REQUIRED', 'ebay_writes': False,
    }


def verified_inputs(path, unpack_to=None):
    """Accept only the phone photo export and keep its exact bytes and order."""
    if not 1 <= path.stat().st_size <= MAX_FRAMES * FILE_LIMIT + 32_768:
        raise ValueError('Контрольний ZIP перевищує ліміт.')
    with path.open('rb') as stream:
        archive_sha = file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        with ZipFile(stream) as package:
            members = package.infolist()
            names = {member.filename: member for member in members}
            if (len(names) != len(members) or not 2 <= len(names) <= MAX_FRAMES + 1
                    or 'lot.json' not in names or not 0 < names['lot.json'].file_size <= 8192):
                raise ValueError('Потрібен ZIP «Завантажити пакет для перевірки» з телефона.')
            manifest = json.loads(package.read('lot.json'))
            if not isinstance(manifest, dict) or set(manifest) != {'lot', 'photos', 'originals'}:
                raise ValueError('Контрольний ZIP містить сторонні поля.')
            label, photos, expected = (manifest[key] for key in ('lot', 'photos', 'originals'))
            lot = re.fullmatch(r'LOT[ -]([0-9]{3,8})', str(label))
            if (not lot or not isinstance(photos, list) or not isinstance(expected, list)
                    or not 1 <= len(photos) <= MAX_FRAMES or len(expected) != len(photos)):
                raise ValueError('Некоректний номер лота або список фотографій.')
            if any(not isinstance(name, str) or not re.fullmatch(fr'photos/{i:02d}\.(jpg|png|webp)', name)
                   for i, name in enumerate(photos, 1)) or set(names) != {'lot.json', *photos}:
                raise ValueError('Перевірте порядок фотографій і склад ZIP.')
            verified, paths = [], []
            for i, (name, entry) in enumerate(zip(photos, expected), 1):
                if not 0 < names[name].file_size <= FILE_LIMIT:
                    raise ValueError(f'Кадр №{i} перевищує ліміт.')
                raw = package.read(name)
                digest = sha256(raw).hexdigest()
                if entry != {'photo': i, 'sha256': digest}:
                    raise ValueError(f'Контрольна сума кадру №{i} не збігається.')
                extension = name.rsplit('.', 1)[-1]
                with Image.open(BytesIO(raw)) as image:
                    if image.format not in FORMATS[extension] or image.width * image.height > 64_000_000:
                        raise ValueError(f'Кадр №{i} має непідтримуваний формат або розмір.')
                    image.verify()
                verified.append(digest)
                if unpack_to is not None:
                    target = unpack_to / f'{i:02d}.{extension}'
                    with target.open('xb') as output:
                        output.write(raw)
                    paths.append(target)
    return {'lot': f'LOT-{lot[1]}', 'archive_sha256': archive_sha, 'photo_sha256': verified}, paths


class OwnerPhotoBudget(Live6Budget):
    """The single-lot worker reuses the metering and durable receipt for each stage."""

    steps = PROFILES
    optional_limits = {}
    stage_name = 'OWNER_PHOTOS'
    total_cap = new_spend_limit = CAP
    reference_sha = None

    def __init__(self, output, revision, archive, *, taxonomy_token=None):
        self.cohort = {archive['lot']: len(archive['photo_sha256'])}
        self.blind_sha = archive['archive_sha256']
        super().__init__(output, revision, taxonomy_token)

    def live_environment(self):
        return super().live_environment() | {'VINTAGE_RESEARCH_DETAILS': '0'}


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument('archive', nargs='?', type=Path)
    args = options.parse_args()
    try:
        report = quote()
        if args.archive:
            seal, _ = verified_inputs(args.archive)
            report['verified_input'] = seal
        if datetime.now(ZoneInfo('Europe/Kyiv')).date() >= RATES_EXPIRE:
            report['approval'] = 'RATE_PROFILE_EXPIRED'
        print(json.dumps(report, ensure_ascii=False, indent=2))
    except (OSError, ValueError, BadZipFile, Image.DecompressionBombError) as error:
        options.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
