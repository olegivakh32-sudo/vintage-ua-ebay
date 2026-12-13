"""Persist and verify encrypted receipts through bounded GitHub Check annotations."""

from base64 import b64decode
from hashlib import sha256
import re

import requests

CHUNK_SIZE = 3000
MAX_PARTS = 50
PATH = '.github/workflows/lotnexo-managed-transport.yml'


def pack_annotations(encrypted):
    binary = b64decode(encrypted, validate=True)
    parts = [encrypted[start:start + CHUNK_SIZE] for start in range(0, len(encrypted), CHUNK_SIZE)]
    if not binary or len(parts) > MAX_PARTS:
        raise ValueError('Encrypted receipt exceeds archive limits')
    return {'parts': len(parts), 'bytes': len(binary), 'sha256': sha256(binary).hexdigest()}, [
        {'path': PATH, 'start_line': 1, 'end_line': 1, 'annotation_level': 'notice',
         'title': f'Encrypted receipt part {number:03}', 'message': part}
        for number, part in enumerate(parts, 1)
    ]


def unpack_annotations(manifest, annotations):
    parts = {}
    for annotation in annotations:
        match = re.fullmatch(r'Encrypted receipt part (\d{3})', annotation.get('title') or '')
        if not match:
            raise ValueError('Unexpected archive annotation')
        number = int(match[1])
        message = annotation['message']
        if number in parts or not 0 < len(message) <= CHUNK_SIZE:
            raise ValueError('Duplicate or invalid archive part')
        parts[number] = message
    count = manifest['parts']
    if type(count) is not int or not 1 <= count <= MAX_PARTS or set(parts) != set(range(1, count + 1)):
        raise ValueError('Missing archive parts')
    value = ''.join(parts[number] for number in range(1, count + 1))
    expected, _ = pack_annotations(value)
    if expected != manifest:
        raise ValueError('Encrypted archive SHA-256 or length mismatch')
    return value


class ChecksArchive:
    def __init__(self, token, revision, run_id):
        if not token or not re.fullmatch('[0-9a-f]{40}', revision) or not re.fullmatch(r'\d+', run_id):
            raise ValueError('Archive authorization missing')
        self.revision = revision
        self.run_id = run_id
        self.session = requests.Session()
        self.session.headers.update(Authorization=f'Bearer {token}', Accept='application/vnd.github+json')
        self.base = 'https://api.github.com/repos/olegivakh32-sudo/vintage-ua-ebay/check-runs'

    def save(self, label, phase, encrypted):
        if not re.fullmatch(r'MV-\d{3}|SELFTEST', label) or phase not in {'received', 'final', 'selftest'}:
            raise ValueError('Invalid archive scope')
        manifest, notes = pack_annotations(encrypted)
        import json
        body = {
            'name': f'LOTNEXO evidence {self.run_id} {label} {phase}', 'head_sha': self.revision,
            'status': 'completed', 'conclusion': 'success',
            'external_id': f'{self.run_id}:{label}:{phase}:{manifest["sha256"]}',
            'output': {'title': 'Encrypted LOTNEXO response', 'summary': json.dumps(manifest), 'annotations': notes},
        }
        response = self.session.post(self.base, json=body, timeout=(5, 20), allow_redirects=False)
        if response.status_code != 201:
            raise ValueError(f'Archive creation failed HTTP {response.status_code}')
        check = response.json()
        check_id = check['id']
        stored = self.session.get(f'{self.base}/{check_id}/annotations', params={'per_page': MAX_PARTS},
                                  timeout=(5, 20), allow_redirects=False)
        if stored.status_code != 200 or unpack_annotations(manifest, stored.json()) != encrypted:
            raise ValueError('Archive verification failed')
        print(f'Archived {label} {phase}: check={check_id} parts={manifest["parts"]} sha256={manifest["sha256"]}',
              flush=True)
        return check_id
