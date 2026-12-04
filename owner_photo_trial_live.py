"""Run the approved LOT-004 trial once in the protected GitHub environment."""

import argparse
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

from PIL import Image
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import requests

from blind_live_pilot import free_preflight
from ebay_sandbox_probe import production_taxonomy, production_taxonomy_token
from owner_photo_supabase import deliver_result, fetch_input, probe_output
from owner_photo_transfer import ArchiveSpec
from owner_photo_trial import CAP, RATES_EXPIRE, TERRA, OwnerPhotoBudget, verified_inputs
from s1_acceptance import StopRun, durable_report, run_lots
from terra_live_plan import REPOSITORY, taxonomy_ready


APPROVAL = 'lot-004-20261201'
TAG = 'refs/tags/p094-lotnexo-lot004-093-r2'
TRANSFER_SECRET = 'LOTNEXO_LOT004_TRANSFER_URLS'
ARCHIVE_SHA = '065dbd6f818425bd2dcb19955c566f16d00e7272999e5bfa9a7313be1392ef43'
ARCHIVE_BYTES = 16_926_770
EVIDENCE_PUBLIC_KEY = 'c4c1e81f0b678de3e2d06a4125c7cdf7cc6a2a145d6ad708906fbff73a328c7b'
EVIDENCE_MAGIC = b'LOTNEXO-LOT004-EVIDENCE-1\0'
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
            or config.get('ALLOW_PAID_AI') != '0' or config.get('RENDER')):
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


def protected_revision(config, *, execute=False):
    revision = config.get('GITHUB_SHA', '')
    if (config.get('GITHUB_ACTIONS') != 'true' or config.get('GITHUB_REPOSITORY') != REPOSITORY
            or config.get('GITHUB_EVENT_NAME') != 'push' or config.get('GITHUB_REF') != TAG
            or config.get('GITHUB_RUN_ATTEMPT') != '1' or not re.fullmatch(r'[a-f0-9]{40}', revision)
            or (execute and config.get('LOTNEXO_LOT004_RESERVED') != revision)):
        raise StopRun('EXACT_TAG_OR_RESERVATION_REQUIRED')
    return revision


def verify_archive(data):
    if len(data) != ARCHIVE_BYTES or sha256(data).hexdigest() != ARCHIVE_SHA:
        raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')


def _require_https_url(url):
    if not isinstance(url, str):
        raise StopRun('SIGNED_HTTPS_URL_INVALID')
    address = urlsplit(url)
    if (address.scheme != 'https' or not address.hostname or address.username is not None
            or address.fragment or any(char.isspace() for char in url)):
        raise StopRun('SIGNED_HTTPS_URL_INVALID')
    return address.hostname, unquote(address.path)


def transfer_urls(config):
    urls = json.loads(config.get(TRANSFER_SECRET) or '{}')
    if not isinstance(urls, dict) or set(urls) != {'read_url', 'write_url'}:
        raise StopRun('PRIVATE_TRANSFER_URLS_REQUIRED')
    if _require_https_url(urls['read_url']) == _require_https_url(urls['write_url']):
        raise StopRun('PRIVATE_INPUT_AND_OUTPUT_MUST_DIFFER')
    return urls


def require_private_object(url):
    address = urlsplit(url)
    if not address.query:
        raise StopRun('SIGNED_HTTPS_QUERY_REQUIRED')
    unsigned = address._replace(query='').geturl()
    with requests.head(unsigned, timeout=(4, 12), allow_redirects=False) as reply:
        if reply.status_code not in (401, 403, 404):
            raise StopRun('ANONYMOUS_OBJECT_ACCESS_NOT_BLOCKED')


def fetch_private_archive(url, archive):
    _require_https_url(url)
    with requests.get(url, timeout=(5, 15), allow_redirects=False, stream=True) as reply:
        if reply.status_code != 200:
            raise StopRun('PRIVATE_ARCHIVE_DOWNLOAD_FAILED')
        data = bytearray()
        for part in reply.iter_content(256 * 1024):
            data.extend(part)
            if len(data) > ARCHIVE_BYTES:
                raise StopRun('PRIVATE_ARCHIVE_SIZE_MISMATCH')
    verify_archive(data)
    with archive.open('xb') as output:
        output.write(data)


def reserve(directory, seal, revision, *, maximum=CAP):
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
        **seal, 'revision': revision, 'approved_usd': str(APPROVED_USD), 'maximum_reserve_usd': str(maximum),
    })
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return run


def execute(archive, directory, revision, *, expected_sha=ARCHIVE_SHA, selection=None, reserve_paid=None, full_frames_only=False):
    if (directory / APPROVAL).exists():
        raise StopRun('LOT_004_APPROVAL_ALREADY_RESERVED')
    receipt = json.loads((directory / 'preflight.json').read_bytes())
    if (revision != receipt.get('revision') or expected_sha != receipt.get('archive_sha256')
            or not taxonomy_ready(receipt.get('taxonomy'))):
        raise StopRun('PREFLIGHT_RECEIPT_MISMATCH')
    with TemporaryDirectory(prefix='lot004-') as temporary:
        seal, photos = seal_lot(archive, expected_sha, Path(temporary))
        # The receipt was written by the prior free preflight on this same runner.
        secret = os.environ['P094_PILOT_OPENAI_API_KEY']
        token = production_taxonomy_token(os.environ)
        if not token or not re.fullmatch(r'[\x21-\x7e]+', secret):
            raise StopRun('PILOT_CREDENTIALS_UNAVAILABLE')
        if (CAP > APPROVED_USD or datetime.now(ZoneInfo('Europe/Kyiv')).date() >= RATES_EXPIRE
                or os.environ.get('ENABLE_LIVE_PUBLISH') != '0' or os.environ.get('ALLOW_PAID_AI') != '0'):
            raise StopRun('BUDGET_GATE_CLOSED')
        maximum = CAP if reserve_paid is None else APPROVED_USD
        run = reserve(directory, seal | (selection or {}), revision, maximum=maximum)
        if reserve_paid is None:
            budget = OwnerPhotoBudget(run / 'evidence', revision, seal, taxonomy_token=token)
        else:
            from owner_photo_adaptive import AdaptiveOwnerPhotoBudget

            budget = AdaptiveOwnerPhotoBudget(run / 'evidence', revision, seal,
                                             reserve_paid=reserve_paid, taxonomy_token=token, full_frames_only=full_frames_only)
        budget.hold_directory = run / 'hold'
        budget.hold_directory.mkdir(mode=0o700)

        import app

        app.OPENAI_API_KEY = secret
        run_lots(budget, {LOT: photos}, run / 'evidence')
        ledger = json.loads(budget.path.read_bytes())
        from owner_lot_pipeline import review

        card_path = budget.path.parent / f'{LOT}-card.json'
        if card_path.is_file():
            card = json.loads(card_path.read_bytes())
            report = review(card, ledger) | {'selection': selection}
            durable_report(budget.path.parent / 'commercial-review.json', report)
        return ledger


def _transfer_key(shared_secret, context):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context).derive(shared_secret)


def _encrypt(data, recipient, context):
    sender = X25519PrivateKey.generate()
    shared = sender.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(recipient)))
    nonce = os.urandom(12)
    header = context + sender.public_key().public_bytes_raw() + nonce
    return header + AESGCM(_transfer_key(shared, context)).encrypt(nonce, data, header)


def _decrypt(encrypted, key, context):
    start, end = len(context), len(context) + 32
    if not encrypted.startswith(context) or len(encrypted) <= end + 12:
        raise ValueError('Invalid transfer header')
    shared = key.exchange(X25519PublicKey.from_public_bytes(encrypted[start:end]))
    return AESGCM(_transfer_key(shared, context)).decrypt(encrypted[end:end + 12], encrypted[end + 12:],
                                                         encrypted[:end + 12])


def evidence_archive(directory):
    payload = BytesIO()
    paths = [directory / name for name in ('intake.json', 'preflight.json', 'pilot.log', 'stop.json')]
    paths.extend(sorted((directory / APPROVAL).rglob('*')))
    with ZipFile(payload, 'w', compression=ZIP_DEFLATED) as archive:
        for path in paths:
            if path.is_file() and not path.is_symlink():
                archive.write(path, path.relative_to(directory).as_posix())
    return payload.getvalue()


def encrypt_evidence(directory, destination, recipient=EVIDENCE_PUBLIC_KEY):
    destination.write_bytes(_encrypt(evidence_archive(directory), recipient, EVIDENCE_MAGIC))


def decrypt_evidence(source, key_file, destination):
    key = X25519PrivateKey.from_private_bytes(key_file.read_bytes())
    data = _decrypt(source.read_bytes(), key, EVIDENCE_MAGIC)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as output:
        output.write(data)


def send_private_evidence(url, source):
    _require_https_url(url)
    with source.open('rb') as payload, requests.put(
        url, data=payload, timeout=(5, 30), allow_redirects=False,
    ) as reply:
        if reply.status_code not in (200, 201, 204):
            raise StopRun('PRIVATE_EVIDENCE_UPLOAD_FAILED')


def storage_operation(mode, directory, revision, config):
    plan = json.loads(config.get(TRANSFER_SECRET) or '{}')
    if isinstance(plan, dict) and plan.get('provider') == 'supabase-v1':
        spec = ArchiveSpec(ARCHIVE_BYTES, ARCHIVE_SHA)
        if mode == 'fetch':
            fetch_input(plan, spec, directory / 'blind.zip')
        elif mode == 'probe':
            probe_output(plan, spec)
        else:
            run_id = config.get('GITHUB_RUN_ID', '')
            if not re.fullmatch(r'[0-9]{1,20}', run_id):
                raise StopRun('ACTIONS_RUN_ID_REQUIRED')
            destination = directory / 'evidence.enc'
            if not destination.exists():
                encrypt_evidence(directory, destination)
            deliver_result(plan, spec, destination, run_id, revision)
        return

    urls = transfer_urls(config)
    if mode == 'fetch':
        source = urls['read_url']
        require_private_object(source)
        fetch_private_archive(source, directory / 'blind.zip')
    elif mode in ('probe', 'deliver'):
        destination = directory / 'evidence.enc'
        encrypt_evidence(directory, destination)
        target = urls['write_url']
        if mode == 'deliver':
            require_private_object(target)
        send_private_evidence(target, destination)
        if mode == 'probe':
            require_private_object(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('fetch', 'probe', 'preflight', 'execute', 'deliver', 'relay-evidence'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    directory = args.directory
    archive = directory / 'blind.zip'
    try:
        revision = protected_revision(os.environ, execute=args.mode == 'execute')
        if args.mode in ('fetch', 'probe', 'deliver'):
            storage_operation(args.mode, directory, revision, os.environ)
        elif args.mode == 'relay-evidence':
            encrypt_evidence(directory, directory / 'evidence.enc')
            (directory / 'evidence.ready').touch()
        elif args.mode == 'preflight':
            from owner_lot_pipeline import intake

            intake_report = intake(archive, lot=LOT, expected_sha=ARCHIVE_SHA, photo_count=PHOTO_COUNT)
            durable_report(directory / 'intake.json', intake_report)
            report, _, _ = preflight(os.environ, datetime.now(ZoneInfo('Europe/Kyiv')).date())
            durable_report(directory / 'preflight.json', report | {'revision': revision, 'archive_sha256': ARCHIVE_SHA})
        else:
            execute(archive, directory, revision)
    except (StopRun, OSError, ValueError, TypeError, BadZipFile, KeyError, InvalidTag, Image.DecompressionBombError,
            requests.RequestException) as error:
        reason = str(error) if isinstance(error, StopRun) else 'LOT_004_STOPPED_CHECK_PRIVATE_RECEIPTS'
        if args.mode != 'deliver' and directory.is_dir():
            durable_report(directory / 'stop.json', {'stage': args.mode, 'reason': reason})
        parser.exit(1, f'{reason}\n')


if __name__ == '__main__':
    main()
