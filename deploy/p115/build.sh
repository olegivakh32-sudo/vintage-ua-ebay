#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python -m pip install -r deploy/p106/requirements.txt
python -m pip install --only-binary=:all: --no-deps tesserocr==2.13.0
mkdir -p .p115-tessdata
for language in eng ukr; do
    curl --fail --silent --show-error --proto '=https' --max-time 45 \
        "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/${language}.traineddata" \
        -o ".p115-tessdata/${language}.traineddata"
done
OMP_THREAD_LIMIT=1 python p115_ocr.py --check
