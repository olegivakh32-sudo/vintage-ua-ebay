"""Publish the verified P115 test APK to a private, versioned Storage path."""
import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests


ORIGIN = 'https://ckkhsyljhwxodpucbomn.supabase.co'
API = ORIGIN + '/storage/v1'
BUCKET = 'lotnexo-p116-backups'
NAME = 'LOTNEXO-P115-debug.apk'
MIME = 'application/vnd.android.package-archive'
CERTIFICATE = '18cf21cc7d0a1842a00caf06d3edb69ceb2cbc4a6f63b5ab6f868e28390e100b'


def checked_apk(path, apksigner):
    answer = subprocess.run(
        [apksigner, 'verify', '--min-sdk-version', '26', '--print-certs', str(path)],
        capture_output=True, text=True, check=True,
    )
    certs = re.findall(r'^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$',
                       answer.stdout, re.MULTILINE)
    if certs != [CERTIFICATE]:
        raise ValueError('Unexpected APK signing certificate')
    return path.read_bytes()


def signed_download_url(value, object_path):
    if not isinstance(value, str):
        raise ValueError('Invalid Storage signing response')
    destination = urlsplit(value)
    if destination.scheme or destination.netloc or destination.fragment:
        raise ValueError('Unexpected signed URL origin')
    expected_path = '/object/sign/' + object_path
    if destination.path not in (expected_path, '/storage/v1' + expected_path):
        raise ValueError('Signed URL does not match the APK path')
    params = parse_qsl(destination.query, keep_blank_values=True)
    if len(params) != 1 or params[0][0] != 'token' or not params[0][1]:
        raise ValueError('Missing Storage signature')
    params.append(('download', NAME))
    return urlunsplit(('https', urlsplit(ORIGIN).netloc, '/storage/v1' + expected_path, urlencode(params), ''))


def publish(apk, key, *, expires, storage_remaining, egress_remaining, cached_egress_remaining):
    size = len(apk)
    # Reserve one verification download and one owner download even if both hit the same meter.
    if size == 0 or storage_remaining < size or min(egress_remaining, cached_egress_remaining) < 2 * size:
        raise ValueError('Confirmed quota cannot cover the upload and two downloads')
    if not 60 <= expires <= 3600:
        raise ValueError('Use an expiry between 60 and 3600 seconds')
    digest = sha256(apk).hexdigest()
    object_path = f'{BUCKET}/android/p115/{digest}/{NAME}'
    headers = {'apikey': key, 'Authorization': 'Bearer ' + key}
    with requests.Session() as storage:
        def request(method, path, **kwargs):
            return storage.request(method, API + path, headers=headers | kwargs.pop('extra_headers', {}),
                                   timeout=(8, 45), allow_redirects=False, **kwargs)

        bucket = request('GET', '/bucket/' + BUCKET)
        if bucket.status_code != 200 or bucket.json().get('public') is not False:
            raise ValueError(f'Private bucket verification failed (HTTP {bucket.status_code})')
        info = bucket.json()
        if (info.get('file_size_limit') is not None and size > info['file_size_limit']
                or info.get('allowed_mime_types') and MIME not in info['allowed_mime_types']):
            raise ValueError('APK exceeds the bucket limits')
        upload = request('POST', '/object/' + object_path, data=apk,
                         extra_headers={'Content-Type': MIME, 'x-upsert': 'false'})
        if upload.status_code not in (200, 201):
            try:
                duplicate = upload.json().get('error') == 'Duplicate'
            except ValueError:
                duplicate = False
            if upload.status_code not in (400, 409) or not duplicate:
                raise ValueError(f'APK upload failed (HTTP {upload.status_code})')
        deadline = datetime.now(timezone.utc) + timedelta(seconds=expires)
        sign = request('POST', '/object/sign/' + object_path, json={'expiresIn': expires})
        if sign.status_code not in (200, 201):
            raise ValueError(f'APK link signing failed (HTTP {sign.status_code})')
        url = signed_download_url(sign.json().get('signedURL'), object_path)
    # Fetch with the URL alone, exactly as Chrome will. Never print the URL before verification.
    with requests.get(url, timeout=(8, 45), stream=True, allow_redirects=False) as download:
        disposition = download.headers.get('Content-Disposition', '')
        if (download.status_code != 200 or disposition.split(';', 1)[0].lower() != 'attachment'
                or NAME not in disposition or download.headers.get('Content-Type', '').split(';', 1)[0] != MIME):
            raise ValueError(f'Download does not return an APK attachment (HTTP {download.status_code})')
        actual = sha256()
        transferred = 0
        for chunk in download.iter_content(65536):
            transferred += len(chunk)
            if transferred > size:
                raise ValueError('Downloaded file exceeds the expected size')
            actual.update(chunk)
        if transferred != size or actual.hexdigest() != digest:
            raise ValueError('Downloaded APK size or SHA-256 mismatch')
    return url, deadline.isoformat(), size, digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk', type=Path)
    parser.add_argument('--apksigner', default='apksigner')
    parser.add_argument('--expires', type=int, default=3600)
    for metric in ('storage', 'egress', 'cached-egress'):
        parser.add_argument('--' + metric + '-remaining', type=int, required=True, metavar='BYTES')
    args = parser.parse_args()
    key = os.environ.get('LOTNEXO_SUPABASE_KEY')
    if not key:
        parser.exit(2, 'Missing LOTNEXO_SUPABASE_KEY\n')
    try:
        apk = checked_apk(args.apk, args.apksigner)
        url, expiry, size, digest = publish(
            apk, key, expires=args.expires, storage_remaining=args.storage_remaining,
            egress_remaining=args.egress_remaining, cached_egress_remaining=args.cached_egress_remaining,
        )
    except requests.RequestException as error:
        parser.exit(2, f'Storage transport error: {type(error).__name__}\n')
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        parser.exit(2, f'APK operation failed: {error}\n')
    print(f'{size} bytes\nSHA-256 {digest}\nExpires no later than {expiry}\n{url}')


if __name__ == '__main__':
    main()
