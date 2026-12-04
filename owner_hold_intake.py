"""Create a photo-only analysis package from an owner-supplied HOLD export."""

import argparse
from datetime import datetime
from decimal import Decimal
from base64 import urlsafe_b64decode
from getpass import getpass
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo
import zlib
from zoneinfo import ZoneInfo

from PIL import Image

from hold_package import FILE_LIMIT, MANIFEST_LIMIT, PACKAGE_LIMIT, _approval_names, _code_signer, lot_photo_names
from owner_lot_pipeline import intake, review
from owner_photo_transfer import atomic_file
from s1_acceptance import durable_report


def envelope(raw, recovery_code, salt):
    if recovery_code:
        return _code_signer(recovery_code, salt).loads(raw)
    # Inspect hashes in the envelope without claiming to authenticate its signature.
    payload, _ = raw.rsplit(b'.', 1)
    compressed = payload.startswith(b'.')
    payload = payload.removeprefix(b'.')
    decoded = urlsafe_b64decode(payload + b'=' * (-len(payload) % 4))
    if compressed:
        reader = zlib.decompressobj()
        decoded = reader.decompress(decoded, MANIFEST_LIMIT + 1)
        if not reader.eof or reader.unused_data:
            raise ValueError('INVALID_HOLD_MANIFEST_COMPRESSION')
    if len(decoded) > MANIFEST_LIMIT:
        raise ValueError('HOLD_MANIFEST_TOO_LARGE')
    return json.loads(decoded)


def prepare(source, directory, *, lot, photo_count, main_photo, recovery_code=None):
    with source.open('rb') as stream:
        hold_digest = file_digest(stream, 'sha256').hexdigest()
        stream.seek(0)
        with ZipFile(stream) as hold:
            entries = hold.infolist()
            sizes = {entry.filename: entry.file_size for entry in entries}
            if (len(entries) != len(sizes) or not 3 <= len(entries) <= 75 or 'hold.json' not in sizes
                    or not 0 < sizes['hold.json'] <= MANIFEST_LIMIT or sum(sizes.values()) > PACKAGE_LIMIT
                    or ('recovery.salt' in sizes and sizes['recovery.salt'] != 16)):
                raise ValueError('INVALID_HOLD_MEMBERS')
            salt = hold.read('recovery.salt') if 'recovery.salt' in sizes else b''
            manifest = envelope(hold.read('hold.json'), recovery_code, salt)
            record, assets = manifest['record'], manifest['assets']
            snapshot = record['snapshot']
            _, expected = lot_photo_names(record)
            if snapshot.get('photo_editor_approved'):
                if not 0 < sizes.get('approved.json', 0) <= FILE_LIMIT:
                    raise ValueError('INVALID_APPROVED_PHOTOS')
                expected.update(_approval_names(hold.read('approved.json')))
            optional = {'recovery.salt'} if salt else set()
            if set(expected) != set(assets) or set(sizes) != set(expected) | {'hold.json'} | optional:
                raise ValueError('HOLD_MEMBERS_DO_NOT_MATCH')
            for name, digest in expected.items():
                if (not 0 < sizes[name] <= FILE_LIMIT or sha256(hold.read(name)).hexdigest() != assets[name]
                        or (digest and digest != assets[name])):
                    raise ValueError('HOLD_ASSET_CHECKSUM_MISMATCH')
            order = snapshot['photo_order']
            photos = snapshot['photos']
            if (record['sku'] != lot or len(photos) != photo_count or len(order) != photo_count
                    or any(type(index) is not int for index in order)
                    or sorted(order) != list(range(1, photo_count + 1))
                    or order[0] != main_photo or snapshot['main_photo_index'] != main_photo):
                raise ValueError('HOLD_PHOTO_SELECTION_MISMATCH')

            selection = {'main_photo': main_photo, 'photo_order': order, 'hold_sha256': hold_digest}
            originals, names = [], []
            payload = BytesIO()
            with ZipFile(payload, 'w', compression=ZIP_STORED) as output:
                for number, photo in enumerate(photos, 1):
                    raw = hold.read(photo['mobile_file'].rsplit('/', 1)[-1][:-4] + '.source')
                    with Image.open(BytesIO(raw)) as image:
                        extension = {'JPEG': 'jpg', 'MPO': 'jpg', 'PNG': 'png', 'WEBP': 'webp'}[image.format]
                    name = f'photos/{number:02d}.{extension}'
                    output.writestr(ZipInfo(name), raw)
                    names.append(name)
                    originals.append({'photo': number, 'sha256': photo['mobile_original_sha256']})
                output.writestr(ZipInfo('lot.json'), json.dumps(
                    {'lot': lot, 'photos': names, 'originals': originals}, ensure_ascii=False, indent=2))
                output.comment = json.dumps(selection, separators=(',', ':')).encode()
    data = payload.getbuffer()
    digest = sha256(data).hexdigest()
    archive = directory / 'analysis.zip'
    atomic_file(archive, lambda output: output.write(data))
    report = intake(archive, lot=lot, expected_sha=digest, photo_count=photo_count)
    report.update(selection=selection, hold_signature_verified=bool(recovery_code),
                  hold_assets_verified=len(assets), archive_bytes=len(data))
    draft = snapshot.get('draft') or {}
    if draft:
        commercial = review({
            'lot': lot, 'draft': draft,
            'review_card': {'evidence': draft.get('product_evidence') or {}},
        }, {'status': 'NOT_RUN', 'metered_usd': '0', 'unsettled_reserve_usd': '0'})
        commercial.update(evidence_origin='OWNER_HOLD_SNAPSHOT', hold_signature_verified=bool(recovery_code))
        durable_report(directory / 'hold-commercial-review.json', commercial)
    from owner_photo_trial_live import APPROVED_USD

    budget = report['quote']
    current_date = datetime.now(ZoneInfo('Europe/Kyiv')).date().isoformat()
    durable_report(directory / 'approval-review.json', {
        'lot': lot, 'archive_sha256': digest, 'archive_bytes': len(data),
        'photo_sha256': report['seal']['photo_sha256'], 'selection': selection,
        'explicit_paid_approval_required': True, 'activation_enabled': False,
        'limit_usd': str(APPROVED_USD), 'max_reserve_usd': budget['budget_usd_max'],
        'reserve_within_limit': Decimal(budget['budget_usd_max']) <= APPROVED_USD,
        'rate_profile_current': current_date < budget['rate_review_date'],
        'rate_review_date': budget['rate_review_date'],
        'generation_calls_max': budget['generation_calls_max'],
        'web_search_calls_max': budget['web_search_calls_max'],
        'paid_requests': 0, 'metered_usd': '0',
    })
    durable_report(directory / 'intake.json', report)
    return archive, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('hold', type=Path)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--lot', required=True)
    parser.add_argument('--photos', type=int, required=True)
    parser.add_argument('--main-photo', type=int, required=True)
    parser.add_argument('--verify-signature', action='store_true', help='Prompt securely for the HOLD recovery code')
    args = parser.parse_args()
    from owner_photo_supabase import require_operator_directory

    args.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require_operator_directory(args.directory)
    recovery_code = getpass('HOLD recovery code: ') if args.verify_signature else None
    if args.verify_signature and not recovery_code:
        parser.error('HOLD_RECOVERY_CODE_REQUIRED')
    _, report = prepare(args.hold, args.directory, lot=args.lot, photo_count=args.photos,
                        main_photo=args.main_photo, recovery_code=recovery_code)
    print(json.dumps({name: report[name] for name in ('archive_bytes', 'hold_assets_verified', 'selection')}))


if __name__ == '__main__':
    main()
