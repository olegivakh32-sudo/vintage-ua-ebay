"""Seal a distinct, public Objectron test-only catalogue of multi-angle frames."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor

from PIL import Image
import requests
from imageio_ffmpeg import get_ffmpeg_exe

from mobile_photos import image_sharpness
from p110_photo_evidence import image_signature

HOST = 'https://storage.googleapis.com/objectron'
# 50 independent video sequences across nine consumer object categories.
STRATA = {'bike': 6, 'book': 6, 'bottle': 6, 'camera': 6, 'cereal_box': 6,
           'chair': 5, 'cup': 5, 'laptop': 5, 'shoe': 5}
FRACTIONS = (.20, .50, .80)
VIDEO_LIMIT = 28_000_000


def download(url, path, limit):
    target = urlsplit(url)
    if target.scheme != 'https' or target.netloc != 'storage.googleapis.com' or not target.path.startswith('/objectron/'):
        raise ValueError('Unexpected Objectron source')
    with requests.get(url, timeout=(5, 15), allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        total = 0
        with path.open('wb') as output:
            for part in response.iter_content(262144):
                total += len(part)
                if total > limit:
                    raise ValueError('Source exceeds limit')
                output.write(part)
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def video_frames(path, root):
    ffmpeg = get_ffmpeg_exe()
    result = subprocess.run([ffmpeg, '-nostdin', '-i', str(path)], capture_output=True, timeout=10)
    timing = re.search(rb'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', result.stderr)
    if not timing:
        return []
    hours, minutes, seconds = map(float, timing.groups())
    duration = hours * 3600 + minutes * 60 + seconds
    if not 2 <= duration <= 35:
        return []
    result = []
    for slot, fraction in enumerate(FRACTIONS, 1):
        filename = root / f'{slot:02}.jpg'
        subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-ss', str(round(duration * fraction, 3)),
                        '-i', str(path), '-frames:v', '1', '-q:v', '2', str(filename)],
                       check=True, capture_output=True, timeout=15)
        with Image.open(filename) as image:
            if min(image.size) < 480 or image_sharpness(image) < .065:
                continue
            visual = image_signature(image)
            if any((visual ^ frame['signature']).bit_count() < 6 for frame in result):
                continue
            result.append({'fraction': fraction, 'sha256': hashlib.sha256(filename.read_bytes()).hexdigest(),
                           'size': list(image.size), 'signature': visual})
    return result


def stratum(category, target, split):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        index = root / 'index'
        try:
            ix_sha = download(f'{HOST}/v1/index/{category}_annotations_{split}', index, 150000)
        except (OSError, ValueError, requests.RequestException) as error:
            return {'category': category, 'split': split, 'target': target, 'selected': [],
                    'error': type(error).__name__, 'http': getattr(getattr(error, 'response', None), 'status_code', None)}
        subjects = sorted(set(index.read_text().splitlines()),
                          key=lambda text: hashlib.sha256((('LOTNEXO Modern50 v1 ' if split == 'test' else 'LOTNEXO Pilot10 v1 ') + text).encode()).digest())
        selected, rejected, seen = [], 0, set()
        for subject in subjects[:target * 4]:
            if not re.fullmatch(rf'{category}/batch-\d+/\d+', subject):
                continue
            with TemporaryDirectory(dir=root) as work:
                directory = Path(work)
                movie = directory / 'video.MOV'
                asset = f'{HOST}/videos/{subject}/video.MOV'
                try:
                    digest = download(asset, movie, VIDEO_LIMIT)
                    frames = video_frames(movie, directory)
                except (OSError, ValueError, requests.RequestException, subprocess.SubprocessError):
                    rejected += 1
                    continue
                if len(frames) < 2 or any(row['sha256'] in seen for row in frames):
                    rejected += 1
                    continue
                seen.update(row['sha256'] for row in frames)
                selected.append({'video': subject, 'video_sha256': digest, 'frames': [
                    {k: v for k, v in row.items() if k != 'signature'} for row in frames]})
            if len(selected) == target:
                break
    return {'category': category, 'split': split, 'index_sha256': ix_sha, 'target': target, 'rejected': rejected, 'selected': selected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pilot', action='store_true')
    args = parser.parse_args()
    quotas = {category: 2 if category == 'laptop' else 1 for category in STRATA} if args.pilot else STRATA
    label, split = ('Pilot10', 'train') if args.pilot else ('Modern50', 'test')
    with ThreadPoolExecutor(max_workers=3) as executor:
        for result in executor.map(lambda row: stratum(*row, split), quotas.items()):
            print(f'::notice title=P118.8 {label} stratum::' +
                  json.dumps(result, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    main()
