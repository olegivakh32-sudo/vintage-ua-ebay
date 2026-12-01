"""Run the approved LOT-004 trial once in a private operator workspace."""

import argparse
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import stat
from subprocess import SubprocessError, check_output
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

from PIL import Image
import requests

from blind_live_pilot import free_preflight
from ebay_sandbox_probe import production_taxonomy, production_taxonomy_token
from owner_photo_trial import CAP, RATES_EXPIRE, TERRA, OwnerPhotoBudget, verified_inputs
from s1_acceptance import StopRun, durable_report, run_lots
from terra_live_plan import taxonomy_ready


ROOT = Path(__file__).resolve().parent
PRIVATE_ROOT = ROOT.parent / '.lotnexo-private'
APPROVAL = 'lot-004-20261201'
LOT = 'LOT-004'
PHOTO_COUNT = 6
APPROVED_USD = Decimal('0.93')


def seal_lot(archive, expected_sha, photos_dir):
    seal, photos = verified_inputs(archive, photos_dir)
    if (not re.fullmatch(r'[a-f0-9]{64}', expected_sha) or seal['archive_sha256'] != expected_sha
            or seal['lot'] != LOT or len(photos) != PHOTO_COUNT):
        raise StopRun('LOT_004_ORIGINALS_DO_NOT_MATCH_APPROVAL')
    return seal, photos


def preflight(config, today):
    if (CAP > APPROVED_USD or today >= RATES_EXPIRE or config.get('ENABLE_LIVE_PUBLISH') != '0'
            or config.get('ALLOW_PAID_AI') != '0' or config.get('RENDER')
            or config.get('GITHUB_ACTIONS') == 'true'):
        raise StopRun('PRIVATE_WORKSPACE_OR_BUDGET_GATE_CLOSED')
    secret = config.get('P094_PILOT_OPENAI_API_KEY', '')
    if not re.fullmatch(r'[\x21-\x7e]+', secret):
        raise StopRun('PILOT_AUTHORIZATION_UNAVAILABLE')
    report, available = free_preflight(secret, model=TERRA)
    if not available:
        raise StopRun('MODEL_OR_RESPONSE_AUTHORIZATION_UNVERIFIED')
    try:
        token = production_taxonomy_token(config)
    except (ValueError, TypeError, AttributeError, requests.RequestException) as error:
        raise StopRun('EBAY_TAXONOMY_AUTHORIZATION_UNAVAILABLE') from error
    tree = production_taxonomy(connect=True, config={'VINTAGE_EBAY_TAXONOMY_TOKEN': token})
    if not taxonomy_ready(tree):
        raise StopRun('EBAY_TAXONOMY_ACCESS_UNAVAILABLE')
    return report | {'taxonomy': tree}, secret, token


def reserve(directory, seal, revision):
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise StopRun('PRIVATE_DIRECTORY_REQUIRED')
    run = directory / APPROVAL
    try:
        run.mkdir(mode=0o700)
    except FileExistsError as error:
        raise StopRun('LOT_004_APPROVAL_ALREADY_RESERVED') from error
    durable_report(run / 'reservation.json', {
        **seal, 'revision': revision, 'approved_usd': str(APPROVED_USD), 'maximum_reserve_usd': str(CAP),
    })
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return run


def execute(archive, expected_sha):
    if (PRIVATE_ROOT / APPROVAL).exists():
        raise StopRun('LOT_004_APPROVAL_ALREADY_RESERVED')
    revision = check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True, timeout=5).strip()
    if check_output(['git', 'status', '--porcelain', '--untracked-files=no'],
                    cwd=ROOT, timeout=8).strip():
        raise StopRun('COMMIT_TRIAL_CODE_BEFORE_EXECUTION')
    with TemporaryDirectory(prefix='lot004-') as temporary:
        seal, photos = seal_lot(archive, expected_sha, Path(temporary))
        report, secret, token = preflight(os.environ, datetime.now(ZoneInfo('Europe/Kyiv')).date())
        run = reserve(PRIVATE_ROOT, seal, revision)
        durable_report(run / 'preflight.json', report)
        budget = OwnerPhotoBudget(run / 'evidence', revision, seal, taxonomy_token=token)
        budget.hold_directory = run / 'hold'
        budget.hold_directory.mkdir(mode=0o700)

        import app

        app.OPENAI_API_KEY = secret
        run_lots(budget, {LOT: photos}, run / 'evidence')
        return json.loads(budget.path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--sha256', required=True, help='Approved SHA-256 of the original phone export')
    parser.add_argument('--execute', action='store_true', required=True)
    args = parser.parse_args()
    try:
        ledger = execute(args.archive, args.sha256)
    except StopRun as error:
        parser.exit(1, f'{error}\n')
    except (OSError, ValueError, BadZipFile, SubprocessError, Image.DecompressionBombError, requests.RequestException):
        parser.exit(1, 'LOT_004_STOPPED_CHECK_PRIVATE_RECEIPTS\n')
    print(json.dumps({key: ledger[key] for key in ('status', 'metered_usd', 'unsettled_reserve_usd')}))


if __name__ == '__main__':
    main()
