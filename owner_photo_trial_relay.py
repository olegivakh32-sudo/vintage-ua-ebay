"""Exchange sealed LOT-004 data with its short-lived GitHub runner."""

import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic, sleep

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import requests
from urllib3.exceptions import HTTPError

from owner_photo_transfer import (ArchiveSpec, CHUNK_BYTES, HEX64, checkpoint_size, checksum, seal_file,
                                  unseal_file, write_block)
from owner_photo_trial_live import ARCHIVE_BYTES, ARCHIVE_SHA, decrypt_evidence, protected_revision, verify_archive
from s1_acceptance import StopRun, durable_report


OPERATOR_PUBLIC_KEY = 'ec698ebc97367c9b6972fb759c0df8d5449cab301ff3db3e4700ffca4c9f0897'
DOMAIN = 'LOTNEXO-LOT004-RELAY-1'
INPUT_CONTEXT = b'LOTNEXO-LOT004-INPUT-1'
MAX_EVIDENCE = 64 * 1024 * 1024
PROBE = b'LOT004 relay transfer check'
TRANSFER_TIMEOUT = (7, 20)
TRANSFER_ATTEMPTS = 3


def signed_message(info, method, path, digest):
    return '\n'.join((DOMAIN, info['revision'], info['run_id'], info['challenge'], method, path, digest)).encode()


def verify_request(operator, info, method, path, digest, signature):
    if not HEX64.fullmatch(digest) or not re.fullmatch(r'[0-9a-f]{128}', signature):
        return False
    try:
        operator.verify(bytes.fromhex(signature), signed_message(info, method, path, digest))
        return True
    except InvalidSignature:
        return False


def _input_key(shared_secret, challenge):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(challenge),
                info=INPUT_CONTEXT).derive(shared_secret)


def seal_archive(archive, info):
    verify_archive(archive)
    sender = X25519PrivateKey.generate()
    shared = sender.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(info['recipient'])))
    nonce = os.urandom(12)
    return (sender.public_key().public_bytes_raw() + nonce +
            AESGCM(_input_key(shared, info['challenge'])).encrypt(nonce, archive, INPUT_CONTEXT))


def unseal_archive(wire, recipient, info):
    shared = recipient.exchange(X25519PublicKey.from_public_bytes(wire[:32]))
    archive = AESGCM(_input_key(shared, info['challenge'])).decrypt(wire[32:44], wire[44:], INPUT_CONTEXT)
    verify_archive(archive)
    return archive


def make_handler(directory, info, recipient, operator, *, spec=None, progress=None):
    spec = spec or ArchiveSpec(ARCHIVE_BYTES, ARCHIVE_SHA)
    lock = Lock()
    staged = directory / 'input.part'
    claim = directory / 'input.claim.json'
    ready = directory / 'input.ready'
    archive = directory / 'blind.zip'
    evidence = directory / 'evidence.enc'
    evidence_manifest = None

    def result_manifest():
        nonlocal evidence_manifest
        if evidence_manifest is None:
            size = evidence.stat().st_size
            if not 0 < size <= MAX_EVIDENCE:
                raise ValueError('Invalid result size')
            evidence_manifest = {'bytes': size, 'sha256': checksum(evidence)}
        return evidence_manifest

    def notice(message):
        if progress:
            progress(message)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(25)

        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                notice('relay connection closed by peer')

        def reply(self, code, data=b''):
            self.send_response(code)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Cache-Control', 'no-store')
            if code >= 400:
                # Authentication or length can be rejected before reading a body.
                self.close_connection = True
                self.send_header('Connection', 'close')
            try:
                self.end_headers()
                if data:
                    self.wfile.write(data)
            except OSError:
                self.close_connection = True
                notice(f'relay response interrupted {self.command} {self.path}')

        def dispatch(self):
            action = self.command, self.path
            offset = None
            actions = {('POST', '/probe'): len(PROBE), ('PUT', '/input/manifest'): 64,
                       ('GET', '/input/state'): 0, ('POST', '/input/finish'): 64,
                       ('GET', '/result/state'): 0, ('POST', '/ack'): 64}
            expected = actions.get(action)
            if expected is None and (match := re.fullmatch(r'/(input|result)/([0-9]{1,10})', self.path)):
                offset = int(match[2])
                if offset % CHUNK_BYTES == 0:
                    if self.command == 'PUT' and match[1] == 'input' and offset < spec.sealed_size:
                        expected = min(CHUNK_BYTES, spec.sealed_size - offset)
                    elif self.command == 'GET' and match[1] == 'result':
                        expected = 0
            if expected is None:
                return self.reply(404)
            digest = self.headers.get('X-LOTNEXO-DIGEST') or ''
            signature = self.headers.get('X-LOTNEXO-SIGNATURE') or ''
            if not verify_request(operator, info, self.command, self.path, digest, signature):
                return self.reply(401)
            if self.headers.get('Content-Length', '0') != str(expected):
                return self.reply(400)
            try:
                data = self.rfile.read(expected) if expected else b''
            except OSError:
                self.close_connection = True
                notice(f'relay body interrupted {self.command} {self.path}')
                return
            if len(data) != expected:
                notice(f'relay body incomplete {self.command} {self.path}')
                return self.reply(408)
            if sha256(data).hexdigest() != digest:
                return self.reply(400)
            if action == ('POST', '/probe'):
                if data != PROBE:
                    return self.reply(400)
                (directory / 'probe.verified').touch()
                notice('relay signed probe verified')
                return self.reply(200, data)
            try:
                with lock:
                    if self.path.startswith('/input/'):
                        return self.input(action, offset, data)
                    return self.result(action, offset, data)
            except (ValueError, InvalidTag, StopRun, OSError) as error:
                notice(f'relay rejected {self.command} {self.path} ({type(error).__name__})')
                return self.reply(400)

        def input(self, action, offset, data):
            if not (directory / 'probe.verified').exists():
                return self.reply(412)
            expected_hash = json.loads(claim.read_text())['sha256'] if claim.exists() else None
            received = checkpoint_size(staged, spec.sealed_size)
            if action == ('GET', '/input/state'):
                state = {'sha256': expected_hash, 'bytes': received, 'verified': ready.exists()}
                if state['verified']:
                    state['archive_sha256'] = spec.sha256
                return self.reply(200, json.dumps(state).encode())
            if action == ('PUT', '/input/manifest'):
                digest = data.decode('ascii')
                if not HEX64.fullmatch(digest):
                    return self.reply(400)
                if expected_hash and digest != expected_hash:
                    return self.reply(409)
                if not expected_hash:
                    durable_report(claim, {'sha256': digest})
                return self.reply(204)
            if not expected_hash:
                return self.reply(412)
            if action == ('POST', '/input/finish'):
                if data != expected_hash.encode() or received != spec.sealed_size:
                    return self.reply(409)
                if not ready.exists():
                    if checksum(staged) != expected_hash:
                        raise StopRun('PRIVATE_CIPHERTEXT_CHECKSUM_MISMATCH')
                    if archive.exists():
                        if not spec.matches(archive):
                            raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')
                    else:
                        def key_for(sender):
                            shared = recipient.exchange(X25519PublicKey.from_public_bytes(sender))
                            return _input_key(shared, info['challenge'])

                        unseal_file(staged, archive, spec, key_for, INPUT_CONTEXT)
                    durable_report(ready, {'bytes': spec.size, 'sha256': spec.sha256})
                    notice(f'relay archive SHA-256 verified ({spec.size} bytes)')
                return self.reply(204)
            if offset > received:
                return self.reply(409)
            if offset < received:
                with staged.open('rb') as stream:
                    stream.seek(offset)
                    return self.reply(204 if stream.read(len(data)) == data else 409)
            write_block(staged, offset, data)
            notice(f'relay input committed {offset + len(data)}/{spec.sealed_size} bytes')
            return self.reply(204)

        def result(self, action, offset, data):
            if not (directory / 'evidence.ready').exists():
                return self.reply(404)
            manifest = result_manifest()
            if action == ('GET', '/result/state'):
                return self.reply(200, json.dumps(manifest).encode())
            if action == ('POST', '/ack'):
                if data != manifest['sha256'].encode():
                    return self.reply(400)
                (directory / 'evidence.received').touch()
                notice('relay encrypted result acknowledged')
                return self.reply(204)
            if offset >= manifest['bytes']:
                return self.reply(416)
            with evidence.open('rb') as stream:
                stream.seek(offset)
                return self.reply(200, stream.read(CHUNK_BYTES))

        do_GET = do_POST = do_PUT = dispatch

    return Handler


def serve(directory, handshake):
    revision = protected_revision(os.environ)
    run_id = os.environ.get('GITHUB_RUN_ID', '')
    if not re.fullmatch(r'[0-9]{1,20}', run_id):
        raise StopRun('ACTIONS_RUN_ID_REQUIRED')
    recipient = X25519PrivateKey.generate()
    operator = Ed25519PublicKey.from_public_bytes(bytes.fromhex(OPERATOR_PUBLIC_KEY))
    info = {'revision': revision, 'run_id': run_id, 'challenge': token_hex(32),
            'recipient': recipient.public_key().public_bytes_raw().hex()}
    handler = make_handler(directory, info, recipient, operator, progress=lambda message: print(message, flush=True))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        durable_report(handshake, info | {'port': server.server_port})
        server.serve_forever()


def read_handshake(path, run_id, revision):
    info = json.loads(path.read_bytes())
    if (info.get('run_id') != run_id or info.get('revision') != revision
            or not HEX64.fullmatch(info.get('challenge', '')) or not HEX64.fullmatch(info.get('recipient', ''))
            or not re.fullmatch(r'https://[a-z0-9-]{8,}\.app\.lhr\.life', info.get('url', ''))):
        raise StopRun('RUNNER_HANDSHAKE_MISMATCH')
    return info


def call_relay(info, signer, method, path, data=b''):
    digest = sha256(data).hexdigest()
    signature = signer.sign(signed_message(info, method, path, digest)).hex()
    headers = {'X-LOTNEXO-DIGEST': digest, 'X-LOTNEXO-SIGNATURE': signature, 'Accept-Encoding': 'identity'}
    return info.get('session', requests).request(method, info['url'] + path, headers=headers, data=data,
                                                 timeout=TRANSFER_TIMEOUT, allow_redirects=False, stream=True)


def transfer_request(info, signer, method, path, data=b'', *, status=200, max_bytes=0, progress=None):
    """Retry only idempotent transport requests, including ambiguous acknowledgments."""
    for attempt in range(1, TRANSFER_ATTEMPTS + 1):
        try:
            if signer is None:
                response = info.get('session', requests).get(info['url'] + path, timeout=TRANSFER_TIMEOUT,
                                                             allow_redirects=False, stream=True)
            else:
                response = call_relay(info, signer, method, path, data)
            with response as reply:
                if reply.status_code == status:
                    body = reply.raw.read(max_bytes + 1) if max_bytes else b''
                    if len(body) > max_bytes:
                        raise StopRun(f'RELAY_RESPONSE_SIZE_INVALID {method} {path}')
                    return body
                if reply.status_code == 404 and path == '/result/state' and signer is not None:
                    return None
                if reply.status_code not in (408, 429, 502, 503, 504):
                    raise StopRun(f'RELAY_REJECTED {method} {path} HTTP_{reply.status_code}')
                reason = f'HTTP_{reply.status_code}'
        except (requests.RequestException, HTTPError, OSError) as error:
            reason = type(error).__name__
        if progress:
            progress(f'{method} {path} attempt {attempt}/{TRANSFER_ATTEMPTS}: {reason}')
        if attempt != TRANSFER_ATTEMPTS:
            sleep(attempt)
    raise StopRun(f'RELAY_TRANSFER_INTERRUPTED {method} {path} {reason}')


def send_archive(info, signer, archive, *, spec=None, progress=None):
    spec = spec or ArchiveSpec(ARCHIVE_BYTES, ARCHIVE_SHA)
    if not spec.matches(archive):
        raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')
    with requests.Session() as session:
        upload_archive(info | {'session': session}, signer, archive, spec, progress)


def upload_archive(info, signer, archive, spec, progress):
    transfer_request(info, None, 'GET', '/result/state', status=401, progress=progress)
    if progress:
        progress('Anonymous access denied')
    probe = transfer_request(info, signer, 'POST', '/probe', PROBE, max_bytes=len(PROBE), progress=progress)
    if probe != PROBE:
        raise StopRun('RELAY_AUTHORIZED_PROBE_FAILED')
    if progress:
        progress('Signed relay probe verified')
    scope = '\n'.join(info[key] for key in ('revision', 'run_id', 'challenge', 'recipient'))
    checkpoint = archive.parent / f'.relay-{sha256(scope.encode()).hexdigest()[:24]}.sealed'
    if not checkpoint.exists():
        sender = X25519PrivateKey.generate()
        shared = sender.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(info['recipient'])))
        seal_file(archive, checkpoint, spec, sender.public_key().public_bytes_raw(),
                  _input_key(shared, info['challenge']), os.urandom(12), INPUT_CONTEXT)
    if checkpoint.stat().st_size != spec.sealed_size:
        raise StopRun('RELAY_LOCAL_CHECKPOINT_INVALID')
    digest = checksum(checkpoint)
    if progress:
        progress(f'ZIP checkpoint ready ({spec.size} bytes)')
    transfer_request(info, signer, 'PUT', '/input/manifest', digest.encode(), status=204, progress=progress)
    state = json.loads(transfer_request(info, signer, 'GET', '/input/state', max_bytes=512, progress=progress))
    offset = state.get('bytes')
    if (state.get('sha256') != digest or type(offset) is not int or not 0 <= offset <= spec.sealed_size
            or (offset != spec.sealed_size and offset % CHUNK_BYTES)):
        raise StopRun('RELAY_UPLOADED_OFFSET_INVALID')
    if progress:
        progress(f'ZIP checkpoint offset {offset}/{spec.sealed_size} bytes')
    with checkpoint.open('rb') as source:
        source.seek(offset)
        while offset < spec.sealed_size:
            block = source.read(CHUNK_BYTES)
            transfer_request(info, signer, 'PUT', f'/input/{offset}', block, status=204, progress=progress)
            offset += len(block)
            if progress:
                progress(f'ZIP uploaded {offset}/{spec.sealed_size} bytes')
    transfer_request(info, signer, 'POST', '/input/finish', digest.encode(), status=204, progress=progress)
    state = json.loads(transfer_request(info, signer, 'GET', '/input/state', max_bytes=512, progress=progress))
    if state != {'sha256': digest, 'bytes': spec.sealed_size, 'verified': True, 'archive_sha256': spec.sha256}:
        raise StopRun('RELAY_ARCHIVE_RECEIPT_MISMATCH')
    if progress:
        progress(f'ZIP received and SHA-256 verified ({spec.size} bytes)')


def receive_evidence(info, signer, encryption_key, output, *, seconds, progress=None):
    with requests.Session() as session:
        download_evidence(info | {'session': session}, signer, encryption_key, output, seconds, progress)


def download_evidence(info, signer, encryption_key, output, seconds, progress):
    deadline = monotonic() + seconds
    while True:
        manifest = transfer_request(info, signer, 'GET', '/result/state', max_bytes=256, progress=progress)
        if manifest is not None:
            break
        if monotonic() >= deadline:
            raise StopRun('RELAY_EVIDENCE_UNAVAILABLE')
        sleep(min(5, max(0, deadline - monotonic())))
    data = json.loads(manifest)
    size, digest = data.get('bytes'), data.get('sha256')
    if (type(size) is not int or not 0 < size <= MAX_EVIDENCE
            or not isinstance(digest, str) or not HEX64.fullmatch(digest)):
        raise StopRun('RELAY_EVIDENCE_MANIFEST_INVALID')
    output.mkdir(mode=0o700, exist_ok=True)
    checkpoint = output / 'evidence.part'
    receipt = output / 'evidence.receipt.json'
    if receipt.exists() and json.loads(receipt.read_bytes()) != data:
        raise StopRun('RELAY_EVIDENCE_CHANGED')
    durable_report(receipt, data)
    encrypted = output / 'evidence.enc'
    if not encrypted.exists():
        offset = checkpoint_size(checkpoint, size)
        while offset < size:
            block_size = min(CHUNK_BYTES, size - offset)
            block = transfer_request(info, signer, 'GET', f'/result/{offset}', max_bytes=block_size, progress=progress)
            if len(block) != block_size:
                raise StopRun(f'RELAY_EVIDENCE_BLOCK_INCOMPLETE {offset}')
            write_block(checkpoint, offset, block)
            offset += len(block)
            if progress:
                progress(f'Result downloaded {offset}/{size} bytes')
        if checksum(checkpoint) != digest:
            raise StopRun('RELAY_EVIDENCE_CHECKSUM_MISMATCH')
        os.replace(checkpoint, encrypted)
    if encrypted.stat().st_size != size or checksum(encrypted) != digest:
        raise StopRun('RELAY_EVIDENCE_CHECKSUM_MISMATCH')
    with TemporaryDirectory(dir=output, prefix='.decrypted-') as temporary:
        decoded = Path(temporary) / 'evidence.zip'
        decrypt_evidence(encrypted, encryption_key, decoded)
        os.replace(decoded, output / 'evidence.zip')
    transfer_request(info, signer, 'POST', '/ack', digest.encode(), status=204, progress=progress)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('handshake', type=Path)
    parser.add_argument('--resume', choices=('upload', 'result'))
    parser.add_argument('--run-id')
    parser.add_argument('--revision')
    args = parser.parse_args()
    if not args.resume:
        return serve(args.directory, args.handshake)
    if not re.fullmatch(r'[0-9]{1,20}', args.run_id or '') or not re.fullmatch(r'[a-f0-9]{40}', args.revision or ''):
        parser.error('--resume requires the existing numeric run ID and a 40-character revision')
    info = read_handshake(args.handshake, args.run_id, args.revision)
    signer = Ed25519PrivateKey.from_private_bytes((args.directory / 'relay-operator.ed25519').read_bytes())

    def progress(message):
        print(message, flush=True)

    if args.resume == 'upload':
        send_archive(info, signer, args.directory / 'LOT-004-acceptance.zip', progress=progress)
    else:
        receive_evidence(info, signer, args.directory / 'actions-evidence.x25519',
                         args.directory / f'github-results-{args.run_id}', seconds=120, progress=progress)


if __name__ == '__main__':
    main()
