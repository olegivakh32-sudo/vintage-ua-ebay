"""Build private P109-compatible candidates; no network calls or generation."""

import argparse
from decimal import Decimal
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from PIL import Image, ImageOps

from mobile_photos import PHOTO_DECODE_LOCK
from owner_photo_trial import verified_inputs
from p108_analysis import PhotoAnalysis
from p109_economy import OUTPUT_LIMIT, TERRA, cost, verified_lineage


TARGET = Decimal('0.04')
INPUT_TARGET = 28_000


def priority_frames(plan, audit, reviewed):
    selected = list(dict.fromkeys(reviewed))
    if len(selected) > 8:
        raise ValueError('TOO_MANY_PRIORITY_FRAMES')
    signatures = {row['photo']: row for row in audit.get('frames', [])}
    marked = [index for index in plan['worker'] if any(
        signatures.get(index, {}).get(key) for key in ('barcode_candidates', 'instrument_hint', 'ocr_candidates'))]
    roles = [index for index in plan['worker'] if index in plan['technical']]
    for slot in [*plan['worker'][:1], *roles, *marked, *plan['worker']]:
        prior = signatures.get(slot, {}).get('similar_view_candidates') or []
        if slot not in selected and not set(prior).intersection(selected):
            selected.append(slot)
        if len(selected) >= 8:
            break
    return selected[:8]


def prepare(directory, destination, audit, reviewed=(), *, photo_plan=None, selected_indices=None):
    original = directory / 'originals.zip'
    # The hybrid caller already verified every original during its scan.
    # Recheck the archive bytes below before accepting the derived package.
    seal = audit['seal'] if photo_plan is not None else verified_inputs(original)[0]
    if audit.get('seal') != seal:
        raise ValueError('PHOTO_AUDIT_SCOPE_MISMATCH')
    plan = photo_plan if photo_plan is not None else PhotoAnalysis(type('SavedAlbum', (), {'drafts': {}})())(directory)
    if plan['hold_archive_sha256'] != seal['archive_sha256']:
        raise ValueError('PHOTO_PLAN_SCOPE_MISMATCH')
    selected = priority_frames(plan, audit, reviewed) if selected_indices is None else selected_indices
    if not selected or len(selected) > 8 or len(set(selected)) != len(selected) or any(type(index) is not int or not 1 <= index <= len(seal['photo_sha256']) for index in selected):
        raise ValueError('INVALID_SOURCE_PHOTO')
    destination.mkdir(mode=0o700, exist_ok=False)
    candidate = destination / 'candidate.zip'
    frames = []
    with ZipFile(original) as source, ZipFile(candidate, 'x', compression=ZIP_STORED) as archive:
        names = json.loads(source.read('lot.json'))['photos']
        names_out = []
        for slot, index in enumerate(selected, 1):
            raw = source.read(names[index - 1])
            original_hash = sha256(raw).hexdigest()
            if original_hash != seal['photo_sha256'][index - 1]:
                raise ValueError('SOURCE_PHOTO_CHANGED')
            name = f'photos/{slot:02d}.jpg'
            with PHOTO_DECODE_LOCK, Image.open(BytesIO(raw)) as original_image, BytesIO() as output:
                # Keep a larger raster for reviewed measurement and marking evidence.
                if plan.get('vision_quality'):
                    limit = 2048 if index in plan['technical'] else 1536
                else:
                    limit = 1536 if index in reviewed or index in plan['technical'] else 1152
                if photo_plan is not None:
                    original_image.draft('RGB', (limit * 2, limit * 2))
                    original_image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
                im = ImageOps.exif_transpose(original_image)
                im.thumbnail((limit, limit), Image.Resampling.LANCZOS)
                im.convert('RGB').save(output, 'JPEG', quality=94, subsampling=0, optimize=True)
                compressed = output.getvalue()
            if quality := plan.get('vision_quality'):
                from p1188_photo_quality import verify_encoded

                frame = next(row for row in quality['frames'] if row['photo'] == index)
                verify_encoded(frame['source_size'], compressed, frame['role'], quality)
            digest = sha256(compressed).hexdigest()
            archive.writestr(ZipInfo(name), compressed)
            names_out.append(name)
            frames.append({'analysis_index': slot, 'source_index': index, 'original_sha256': original_hash,
                           'analysis_sha256': digest, 'original_bytes_preserved': digest == original_hash})
        archive.writestr(ZipInfo('lot.json'), json.dumps({
            'lot': seal['lot'], 'photos': names_out,
            'originals': [{'photo': row['analysis_index'], 'sha256': row['analysis_sha256']} for row in frames],
        }))
    if cost(TERRA, INPUT_TARGET, OUTPUT_LIMIT, 0) != TARGET:
        raise ValueError('BUDGET_PROFILE_RATE_MISMATCH')
    candidate_seal, _ = verified_inputs(candidate)
    mapping = {'candidate': candidate_seal, 'source_sha256': seal['archive_sha256'], 'frames': frames}
    if photo_plan is None:
        verified_lineage(candidate, original, mapping)
    with original.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != seal['archive_sha256']:
            raise ValueError('SOURCE_ARCHIVE_CHANGED')
    (destination / 'lineage-map.json').write_text(json.dumps(mapping, indent=2) + '\n')
    return {'lot': seal['lot'], 'source_indices': selected, 'candidate_sha256': candidate_seal['archive_sha256'],
            'candidate_bytes': candidate.stat().st_size,
            'source_roles': {str(index): plan.get('roles', {}).get(index, 'product') for index in selected}, 'input_tokens': None, 'output_limit': OUTPUT_LIMIT,
            'input_tokens_at_target': INPUT_TARGET, 'conditional_ceiling_usd': str(TARGET),
            'status': 'COUNT_AND_OWNER_APPROVAL_REQUIRED', 'paid_requests': 0}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('case', type=Path)
    parser.add_argument('audit', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--priority', type=int, nargs='*', default=[])
    args = parser.parse_args()
    result = prepare(args.case, args.destination, json.loads(args.audit.read_bytes()), args.priority)
    (args.destination / 'preflight.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
