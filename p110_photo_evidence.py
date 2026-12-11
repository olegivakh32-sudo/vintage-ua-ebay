"""Read-only, offline evidence discovery on the complete verified photo album."""

import argparse
from collections import defaultdict
from io import BytesIO
import json
import logging
import signal
import os
from pathlib import Path
import re
from shutil import which
from time import monotonic
import subprocess
from zipfile import ZipFile

from PIL import Image, ImageOps
from PIL.ImageFilter import MaxFilter

from mobile_photos import PHOTO_DECODE_LOCK, measurement_hint
from owner_photo_trial import verified_inputs
from p108_analysis import INTAKE_LIMIT
from product_codes import read_retail_codes
from p115_ocr import OCR_MAX_SIDE, bundled_command, runtime as ocr_runtime


def image_signature(image):
    sample = image.convert('L').resize((9, 8), Image.Resampling.BILINEAR)
    data = sample.tobytes()
    result = 0
    for y in range(8):
        for x in range(8):
            i = y * 9 + x
            result = (result << 1) | (data[i] > data[i + 1])
    return result



def illuminated_display(image):
    """Find a broad, solid green LCD region as an evidence-frame hint."""
    sample = image.convert('RGB')
    sample.thumbnail((256, 256))
    mask = Image.new('L', sample.size)
    channels = iter(sample.tobytes())
    mask.putdata([255 if green >= 75 and green >= red * 1.8 and green >= blue * 1.8 else 0
                  for red, green, blue in zip(channels, channels, channels)])
    if not mask.getbbox():
        return False
    return any(_display_rectangle(view) for view in (
        mask if angle == 0 else mask.rotate(angle, Image.Resampling.NEAREST, expand=True)
        for angle in (0, 15, -15, 30, -30)
    ))


def _display_rectangle(mask):
    width, height = mask.size
    bounds = mask.filter(MaxFilter(3)).getbbox()
    if not bounds:
        return False
    left, top, right, bottom = bounds
    span_x, span_y = right - left, bottom - top
    if not (width * .15 <= span_x <= width * .85 and 2.2 <= span_x / span_y <= 6.5
            and span_y >= height * .035):
        return False
    return mask.crop(bounds).histogram()[255] / (span_x * span_y) >= .68


def ocr_candidates(image, executable, timeout=8, *, diagnostic=None):
    if not executable:
        return []
    started = monotonic()
    returncode = None
    try:
        with BytesIO() as data:
            if executable == 'bundled':
                with image.convert('L') as gray:
                    gray.thumbnail((OCR_MAX_SIDE, OCR_MAX_SIDE), Image.Resampling.BILINEAR)
                    gray.save(data, 'PPM')
            else:
                image.save(data, 'PNG')
            command = bundled_command() if executable == 'bundled' else [
                executable, 'stdin', 'stdout', '--psm', '11', 'tsv']
            result = subprocess.run(command, input=data.getvalue(), capture_output=True,
                                    env=os.environ | {'OMP_THREAD_LIMIT': '1'},
                                    timeout=timeout, check=True)
        output = result.stdout
        returncode, reason = 0, 'OK'
    except subprocess.TimeoutExpired:
        reason = 'OCR_TIMEOUT'
    except subprocess.CalledProcessError as error:
        returncode = error.returncode
        reason = {30: 'OCR_INPUT_DECODE_FAILED', 31: 'OCR_MEMORY_ERROR',
                  32: 'OCR_ENGINE_FAILED', -signal.SIGKILL: 'OCR_SIGKILL_CAUSE_UNVERIFIED',
                  -signal.SIGSEGV: 'OCR_NATIVE_CRASH'}.get(returncode, 'OCR_PROCESS_EXIT')
    except (OSError, MemoryError) as error:
        reason = 'OCR_MEMORY_ERROR' if isinstance(error, MemoryError) else 'OCR_IO_ERROR'
    if diagnostic is not None:
        diagnostic.update(duration_ms=round((monotonic() - started) * 1000),
                          timeout_seconds=round(timeout, 2), returncode=returncode, reason=reason)
    if reason != 'OK':
        return None
    candidates = []
    for line in output.decode('utf-8', errors='replace').splitlines():
        parts = line.split('\t', 11)
        if len(parts) != 12 or parts[0] != '5':
            continue
        value = parts[11].strip()
        try:
            confidence = float(parts[10])
        except ValueError:
            continue
        # Short model suffixes such as "2 W" matter for identifying exact variants.
        if (re.fullmatch(r'[\w.-]{1,30}', value)
                and confidence >= (90 if len(value) == 1 else 80)
                and value.casefold() not in {text.casefold() for text in candidates}):
            candidates.append(value)
    return candidates[:20]


def scan(archive, *, ocr=True, ocr_budget=18, preferred_photo=None, ocr_timeout=8, max_ocr_attempts=None):
    seal, _ = verified_inputs(archive, max_frames=INTAKE_LIMIT)
    executable = None
    if ocr:
        runtime = ocr_runtime()
        if runtime['available']:
            executable = 'bundled' if runtime['engine'] == 'bundled' else which('tesseract')
    frames, signatures = [], []
    ocr_remaining = ocr_budget
    readings = defaultdict(list)
    ocr_attempts = 0
    ocr_failures = 0
    diagnostics = []
    with ZipFile(archive) as package:
        photos = json.loads(package.read('lot.json'))['photos']
        order = list(range(1, len(photos) + 1))
        if preferred_photo in order:
            # Cover the album before exhausting the OCR allowance on consecutive views.
            stride = max(1, len(photos) // 6)
            order = list(dict.fromkeys([preferred_photo, *order[::stride], *order]))
        for index in order:
            ocr_image = None
            with PHOTO_DECODE_LOCK, Image.open(BytesIO(package.read(photos[index - 1]))) as original:
                original.draft('RGB', (1800, 1800))
                original.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
                with ImageOps.exif_transpose(original) as image:
                    signature = image_signature(image)
                    codes = read_retail_codes(image)
                    instrument = 'display' if illuminated_display(image) else measurement_hint(image, '', fine_graduations=True)
                    if (executable and ocr_remaining > 0
                            and (max_ocr_attempts is None or ocr_attempts < max_ocr_attempts)):
                        ocr_image = image.copy()
            words = []
            if ocr_image is not None:
                with ocr_image:
                    ocr_attempts += 1
                    started = monotonic()
                    diagnostic = {'photo': index}
                    words = ocr_candidates(ocr_image, executable, min(ocr_timeout, ocr_remaining),
                                           diagnostic=diagnostic)
                    diagnostics.append(diagnostic)
                    if words is None:
                        ocr_failures += 1
                        if 'reason' in diagnostic:
                            logging.getLogger(__name__).warning(
                                'OCR frame=%d reason=%s elapsed_ms=%d exit=%s',
                                index, diagnostic['reason'], diagnostic['duration_ms'], diagnostic['returncode'])
                        words = []
                    ocr_remaining -= monotonic() - started
            signatures.append((index, signature))
            frames.append({'photo': index, 'visual_signature': f'{signature:016x}', 'instrument_hint': instrument,
                           'ocr_candidates': words, 'barcode_candidates': codes})
            if not instrument:
                for code in codes:
                    readings[code].append(index)
    for frame, (slot, signature) in zip(frames, signatures):
        frame['similar_view_candidates'] = sorted(
            prior for prior, other in signatures if prior < slot and (signature ^ other).bit_count() <= 5)
    frames.sort(key=lambda row: row['photo'])
    return {'status': 'DISCOVERY_ONLY', 'seal': seal, 'frames': frames,
            'ocr_available': bool(executable), 'ocr_attempts': ocr_attempts, 'ocr_failures': ocr_failures,
            'frames_with_ocr': sum(bool(frame['ocr_candidates']) for frame in frames),
            'ocr_diagnostics': diagnostics,
            'barcode_queries': [{'code': code, 'photos': sorted(slots)} for code, slots in readings.items()]}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--no-ocr', action='store_true')
    args = parser.parse_args()
    print(json.dumps(scan(args.archive, ocr=not args.no_ocr), ensure_ascii=False, indent=2))
