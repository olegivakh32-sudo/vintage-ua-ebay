"""Inspect finalized HOLD metadata only, within a small fixed read envelope."""
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
from hashlib import sha256
import json
import os
import re
from urllib.error import HTTPError

from backup import BUCKET, SOURCE, BackupError, Storage, scheduled_quota_allowance

EXPECTED = {'LOT-001': (18,18), 'LOT-002': (19,19), 'LOT-003': (22,1)}


def inspect(storage):
    entries = storage.inventory()
    total_metadata = 0
    rows = []
    commitments = {}
    digest = re.compile(r'[a-f0-9]{64}')

    def read(name):
        nonlocal total_metadata
        size = entries[name]['size']
        if not name.endswith(('-draft.json','-final.json','-case.json','-selection.json')) or size > 65536:
            raise BackupError('Unexpected metadata size or kind')
        total_metadata += size
        if total_metadata > 524288:
            raise BackupError('Metadata limit exceeded')
        output = BytesIO()
        storage.download(name, size, output)
        return json.loads(output.getvalue())

    for name in sorted(entries):
        if name.endswith('-final.json'):
            case = name.removesuffix('-final.json')
            draft, final = read(case+'-draft.json'), read(name)
            label = draft['lot']
            photos = [entry['sha256'] for entry in draft['files']]
            main, archive = final['main_photo'], final['archive_sha256']
            order = list(range(1,len(photos)+1))
            if case+'-case.json' in entries:
                mirror = read(case+'-case.json')
                if (mirror['lot'],mirror['archive_sha256'],mirror['photo_sha256']) != (label,archive,photos):
                    raise BackupError('Final and case metadata disagree')
        elif name.endswith('-case.json') and name.removesuffix('-case.json')+'-originals.zip' in entries:
            case = name.removesuffix('-case.json')
            if case+'-final.json' in entries:
                continue
            saved = read(name)
            label, archive, photos = saved['lot'], saved['archive_sha256'], saved['photo_sha256']
            order, main = saved['photo_order'], saved['main_photo']
        else:
            continue
        if case+'-selection.json' in entries:
            selection = read(case+'-selection.json')
            order,main = selection['photo_order'],selection['main_photo']
        if not isinstance(label,str) or re.fullmatch(r'LOT-[0-9]{3,6}', label) is None or (
            not digest.fullmatch(archive) or not all(digest.fullmatch(value) for value in photos)
            or not 1 <= len(photos) <= 48 or type(main) is not int
            or not isinstance(order,list) or any(type(number) is not int for number in order)
            or sorted(order) != list(range(1,len(photos)+1)) or main not in order):
            raise BackupError('Invalid HOLD metadata')
        if label in commitments:
            raise BackupError('Duplicate HOLD label')
        slots = ' '.join(f'{slot}:{photos[slot - 1]}' for slot in order)
        commitments[label] = f'{label} {archive} {main} {slots}'
        rows.append({'lot':label,'photos':len(photos),'main_photo':main,
                     'shape_matches':EXPECTED.get(label)==(len(photos),main)})
    counts = Counter(row['lot'] for row in rows)
    manifest = 'LOTNEXO-HOLD-SHA256-V1\n' + '\n'.join(commitments[k] for k in sorted(commitments)) + '\n'
    return {'hold_manifest_sha256':sha256(manifest.encode('ascii')).hexdigest(),
            'objects':len(entries),'storage_object_bytes':sum(x['size'] for x in entries.values()),
            'metadata_bytes':total_metadata,'original_bytes_downloaded':0,'lots':sorted(rows,key=lambda r:r['lot']),
            'expected_owner_shape':counts==Counter(EXPECTED.keys()) and all(row['shape_matches'] for row in rows),
            'original_photo_hashes_recomputed':False}


def main():
    result = {'inventory':'NOT_RUN','quota':'UNVERIFIED','original_bytes_downloaded':0}
    destination = os.environ.get('P116_BACKUP_PROJECT')
    result['quota_reason'] = ('DESTINATION_UNCONFIGURED' if not destination else
                              'ALLOWANCE_MISSING' if not os.environ.get('P117_QUOTA_ALLOWANCE')
                              else 'ALLOWANCE_INVALID_OR_EXPIRED')
    try:
        if destination:
            allowance = scheduled_quota_allowance(SOURCE,destination,datetime.now(timezone.utc))
            result.pop('quota_reason')
            result['quota'] = {key:allowance[key] for key in ('source_egress','source_cached_egress',
                              'destination_egress','destination_cached_egress','destination_storage','expires_at')}
    except BackupError:
        pass
    key = os.environ.get('P116_SOURCE_STORAGE_KEY')
    if not key:
        result['inventory']='MISSING_P116_SOURCE_STORAGE_KEY'
    else:
        try:
            source=Storage(SOURCE,BUCKET,key,api_key=os.environ.get('P116_SOURCE_STORAGE_API_KEY'))
            result |= inspect(source) | {'inventory':'METADATA_ONLY'}
        except HTTPError as exc:
            result['inventory']=f'STORAGE_HTTP_{exc.code}'
        except (BackupError, OSError, ValueError, KeyError, TypeError, AttributeError):
            result['inventory']='INVENTORY_UNVERIFIED'
    print('::notice title=P122 metadata audit::'+json.dumps(result,separators=(',',':')))


if __name__ == '__main__':
    main()
