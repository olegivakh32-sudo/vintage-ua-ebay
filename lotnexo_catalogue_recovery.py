"""Search a public museum catalogue without promoting visually similar objects."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlencode
from zipfile import ZipFile

from museum_photo_evidence import ACCESSION, API, _read, museum_claims
from s1_acceptance import durable_report


def discover(identity, *, read=_read):
    phrase = ' '.join(re.findall(r'[\w-]+', identity)[:8])
    if not phrase:
        return []
    query = urlencode({'q': phrase, 'has_image': 1, 'limit': 3})
    payload = read(API + '?' + query, 180_000)
    if not payload:
        return []
    rows = json.loads(payload)['data']
    return [f'https://www.clevelandart.org/art/{number}'
            for row in rows[:3] if isinstance(row, dict)
            and isinstance(number := row.get('accession_number'), str)
            and re.fullmatch(ACCESSION, number)]


def recover(identity, photo_digests, *, search=discover, reconcile=museum_claims):
    if not photo_digests:
        return {'status': 'REVIEW', 'reason': 'MISSING_PHOTO_DIGESTS', 'claims': []}
    try:
        urls = search(identity)
        claims = reconcile({}, urls, photo_digests) if urls else []
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {'status': 'REVIEW', 'reason': 'CATALOGUE_UNAVAILABLE', 'error_type': type(error).__name__, 'claims': []}
    return {'status': 'EXACT_PHOTO_MATCH' if claims else 'REVIEW',
            'reason': None if claims else 'NO_UNIQUE_EXACT_CATALOGUE_PHOTO',
            'discovery_urls': urls, 'claims': claims}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='Trusted private archive containing a frozen replay/photo package')
    parser.add_argument('--photo-prefix', required=True)
    parser.add_argument('--identity', required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    from requests import RequestException

    with ZipFile(args.archive) as archive:
        assets = sorted(row for row in archive.namelist() if row.startswith(args.photo_prefix)
                        and row.lower().endswith(('.jpg', '.jpeg')))
        if not 1 <= len(assets) <= 24 or len(set(assets)) != len(assets):
            parser.error('expected 1–24 distinct JPEG photos')
        if any(archive.getinfo(asset).file_size > 10_000_000 for asset in assets):
            parser.error('photo exceeds size limit')
        digests = {index: sha256(archive.read(asset)).hexdigest() for index, asset in enumerate(assets, 1)}
    try:
        result = recover(args.identity, digests)
    except RequestException as error:
        result = {'status': 'REVIEW', 'reason': 'CATALOGUE_UNAVAILABLE',
                  'error_type': type(error).__name__, 'claims': []}
    durable_report(args.report, result)


if __name__ == '__main__':
    main()
