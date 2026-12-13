"""Read and grade encrypted P118.10 responses offline with a read-only research pass."""

import argparse
from decimal import Decimal
import json
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app import extract_openai_text
from p109_economy import product_card
from p110_photo_evidence import scan
from p115_research import apply_research, research
from p1186_intelligence import attach
from scripts.p1185_receipt_archive import unpack_annotations
from scripts.p1189_cohort import ARCHIVES, files, photos_in, prepare, seal_originals

ALL = tuple(f'MV-{n}' for n in range(901, 911))
STAGE_ONE = ('MV-901', 'MV-905', 'MV-909')
PUBLIC = {'archive.org', 'www.wikidata.org', 'collectionapi.metmuseum.org', 'www.ebay.com',
          'openaccess-api.clevelandart.org', 'www.olx.ua', 'ireland.apollo.olxcdn.com'}


def decode(checks, run, revision, key, expected):
    from scripts.p1184_evaluate_live import decrypt_annotations

    checkpoints = {}
    for item in checks:
        check = item['check']
        scope, lot, phase, checksum = check['external_id'].split(':')
        manifest = json.loads(check['output']['summary'])
        if (scope != run or lot not in expected or phase not in {'received', 'final'}
                or check['head_sha'] != revision or checksum != manifest['sha256']
                or check['conclusion'] != 'success' or (lot, phase) in checkpoints):
            raise ValueError('Unexpected provider checkpoint')
        encrypted = unpack_annotations(manifest, item['annotations'])
        message = [{'title': f'P118.4 {lot} encrypted receipt', 'message': encrypted}]
        with patch('scripts.p1184_evaluate_live.COHORT', ALL):
            row = decrypt_annotations(message, key)[lot]
        checkpoints[lot, phase] = row, manifest
    if set(checkpoints) != {(lot, phase) for lot in expected for phase in ('received', 'final')}:
        raise ValueError('Incomplete verified response checkpoints')
    output = {}
    for lot in expected:
        first, received = checkpoints[lot, 'received']
        final, sealed = checkpoints[lot, 'final']
        if final['count'] != first['count'] or final['response'] != first['response'] or final['sent'] is not True:
            raise ValueError('Initial and final response copies differ')
        output[lot] = final | {'checkpoints': {'received': received, 'final': sealed}}
    return output


def match(value, identity):
    import re

    predicted = ' '.join(re.findall(r'[a-z0-9]+', (value or '').casefold()))
    return any(predicted == alias or predicted.endswith(' ' + alias) for alias in
               (' '.join(re.findall(r'[a-z0-9]+', row.casefold())) for row in identity))


def review(rows, quotes, *, rebuilt=None):
    os.environ['LOTNEXO_FREE_RESEARCH'] = '1'
    if rebuilt is None:
        rebuilt, _ = prepare()
    context = {reference['lot']: (reference, prepared) for reference, prepared in rebuilt}
    results = {}
    original_request = requests.Session.request
    network = []

    def read_only(session, method, url, **kwargs):
        target = urlsplit(url)
        if method.upper() != 'GET' or target.scheme != 'https' or target.hostname not in PUBLIC:
            raise requests.RequestException('Only approved public sources can be read')
        kwargs['allow_redirects'] = False
        try:
            response = original_request(session, method, url, **kwargs)
        except requests.RequestException as exc:
            network.append({'host': target.hostname, 'status': type(exc).__name__})
            raise
        network.append({'host': target.hostname, 'status': response.status_code})
        return response

    with TemporaryDirectory() as tmp:
        for lot, receipt in rows.items():
            reference, prepared = context[lot]
            if receipt['count'] != quotes[lot] or prepared.receipt['payload_sha256'] != quotes[lot]['payload_sha256']:
                raise ValueError('Wrong response provenance')
            response = receipt['response']
            usage = response['usage']
            cached = (usage.get('input_tokens_details') or {}).get('cached_tokens', 0)
            if type(cached) is not int or not 0 <= cached <= usage['input_tokens']:
                raise ValueError('Invalid cached input usage')
            writes = (usage.get('input_tokens_details') or {}).get('cache_write_tokens', 0)
            cost = (Decimal(usage['input_tokens'] + 5 * usage['output_tokens'])
                    - Decimal(cached) * Decimal('0.95') + Decimal(writes) * Decimal('0.25')) / 1_000_000
            data = {'status': receipt['status'], 'actual_usd': str(cost), 'elapsed_ms': receipt['elapsed_ms'],
                    'input_tokens': usage['input_tokens'], 'output_tokens': usage['output_tokens'], 'cached_tokens': cached,
                    'reference': reference['identity'], 'source_lot': reference['source_lot']}
            if response.get('status') == 'completed':
                raw = json.loads(extract_openai_text(response))
                vision = raw['facts'].get('object_type')
                product, compared = product_card(response, prepared.lineage['candidate'], {'metered_usd': str(cost)})
                evidence = product['review_card']['evidence']
                slots = {frame['analysis_index']: frame['source_index'] for frame in prepared.lineage['frames']}
                for entries in evidence.values():
                    for entry in entries:
                        if entry.get('photos'):
                            entry['photos'] = [slots[slot] for slot in entry['photos']]
                fields = {key: item['value'] for key, item in compared['attributes'].items() if 'evidence' in item}
                directory = Path(tmp) / lot
                directory.mkdir()
                source, _ = files(reference['archive'], ARCHIVES[reference['archive']])
                original_rows = sorted((name, sha) for name, sha in photos_in(source).items()
                                       if name.split('/')[0] == reference['source_lot'])
                seal_originals(source, original_rows, directory, lot)
                case = prepared.lineage['source'] | {'main_photo': 1}
                album = scan(directory / 'originals.zip', preferred_photo=1, ocr_budget=12, max_ocr_attempts=3)
                card = {'fields': fields, 'field_assessment': {k: {'status': 'DIRECT_EVIDENCE'} for k in fields},
                        'hold_archive_sha256': case['archive_sha256'], 'recognition_evidence': evidence}
                start = len(network)
                with patch.object(requests.Session, 'request', new=read_only):
                    discovery = research(directory, case, album, card)
                apply_research(card, discovery)
                audit = attach(card, album)['multisource']
                kind = (audit['fields'].get('type') or {}).get('value')
                seo = card.get('seo') or compared.get('seo') or {}
                data.update(vision_type=vision, vision_correct=match(vision, reference['identity']),
                            multisource_type=kind, multisource_correct=match(kind, reference['identity']),
                            ocr_frames=album['frames_with_ocr'], fields=audit['fields'], seo=seo,
                            research=card['research'], commercial=card.get('commercial', {}),
                            measurement_references=card.get('measurement_references', {}),
                            public_requests=network[start:])
            results[lot] = data
    return {'lots': results, 'vision_correct': sum(x.get('vision_correct', False) for x in results.values()),
            'multisource_correct': sum(x.get('multisource_correct', False) for x in results.values()),
            'median_paid_ms': median(x['elapsed_ms'] for x in results.values()),
            'actual_usd': str(sum(Decimal(x['actual_usd']) for x in results.values()))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('checks', 'gate', 'private_key', 'output'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--run', required=True)
    parser.add_argument('--revision', required=True)
    args = parser.parse_args()
    gate = json.loads(args.gate.read_bytes())
    expected = ALL if gate['stage_two'] == 'OPEN' else STAGE_ONE
    private = load_pem_private_key(args.private_key.read_bytes(), None)
    rows = decode(json.loads(args.checks.read_bytes()), args.run, args.revision, private, expected)
    args.output.mkdir(mode=0o700, exist_ok=True)
    (args.output / 'responses.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2) + '\n')
    counts = {item['lot']: item for item in json.loads(Path(
        'test_artifacts/recognition/p1189/live-quote.json').read_bytes())['lots']}
    report = review(rows, counts)
    (args.output / 'evaluation.json').write_text(json.dumps({'gate': gate} | report, ensure_ascii=False, indent=2) + '\n')
