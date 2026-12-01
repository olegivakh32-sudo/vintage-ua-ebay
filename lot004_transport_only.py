"""Exercise the private relay using only synthetic data and existing keys."""

import argparse
from hashlib import sha256, shake_256
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from zipfile import ZipFile, ZipInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from hold_package import FILE_LIMIT
from owner_photo_transfer import ArchiveSpec, CHUNK_BYTES, checksum
from owner_photo_trial_live import ARCHIVE_BYTES, encrypt_evidence
from owner_photo_trial_relay import OPERATOR_PUBLIC_KEY, make_handler, read_handshake, receive_evidence, send_archive
from s1_acceptance import StopRun, durable_report


TAG = 'p094-lotnexo-lot004-transport-only'
CASES = ('lot-size', '24-max')
INTERRUPT_OFFSET = 4 * CHUNK_BYTES


def create_fixture(path, case):
    names = [f'synthetic/{i:02d}.bin' for i in range(24 if case == '24-max' else 6)]
    empty = BytesIO()
    with ZipFile(empty, 'w') as archive:
        for name in names:
            archive.writestr(ZipInfo(name), b'')
    payload = FILE_LIMIT * len(names) if case == '24-max' else ARCHIVE_BYTES - empty.tell()
    base, remainder = divmod(payload, len(names))
    with ZipFile(path, 'x') as archive:
        for index, name in enumerate(names):
            block = shake_256(name.encode()).digest(CHUNK_BYTES)
            size = base + (remainder if index == 0 else 0)
            with archive.open(ZipInfo(name), 'w') as target:
                while size:
                    length = min(size, len(block))
                    target.write(block[:length])
                    size -= length
    return ArchiveSpec(path.stat().st_size, checksum(path))


def context(config):
    expected = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'olegivakh32-sudo/vintage-ua-ebay',
                'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': f'refs/tags/{TAG}', 'GITHUB_RUN_ATTEMPT': '1',
                'ALLOW_PAID_AI': '0', 'ENABLE_LIVE_PUBLISH': '0'}
    forbidden = ('OPENAI_API_KEY', 'P094_PILOT_OPENAI_API_KEY', 'VINTAGE_EBAY_TAXONOMY_TOKEN',
                 'VINTAGE_EBAY_TAXONOMY_CLIENT_SECRET', 'EBAY_CLIENT_SECRET', 'EBAY_REFRESH_TOKEN',
                 'LOTNEXO_LOT004_RESERVED')
    if any(config.get(key) != value for key, value in expected.items()) or any(config.get(key) for key in forbidden):
        raise StopRun('TRANSPORT_ONLY_CONTEXT_REQUIRED')
    revision, run_id = config.get('GITHUB_SHA', ''), config.get('GITHUB_RUN_ID', '')
    if not re.fullmatch(r'[a-f0-9]{40}', revision) or not re.fullmatch(r'[0-9]{1,20}', run_id):
        raise StopRun('TRANSPORT_ONLY_RUN_ID_REQUIRED')
    return {'revision': revision, 'run_id': run_id}


def serve(directory, case, run):
    with TemporaryDirectory(prefix='transport-fixture-') as temporary:
        spec = create_fixture(Path(temporary) / 'expected.zip', case)
    recipient = X25519PrivateKey.generate()
    info = run | {'challenge': token_hex(32), 'recipient': recipient.public_key().public_bytes_raw().hex()}
    operator = Ed25519PublicKey.from_public_bytes(bytes.fromhex(OPERATOR_PUBLIC_KEY))
    first_block = None

    def progress(message):
        nonlocal first_block
        if first_block is None and message.startswith('relay input committed'):
            first_block = monotonic()
        print(message, flush=True)

    handler = make_handler(directory, info, recipient, operator, spec=spec, progress=progress)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            durable_report(directory / 'relay.json', info | {'port': server.server_port})
            wait_for(directory / 'input.ready', 1100)
            if not spec.matches(directory / 'blind.zip') or first_block is None:
                raise StopRun('TRANSPORT_ONLY_RECEIPT_INVALID')
            elapsed = round(monotonic() - first_block, 3)
            summary = run | {'case': case, 'bytes': spec.size, 'sha256': spec.sha256,
                             'runner_elapsed_s': elapsed, 'paid_calls': 0, 'reservation': False}
            durable_report(directory / 'preflight.json', summary)
            encrypt_evidence(directory, directory / 'evidence.enc')
            (directory / 'evidence.ready').touch()
            wait_for(directory / 'evidence.received', 100)
            print(f'TRANSPORT ONLY {case} {spec.size} bytes verified and result acknowledged', flush=True)
        finally:
            server.shutdown()
            server_thread.join(5)


def wait_for(path, seconds):
    deadline = monotonic() + seconds
    while not path.is_file():
        if monotonic() >= deadline:
            raise StopRun(f'TRANSPORT_ONLY_TIMEOUT {path.name}')
        sleep(0.25)


class ForcedPause(Exception):
    pass


def operate(directory, case, info, signer, evidence_key):
    directory.mkdir(mode=0o700)
    archive = directory / 'synthetic.zip'
    spec = create_fixture(archive, case)
    retries = 0
    resumed_offset = None

    def progress(message):
        nonlocal retries, resumed_offset
        if ' attempt ' in message:
            retries += 1
        if message.startswith('ZIP checkpoint offset '):
            resumed_offset = int(message.split()[3].split('/')[0])
        if not message.startswith('ZIP uploaded '):
            print(message, flush=True)

    def pause_at_confirmed_offset(message):
        progress(message)
        if message.startswith(f'ZIP uploaded {INTERRUPT_OFFSET}/'):
            raise ForcedPause

    started = monotonic()
    interruptions = 0
    if case == '24-max':
        try:
            send_archive(info, signer, archive, spec=spec, progress=pause_at_confirmed_offset)
        except ForcedPause:
            interruptions += 1
        if not interruptions:
            raise StopRun('TRANSPORT_ONLY_PAUSE_NOT_REACHED')
    send_archive(info, signer, archive, spec=spec, progress=progress)
    if interruptions and resumed_offset != INTERRUPT_OFFSET:
        raise StopRun('TRANSPORT_ONLY_DID_NOT_RESUME_AT_CHECKPOINT')
    elapsed = monotonic() - started
    receive_evidence(info, signer, evidence_key, directory / 'result', seconds=100, progress=progress)
    with ZipFile(directory / 'result' / 'evidence.zip') as evidence:
        if evidence.namelist() != ['preflight.json']:
            raise StopRun('TRANSPORT_ONLY_UNEXPECTED_RESULT')
        summary = json.loads(evidence.read('preflight.json'))
    if (summary.get('run_id'), summary.get('revision'), summary.get('case'), summary.get('bytes'),
        summary.get('sha256'), summary.get('paid_calls'), summary.get('reservation')) != (
            info['run_id'], info['revision'], case, spec.size, spec.sha256, 0, False):
        raise StopRun('TRANSPORT_ONLY_UNVERIFIED_RESULT')
    report = summary | {'sender_elapsed_s': round(elapsed, 3), 'bytes_per_second': round(spec.size / elapsed),
                        'total_elapsed_s': round(monotonic() - started, 3), 'retryable_errors': retries,
                        'forced_interruptions': interruptions, 'resumed_offset': resumed_offset, 'acknowledged': True}
    durable_report(directory / 'transport-result.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('serve', 'operate'))
    parser.add_argument('case', choices=CASES)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--handshake', type=Path)
    parser.add_argument('--keys', type=Path)
    parser.add_argument('--run-id')
    parser.add_argument('--revision')
    args = parser.parse_args()
    if args.operation == 'serve':
        serve(args.directory, args.case, context(os.environ))
    else:
        if not all((args.handshake, args.keys, args.run_id, args.revision)):
            parser.error('operate requires --handshake, --keys, --run-id and --revision')
        info = read_handshake(args.handshake, args.run_id, args.revision)
        signer = Ed25519PrivateKey.from_private_bytes((args.keys / 'relay-operator.ed25519').read_bytes())
        report = operate(args.directory, args.case, info, signer, args.keys / 'actions-evidence.x25519')
        print(json.dumps(report, sort_keys=True), flush=True)


if __name__ == '__main__':
    main()
