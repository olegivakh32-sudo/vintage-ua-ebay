"""Exchange sealed LOT-004 data with its short-lived GitHub runner."""

import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from time import monotonic, sleep

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import requests

from owner_photo_trial_live import ARCHIVE_BYTES, decrypt_evidence, protected_revision, verify_archive
from s1_acceptance import StopRun, durable_report


OPERATOR_PUBLIC_KEY = 'ec698ebc97367c9b6972fb759c0df8d5449cab301ff3db3e4700ffca4c9f0897'
DOMAIN = 'LOTNEXO-LOT004-RELAY-1'
INPUT_CONTEXT = b'LOTNEXO-LOT004-INPUT-1'
SEALED_BYTES = ARCHIVE_BYTES + 32 + 12 + 16
MAX_EVIDENCE = 64 * 1024 * 1024
PROBE = b'LOT004 relay transfer check'
HEX64 = re.compile(r'[0-9a-f]{64}')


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


def _cipher(shared_secret, challenge):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(challenge),
               info=INPUT_CONTEXT).derive(shared_secret)
    return AESGCM(key)


def seal_archive(archive, info):
    verify_archive(archive)
    sender = X25519PrivateKey.generate()
    shared = sender.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(info['recipient'])))
    nonce = os.urandom(12)
    return (sender.public_key().public_bytes_raw() + nonce +
            _cipher(shared, info['challenge']).encrypt(nonce, archive, INPUT_CONTEXT))


def unseal_archive(wire, recipient, info):
    shared = recipient.exchange(X25519PublicKey.from_public_bytes(wire[:32]))
    archive = _cipher(shared, info['challenge']).decrypt(wire[32:44], wire[44:], INPUT_CONTEXT)
    verify_archive(archive)
    return archive


def make_handler(directory, info, recipient, operator):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(25)

        def reply(self, code, data=b''):
            self.send_response(code)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            if data:
                self.wfile.write(data)

        def dispatch(self):
            actions = {('POST', '/probe'): len(PROBE), ('PUT', '/input'): SEALED_BYTES,
                       ('GET', '/result'): 0, ('POST', '/ack'): 64}
            expected = actions.get((self.command, self.path))
            if expected is None:
                return self.reply(404)
            digest = self.headers.get('X-LOTNEXO-DIGEST') or ''
            signature = self.headers.get('X-LOTNEXO-SIGNATURE') or ''
            if not verify_request(operator, info, self.command, self.path, digest, signature):
                return self.reply(401)
            if self.headers.get('Content-Length', '0') != str(expected):
                return self.reply(400)
            data = self.rfile.read(expected) if expected else b''
            if len(data) != expected or sha256(data).hexdigest() != digest:
                return self.reply(400)
            if self.path == '/probe':
                if data != PROBE:
                    return self.reply(400)
                (directory / 'probe.verified').touch()
                return self.reply(200, data)
            if self.path == '/input':
                if not (directory / 'probe.verified').exists():
                    return self.reply(412)
                try:
                    archive = unseal_archive(data, recipient, info)
                    with (directory / 'blind.zip').open('xb') as target:
                        target.write(archive)
                        target.flush()
                        os.fsync(target.fileno())
                except (ValueError, InvalidTag, StopRun):
                    return self.reply(400)
                except FileExistsError:
                    return self.reply(409)
                (directory / 'input.ready').touch()
                return self.reply(204)
            if not (directory / 'evidence.ready').exists():
                return self.reply(404)
            evidence = directory / 'evidence.enc'
            if not 0 < evidence.stat().st_size <= MAX_EVIDENCE:
                return self.reply(413)
            encrypted = evidence.read_bytes()
            if self.path == '/result':
                return self.reply(200, encrypted)
            if data != sha256(encrypted).hexdigest().encode():
                return self.reply(400)
            (directory / 'evidence.received').touch()
            return self.reply(204)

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
    handler = make_handler(directory, info, recipient, operator)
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
    return requests.request(method, info['url'] + path, headers=headers, data=data, timeout=(7, 50),
                            allow_redirects=False, stream=True)


def send_archive(info, signer, archive):
    with requests.get(info['url'] + '/result', timeout=(7, 15), allow_redirects=False, stream=True) as denied:
        if denied.status_code != 401:
            raise StopRun('RELAY_ANONYMOUS_PROBE_FAILED')
    with call_relay(info, signer, 'POST', '/probe', PROBE) as probe:
        if probe.status_code != 200 or probe.raw.read(len(PROBE) + 1) != PROBE:
            raise StopRun('RELAY_AUTHORIZED_PROBE_FAILED')
    with call_relay(info, signer, 'PUT', '/input', seal_archive(archive.read_bytes(), info)) as accepted:
        if accepted.status_code != 204:
            raise StopRun('RELAY_INPUT_NOT_ACCEPTED')


def receive_evidence(info, signer, encryption_key, output, *, seconds):
    deadline = monotonic() + seconds
    while True:
        with call_relay(info, signer, 'GET', '/result') as result:
            if result.status_code == 200:
                data = result.raw.read(MAX_EVIDENCE + 1)
                if not 0 < len(data) <= MAX_EVIDENCE:
                    raise StopRun('RELAY_EVIDENCE_SIZE_INVALID')
                break
            if result.status_code != 404 or monotonic() >= deadline:
                raise StopRun('RELAY_EVIDENCE_UNAVAILABLE')
        sleep(5)
    output.mkdir(mode=0o700)
    with (output / 'evidence.enc').open('xb') as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    decrypt_evidence(output / 'evidence.enc', encryption_key, output / 'evidence.zip')
    with call_relay(info, signer, 'POST', '/ack', sha256(data).hexdigest().encode()) as accepted:
        if accepted.status_code != 204:
            raise StopRun('RELAY_EVIDENCE_ACK_NOT_ACCEPTED')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('handshake', type=Path)
    args = parser.parse_args()
    serve(args.directory, args.handshake)


if __name__ == '__main__':
    main()
