"""Private persistent storage for the isolated P106 Render service."""

from collections import Counter
import json
import os
import re
from pathlib import Path
from time import monotonic
from threading import Lock, local
from zipfile import ZipFile

import requests

from owner_photo_trial import verified_inputs
from s1_acceptance import durable_report

BUCKET = 'lotnexo-p106-test'
ARCHIVE_LIMIT = 24 * 1024 * 1024
STATE_LIMIT = 256 * 1024
CASE_LIMIT = 8
CASE_ID = re.compile(r'[0-9a-f]{32}')
STATE_FILES = ('selection.json', 'local-validation.json', 'validation.json', 'commercial.json')


class StorageUnavailable(RuntimeError):
    """A remote operation could not be confirmed."""


class TestStorage:
    def __init__(self, url, api_key, email, password, uid, *, bucket=BUCKET):
        if not re.fullmatch(r'https://[a-z0-9]{20}\.supabase\.co', url):
            raise ValueError('Expected a Supabase project HTTPS URL.')
        if not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', uid):
            raise ValueError('Expected the dedicated Supabase Auth user UUID.')
        if bucket not in {BUCKET, 'lotnexo-p115-test'}:
            raise ValueError('Unexpected private storage bucket.')
        self.bucket = bucket
        self.url = url
        self.api_key = api_key
        self.email = email
        self.password = password
        self.uid = uid
        self._client = local()
        self._token_lock = Lock()
        self._traffic_lock = Lock()
        self._traffic = Counter()
        self.egress = None
        self.token = ''
        self.expires = 0

    @classmethod
    def from_env(cls, *, acceptance=False):
        prefix = 'P115_SUPABASE_' if acceptance else 'P106_SUPABASE_'
        return cls(*(os.environ[prefix + name] for name in
                     ('URL', 'PUBLIC_KEY', 'EMAIL', 'PASSWORD', 'UID')),
                   bucket='lotnexo-p115-test' if acceptance else BUCKET)

    @property
    def http(self):
        if not hasattr(self._client, 'http'):
            self._client.http = requests.Session()
        return self._client.http

    def _request(self, method, path, **options):
        try:
            with self._token_lock:
                if monotonic() >= self.expires:
                    with self.http.post(self.url + '/auth/v1/token?grant_type=password',
                                       headers={'apikey': self.api_key}, timeout=(5, 25),
                                       allow_redirects=False,
                                       json={'email': self.email, 'password': self.password}) as login:
                        if login.status_code != 200:
                            raise StorageUnavailable('P106_STORAGE_AUTH_FAILED')
                        body = login.json()
                        if body['user']['id'] != self.uid or body['user']['role'] != 'authenticated':
                            raise StorageUnavailable('P106_STORAGE_IDENTITY_MISMATCH')
                        self.token = body['access_token']
                        self.expires = monotonic() + max(0, min(3000, int(body['expires_in']) - 60))
                headers = {'apikey': self.api_key, 'Authorization': 'Bearer ' + self.token}
            headers.update(options.pop('headers', {}))
            response = self.http.request(method, self.url + '/storage/v1/' + path, headers=headers,
                                        timeout=(5, 120), allow_redirects=False, **options)
            if not 200 <= response.status_code < 300:
                response.close()
                raise StorageUnavailable('P106_STORAGE_HTTP_' + str(response.status_code))
            return response
        except (requests.RequestException, ValueError, KeyError):
            raise StorageUnavailable('P106_STORAGE_REQUEST_FAILED') from None

    def names(self):
        with self._request('POST', 'object/list/' + self.bucket,
                           json={'prefix': '', 'limit': CASE_LIMIT * (1 + len(STATE_FILES)) + 1}) as response:
            rows = response.json()
        allowed = {'originals.zip', *STATE_FILES}
        names = set()
        for row in rows:
            name = row['name']
            case, sep, member = name.partition('-')
            if not sep or not CASE_ID.fullmatch(case) or member not in allowed or name in names:
                raise StorageUnavailable('P106_STORAGE_UNEXPECTED_OBJECT')
            names.add(name)
        if len(names) > CASE_LIMIT * len(allowed):
            raise StorageUnavailable('P106_STORAGE_OBJECT_LIMIT')
        return names

    def put(self, case_id, member, data):
        archive = member == 'originals.zip'
        if not CASE_ID.fullmatch(case_id) or member not in {'originals.zip', *STATE_FILES}:
            raise ValueError('Invalid P106 object name.')
        if not 0 < len(data) <= (ARCHIVE_LIMIT if archive else STATE_LIMIT):
            raise ValueError('Перевищено ліміт збереження P106.')
        with self._request('POST', f'object/{self.bucket}/{case_id}-{member}', data=data,
                           headers={'Content-Type': 'application/zip' if archive else 'application/json',
                                    'x-upsert': 'false' if archive else 'true'}):
            self.record_traffic('write', f'{case_id}-{member}', len(data))

    def record_traffic(self, operation, name, length):
        case, _, member = name.partition('-')
        kind = 'photo_part' if member.endswith('.part') else 'hold' if member == 'originals.zip' else 'card_state'
        with self._traffic_lock:
            self._traffic[case, kind, operation] += length

    def traffic_receipt(self, remaining=None):
        if self.egress is not None:
            return self.egress.command('receipt')
        with self._traffic_lock:
            records = [{'case': case, 'module': kind, 'operation': operation, 'bytes': count}
                       for (case, kind, operation), count in sorted(self._traffic.items())]
        downloaded = sum(row['bytes'] for row in records if row['operation'] == 'read')
        return {'scope': 'process_storage_payloads', 'reads_bytes': downloaded, 'records': records,
                'configured_remaining_bytes': remaining,
                'warning': remaining is not None and downloaded * 10 >= remaining * 8}

    def get(self, name, limit):
        data = bytearray()
        reservation = None
        if self.egress is not None:
            case, _, member = name.partition('-')
            kind = 'photo_part' if member.endswith('.part') else 'hold' if member == 'originals.zip' else 'card_state'
            try:
                reservation = self.egress.command('reserve', case=case, module=kind, bytes=limit)
            except (RuntimeError, requests.RequestException, ValueError):
                raise StorageUnavailable('P115_STORAGE_BUDGET_UNAVAILABLE') from None
            if not reservation:
                raise StorageUnavailable('P115_STORAGE_BUDGET_LIMIT')
        try:
            with self._request('GET', f'object/authenticated/{self.bucket}/{name}', stream=True,
                               headers={'Accept-Encoding': 'identity'}) as response:
                if reservation:
                    length = response.headers.get('Content-Length', '')
                    if not length.isascii() or not length.isdecimal() or int(length) > limit:
                        raise StorageUnavailable('P106_STORAGE_DOWNLOAD_LIMIT')
                for chunk in response.iter_content(chunk_size=65536):
                    data.extend(chunk)
                    if len(data) > limit:
                        raise StorageUnavailable('P106_STORAGE_DOWNLOAD_LIMIT')
        except requests.RequestException:
            raise StorageUnavailable('P106_STORAGE_DOWNLOAD_FAILED') from None
        finally:
            self.record_traffic('read', name, len(data))
        if reservation:
            try:
                self.egress.command('settle', id=reservation, bytes=len(data))
            except (RuntimeError, requests.RequestException, ValueError):
                # An uncertain settlement leaves the upper bound charged.
                pass
        return bytes(data)

    def restore(self, root: Path, names=None):
        if names is None:
            names = self.names()
        cases = {name[:32] for name in names}
        if len(cases) > CASE_LIMIT or any(f'{case}-originals.zip' not in names for case in cases):
            raise StorageUnavailable('P106_STORAGE_INCOMPLETE')
        for case in sorted(cases):
            directory = root / case
            directory.mkdir(mode=0o700, exist_ok=True)
            archive = directory / 'originals.zip'
            archive.write_bytes(self.get(f'{case}-originals.zip', ARCHIVE_LIMIT))
            seal, _ = verified_inputs(archive)
            with ZipFile(archive) as package:
                presentation = json.loads(package.comment)
            durable_report(directory / 'case.json', {'id': case, **presentation, **seal})
            for member in STATE_FILES:
                name = f'{case}-{member}'
                if name in names:
                    durable_report(directory / member, json.loads(self.get(name, STATE_LIMIT)))
