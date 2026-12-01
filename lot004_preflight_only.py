"""Run the LOT-004 transport and authorization diagnostic without inference."""

import argparse
from hashlib import sha256
from http.server import ThreadingHTTPServer
from io import BytesIO
import os
from pathlib import Path
import re
from secrets import token_hex
from urllib.parse import urlsplit
from zipfile import ZipFile, ZipInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
import requests

import owner_photo_trial_relay as relay
from ebay_sandbox_probe import production_taxonomy
from owner_photo_trial_live import encrypt_evidence
from s1_acceptance import StopRun, durable_report


TAG = 'p094-lotnexo-lot004-preflight-only'
REPOSITORY = 'olegivakh32-sudo/vintage-ua-ebay'
MODEL = 'gpt-6.1-terra'
MODEL_URL = f'https://api.openai.com/v1/models/{MODEL}'
COUNT_URL = 'https://api.openai.com/v1/responses/input_tokens'
OAUTH_URL = 'https://api.ebay.com/identity/v1/oauth2/token'
TAXONOMY_URL = 'https://api.ebay.com/commerce/taxonomy/v1/get_default_category_tree_id'
COUNT_REQUEST = {'model': MODEL, 'input': 'LOTNEXO PREFLIGHT ONLY synthetic token count'}


def check_context(env):
    expected = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': REPOSITORY,
                'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': f'refs/tags/{TAG}',
                'GITHUB_RUN_ATTEMPT': '1', 'ENABLE_LIVE_PUBLISH': '0', 'ALLOW_PAID_AI': '0'}
    if any(env.get(key) != value for key, value in expected.items()):
        raise StopRun('DIAGNOSTIC_CONTEXT_REQUIRED')
    revision, run_id = env.get('GITHUB_SHA', ''), env.get('GITHUB_RUN_ID', '')
    if not re.fullmatch(r'[a-f0-9]{40}', revision) or not re.fullmatch(r'[0-9]{1,20}', run_id):
        raise StopRun('DIAGNOSTIC_REVISION_REQUIRED')
    return {'revision': revision, 'run_id': run_id}


def synthetic_zip():
    payload = BytesIO()
    with ZipFile(payload, 'w') as archive:
        archive.writestr(ZipInfo('lot.json'), b'{"synthetic":true,"purpose":"PREFLIGHT ONLY"}\n')
    return payload.getvalue()


def verify_synthetic_zip(data):
    if data != synthetic_zip():
        raise StopRun('ONLY_THE_SYNTHETIC_ZIP_IS_ACCEPTED')


def synthetic_relay():
    # Use a synthetic fixture on both ends of the existing signed, sealed protocol.
    relay.SEALED_BYTES = len(synthetic_zip()) + 60
    relay.verify_archive = verify_synthetic_zip
    return relay


class FreeDiagnosticTransport:
    def __init__(self, session):
        self.session = session

    def request(self, method, url, **kwargs):
        allowed = {('GET', MODEL_URL), ('POST', COUNT_URL), ('POST', OAUTH_URL), ('GET', TAXONOMY_URL)}
        if (method, url) not in allowed or urlsplit(url).scheme != 'https':
            raise StopRun('DIAGNOSTIC_ENDPOINT_BLOCKED')
        if url == COUNT_URL and kwargs.get('json') != COUNT_REQUEST:
            raise StopRun('DIAGNOSTIC_INPUT_BLOCKED')
        kwargs['allow_redirects'] = False
        return self.session.request(method, url, **kwargs)

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def post(self, url, **kwargs):
        return self.request('POST', url, **kwargs)


def openai_check(config, transport):
    secret = config.get('P094_PILOT_OPENAI_API_KEY', '')
    if not re.fullmatch(r'[\x21-\x7e]+', secret):
        return {'status': 'CREDENTIAL_UNAVAILABLE', 'model': MODEL}
    headers = {'Authorization': 'Bearer ' + secret}
    result = {'status': 'NOT_READY', 'model': MODEL}
    try:
        with transport.get(MODEL_URL, headers=headers, timeout=(4, 12)) as model:
            result['model_http'] = model.status_code
            if model.status_code != 200 or model.json().get('id') != MODEL:
                return result
        with transport.post(COUNT_URL, headers=headers, json=COUNT_REQUEST, timeout=(4, 20)) as count:
            result['token_count_http'] = count.status_code
            if count.status_code == 200:
                tokens = count.json().get('input_tokens')
                if type(tokens) is int and tokens > 0:
                    result.update(status='OK', input_tokens=tokens)
    except (ValueError, AttributeError, requests.RequestException):
        result['status'] = 'CHECK_FAILED'
    return result


def run_check(directory, context):
    data = (directory / 'blind.zip').read_bytes()
    verify_synthetic_zip(data)
    if not (directory / 'input.ready').is_file():
        raise StopRun('SIGNED_TRANSFER_REQUIRED')
    with requests.Session() as session:
        transport = FreeDiagnosticTransport(session)
        openai = openai_check(os.environ, transport)
        taxonomy = production_taxonomy(connect=True, config=os.environ, transport=transport)
    live_transport = 'storage' if os.environ.get('LOTNEXO_LOT004_TRANSFER_URLS') else 'relay'
    ready = openai['status'] == 'OK' and taxonomy['taxonomy'] == 'OK' and live_transport == 'relay'
    report = context | {'kind': 'PREFLIGHT ONLY', 'status': 'READY' if ready else 'NOT READY',
                        'openai': openai, 'ebay': taxonomy, 'synthetic_zip_sha256': sha256(data).hexdigest(),
                        'live_transport': live_transport, 'paid_calls': 0, 'reservation': False}
    durable_report(directory / 'preflight.json', report)
    return 0 if ready else 1


def serve(directory, context):
    transport = synthetic_relay()
    recipient = X25519PrivateKey.generate()
    info = context | {'challenge': token_hex(32), 'recipient': recipient.public_key().public_bytes_raw().hex()}
    operator = Ed25519PublicKey.from_public_bytes(bytes.fromhex(relay.OPERATOR_PUBLIC_KEY))
    handler = transport.make_handler(directory, info, recipient, operator)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        durable_report(directory / 'relay.json', info | {'port': server.server_port})
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('serve', 'check', 'deliver'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    context = check_context(os.environ)
    if args.operation == 'serve':
        serve(args.directory, context)
    elif args.operation == 'check':
        return run_check(args.directory, context)
    else:
        if not (args.directory / 'preflight.json').is_file():
            durable_report(args.directory / 'preflight.json', context | {
                'kind': 'PREFLIGHT ONLY', 'status': 'NOT READY', 'reason': 'DIAGNOSTIC_DID_NOT_COMPLETE',
                'paid_calls': 0, 'reservation': False,
            })
        encrypt_evidence(args.directory, args.directory / 'evidence.enc')
        (args.directory / 'evidence.ready').touch()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
