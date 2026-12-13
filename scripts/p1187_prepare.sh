#!/usr/bin/env bash
set -euo pipefail
umask 077
python3 -m venv "$RUNNER_TEMP/p1187-venv"
"$RUNNER_TEMP/p1187-venv/bin/pip" install --disable-pip-version-check -q -r requirements.txt Pillow==13.0.0
curl --fail --silent --show-error --location --max-time 35 \
  https://github.com/ultralytics/assets/releases/download/v0.0.0/coco128.zip -o "$RUNNER_TEMP/p1187-coco.zip"
"$RUNNER_TEMP/p1187-venv/bin/python" - <<'PYTHON'
import json, os
from pathlib import Path
from scripts.p1186_cohorts import small_pack

root = Path(os.environ['RUNNER_TEMP'])
excluded = json.loads(Path('deploy/p115/p1186-coco-excluded.json').read_bytes())
small_pack(root / 'p1187-coco.zip', excluded, root / 'p1187-small')
PYTHON
"$RUNNER_TEMP/p1187-venv/bin/python" -B scripts/p1187_once.py "$RUNNER_TEMP/p1187-small/blind.zip"
