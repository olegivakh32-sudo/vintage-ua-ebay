"""Isolated Tesseract worker and runtime check for the native Render service."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from shutil import which
import subprocess
import sys

ROOT = Path(__file__).resolve().parent / '.p115-tessdata'
OCR_MAX_SIDE = 1100
MODELS = {
    'eng': '7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2',
    'ukr': 'd59e53e2bded32f4445f124b4b00240fcac7e8044c003ab822ccb94f0b3db59b',
}


def bundled_command():
    return [sys.executable, str(Path(__file__).resolve())]


@lru_cache(maxsize=1)
def runtime():
    """Check the installed model and native library before accepting OCR work."""
    candidates = []
    if ROOT.is_dir():
        candidates.append(('bundled', bundled_command() + ['--check']))
    executable = which('tesseract')
    if executable:
        candidates.append(('system', [executable, '--list-langs']))
    for engine, command in candidates:
        try:
            text = subprocess.run(command, capture_output=True, timeout=8, check=True, text=True).stdout
            languages = sorted(set(text.splitlines()) & MODELS.keys())
            if 'eng' in languages and (engine == 'system' or len(languages) == len(MODELS)):
                return {'available': True, 'engine': engine, 'languages': languages}
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return {'available': False, 'engine': candidates[0][0] if candidates else 'missing',
            'reason': 'TESSERACT_RUNTIME_FAILED' if candidates else 'TESSERACT_NOT_FOUND'}


def main():
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont
    from tesserocr import PyTessBaseAPI, PSM

    check = sys.argv[1:] == ['--check']
    if check:
        for language, digest in MODELS.items():
            if sha256((ROOT / f'{language}.traineddata').read_bytes()).hexdigest() != digest:
                raise ValueError('Tesseract language checksum mismatch')
        image = Image.new('RGB', (640, 150), 'white')
        ImageDraw.Draw(image).text((16, 20), 'LOTNEXO 115', font=ImageFont.load_default(size=68), fill='black')
    else:
        try:
            with Image.open(BytesIO(sys.stdin.buffer.read(OCR_MAX_SIDE ** 2 + 4096))) as source:
                if source.mode != 'L' or max(source.size) > OCR_MAX_SIDE:
                    raise ValueError('Unexpected OCR input')
                image = source.copy()
        except (OSError, ValueError):
            sys.exit(30)
        except MemoryError:
            sys.exit(31)
    with image, PyTessBaseAPI(path=str(ROOT), lang='eng+ukr', psm=PSM.SPARSE_TEXT) as api:
        api.SetImage(image)
        if check:
            if 'LOTNEXO' not in api.GetUTF8Text():
                raise ValueError('Tesseract recognition smoke check failed')
            print('eng\nukr')
        else:
            print(api.GetTSVText(0), end='')


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        main()
    else:
        try:
            main()
        except MemoryError:
            sys.exit(31)
        except (RuntimeError, OSError, ValueError):
            sys.exit(32)
