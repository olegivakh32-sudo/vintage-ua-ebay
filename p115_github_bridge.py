"""Private, count-only bridge for the existing GitHub Actions environment."""
from base64 import urlsafe_b64decode
from datetime import datetime, timezone
import gzip
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic, time
from uuid import uuid4
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import requests

from p115_cloud_queue import CloudQueue
from p115_hybrid import Prepared, priced_receipt, require_rate_check
from s1_acceptance import StopRun

REPO = 'olegivakh32-sudo/vintage-ua-ebay'
REF = 'refs/heads/p115-permanent-automation'
ENVIRONMENT = 'p094-vision-pilot'
WORKFLOW = 'lotnexo-managed-transport.yml'
WORKFLOW_ID = 441387055
LOG = logging.getLogger(__name__)
REVIEWED_RATES_DIR = Path(__file__).parent / 'deploy/p115/rates'
ISSUER = 'https://token.actions.githubusercontent.com'
AUDIENCE = 'lotnexo-p115-count'
SUBJECT = 'repo:olegivakh32-sudo@326086844/vintage-ua-ebay@1360288723:environment:' + ENVIRONMENT


def decode(value):
    return urlsafe_b64decode(value + '=' * (-len(value) % 4))


def github_identity(token, revision):
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,12000}', token):
        raise ValueError('Invalid credential')
    head, body, signature = token.split('.')
    header, claims = json.loads(decode(head)), json.loads(decode(body))
    if not isinstance(header, dict) or not isinstance(claims, dict) or header.get('alg') != 'RS256':
        raise ValueError('Invalid algorithm')
    with requests.get(ISSUER + '/.well-known/jwks', timeout=(4, 8), allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError('GitHub identity unavailable')
        jwk, = [key for key in response.json()['keys'] if key['kid'] == header['kid'] and key['kty'] == 'RSA']
    rsa.RSAPublicNumbers(int.from_bytes(decode(jwk['e']), 'big'),
                         int.from_bytes(decode(jwk['n']), 'big')).public_key().verify(
        decode(signature), (head + '.' + body).encode(), padding.PKCS1v15(), hashes.SHA256())
    expected = {
        'iss': ISSUER, 'aud': AUDIENCE, 'sub': SUBJECT, 'repository': REPO,
        'repository_id': '1360288723', 'repository_owner_id': '326086844',
        'environment': ENVIRONMENT, 'ref': REF, 'runner_environment': 'github-hosted',
        'event_name': 'workflow_dispatch', 'run_attempt': '1',
        'sha': revision, 'workflow_sha': revision,
        'workflow_ref': f'{REPO}/.github/workflows/{WORKFLOW}@{REF}',
    }
    now = time()
    if (any(claims.get(key) != value for key, value in expected.items())
            or not claims['nbf'] <= now < claims['exp'] or not 0 <= now - claims['iat'] <= 300
            or not re.fullmatch(r'\d{1,20}', claims['run_id'])):
        raise ValueError('Wrong workflow identity')
    return claims['run_id']


class BridgeStore(CloudQueue):
    rpc = 'count_bridge'


class PaidBridgeStore(CloudQueue):
    rpc = 'paid_bridge'


class Bridge:
    def __init__(self, store, dispatch_token, revision, rates_path=None, *, spool=None):
        if not dispatch_token or not re.fullmatch('[a-f0-9]{40}', revision):
            raise ValueError('P115 bridge requires an existing dispatch binding and pinned revision.')
        self.store = store
        self.dispatch_token = dispatch_token
        self.revision = revision
        self.paid = None
        self.rates_path = Path(rates_path) if rates_path else None
        self.spool = Path(spool) if spool else None
        if self.spool is not None:
            self.spool.mkdir(mode=0o700, exist_ok=True)

    def stage(self, case_id, prepared):
        row = self.store.command('stage', id=uuid4().hex, case=case_id, revision=self.revision,
                                 receipt=prepared.receipt)
        if row['new']:
            if self.spool is not None:
                try:
                    self.stage_payload(row['id'], prepared)
                except (OSError, ValueError):
                    self.store.command('retryable', id=row['id'])
                    raise
            self.dispatch(row['id'])
        return row['id']

    def dispatch(self, job):
        branch = REF.removeprefix('refs/heads/')
        api = f'https://api.github.com/repos/{REPO}'
        headers = {'Authorization': 'Bearer ' + self.dispatch_token,
                   'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}
        ref_status = None
        try:
            with requests.get(f'{api}/git/ref/heads/{branch}', headers=headers,
                              timeout=(4, 8), allow_redirects=False) as head:
                ref_status = head.status_code
                self.diagnostic(job, 'REF', ref_status)
                if head.status_code != 200 or head.json().get('object', {}).get('sha') != self.revision:
                    raise ValueError('Ref unverified')
        except (requests.RequestException, ValueError):
            self.diagnostic(job, 'REF_UNVERIFIED', ref_status)
            self.store.command('retryable', id=job)
            return
        try:
            with requests.post(f'{api}/actions/workflows/{WORKFLOW_ID}/dispatches', headers=headers,
                               json={'ref': branch, 'inputs': {'job': job}},
                               timeout=(5, 12), allow_redirects=False) as response:
                self.diagnostic(job, 'DISPATCH', response.status_code)
                if response.status_code in (400, 401, 403, 404, 405, 422, 429):
                    self.store.command('retryable', id=job)
                elif response.status_code not in (200, 204):
                    self.diagnostic(job, 'DISPATCH_UNCONFIRMED', response.status_code)
        except requests.RequestException:
            self.diagnostic(job, 'DISPATCH_UNCONFIRMED')

    def diagnostic(self, job, phase, status=None):
        LOG.info('P115 count job=%s phase=%s http=%s', job, phase, status)
        self.store.command('diagnostic', id=job, phase=phase, http=status)

    def stage_payload(self, job, prepared, *, record=True):
        started = monotonic()
        path = self.spool / job
        for expired in self.spool.iterdir():
            if expired.is_file() and time() - expired.stat().st_mtime > 900:
                expired.unlink(missing_ok=True)
        payload = json.dumps(prepared.payload, sort_keys=True, separators=(',', ':')).encode('ascii')
        if len(payload) > 16 * 1024**2 or sha256(payload).hexdigest() != prepared.receipt['payload_sha256']:
            raise ValueError('Invalid staged count payload')
        with TemporaryDirectory(dir=self.spool) as tmp:
            artifact = Path(tmp) / 'payload.gz'
            artifact.write_bytes(gzip.compress(payload, compresslevel=1, mtime=0))
            artifact.replace(path)
        if record:
            self.store.command('diagnostic', id=job, phase='PREPARED', elapsed_ms=round((monotonic()-started)*1000))

    def discard(self, job):
        if self.spool is not None:
            (self.spool / job).unlink(missing_ok=True)

    def verified_spool(self, job, digest):
        path = self.spool / job
        with gzip.open(path, 'rb') as stream:
            payload = stream.read(16 * 1024**2 + 1)
        if len(payload) > 16 * 1024**2 or sha256(payload).hexdigest() != digest:
            raise ValueError('Package changed')
        return path.read_bytes()

    def claim_transfer(self, job, run):
        paid = self.paid.claim(job, run) if self.paid is not None else None
        return (*paid, 'paid') if paid is not None else self.claim(job, run, include_mode=True)

    def claim(self, job, run, *, include_mode=False):
        started = monotonic()
        row = self.store.command('claim', id=job, run=run, revision=self.revision)
        if not row:
            raise ValueError('Job unavailable')
        digest = row['receipt']['payload_sha256']
        try:
            packed = self.verified_spool(job, digest)
            if include_mode:
                return packed, digest, 'ebay' if row['receipt'].get('kind') == 'EBAY_READ' else 'count'
            return packed, digest
        except (OSError, EOFError, ValueError):
            self.store.command('reject', id=job, run=run, revision=self.revision)
            self.discard(job)
            raise ValueError('Prepared package unavailable or damaged') from None
        finally:
            LOG.info('P115 count phase=CLAIM duration_ms=%d', round((monotonic()-started)*1000))

    def checked_rates(self):
        now = datetime.now(timezone.utc)
        reviewed_day = now.astimezone(ZoneInfo('Europe/Kyiv')).date()
        reviewed_path = REVIEWED_RATES_DIR / f'{reviewed_day.isoformat()}.json'
        for path in dict.fromkeys((self.rates_path, reviewed_path)):
            if path is None:
                continue
            try:
                rate = json.loads(path.read_bytes())
                require_rate_check(rate, now)
                return rate
            except (OSError, ValueError, StopRun):
                continue
        raise StopRun('P109_CURRENT_PRICE_NOT_VERIFIED')

    def receipt(self, job, case_id):
        row = self.store.command('read', id=job)
        if not row or row['case'] != case_id:
            return None
        result = row['receipt']
        if row['state'] == 'FAILED':
            self.discard(job)
        if not row['tokens']:
            return result | {
                'status': 'COUNT_UNAVAILABLE' if row['state'] in ('FAILED', 'RETRYABLE') else 'COUNT_PENDING',
                'bridge_diagnostic': row.get('diagnostic') or {},
                'bridge_state': row['state'],
                'can_recover': row['state'] in ('FAILED', 'RETRYABLE') and row['run'] is None,
            }
        result = result | {'bridge_diagnostic': row.get('diagnostic') or {}}
        tokens = row['tokens']
        try:
            rate = self.checked_rates()
        except (OSError, ValueError, StopRun):
            return result | {'input_tokens': tokens, 'status': 'COUNTED_RATE_UNVERIFIED'}
        return priced_receipt(Prepared({}, {}, result), rate, tokens)
