"""Replay the sealed H10 or R10 transport without provider access."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import requests

from acceptance_stage import sha
from holdout10_acceptance import ARCHIVE, BLIND_SHA, DOCUMENTS, Holdout10Budget, blind_inputs, sealed_plan
from museum_photo_evidence import museum_claims
import repair10_acceptance as r10
from s1_acceptance import LotFailure, run_lots
from terra_live_plan import API


EVIDENCE = ARCHIVE.with_name('lotnexo-h10-46197770958-evidence.zip')
EVIDENCE_SHA = '5f1196ce42495f0c79ac08263ea8bd06b338ab815f9b37ec8c5361a11799911e'
REVISION = '3cebb0864df6046f579f6dac7db9bf3956473f4d'
R10_EVIDENCE = ARCHIVE.with_name('lotnexo-r10-46245207009-evidence.zip')
R10_EVIDENCE_SHA = '3ab3758ef8193d4e37abc5760ace62b8ba78758d87012bf02419b36338e98014'
R10_REVISION = '8a0cd5115b337644ca6371522772065b2842cbd1'


def _recorded_catalogue(receipts, photos, lots):
    """Reconstruct only exact catalogue evidence already verified in the run."""
    with ZipFile(photos) as archive:
        hashes = {row['file']: row['sha256'] for row in json.loads(archive.read('photos.json'))}
    records = {}
    for lot in lots:
        card = json.loads(receipts.read(f'results/{lot}-card.json'))
        fields = card['draft']['product_export']['fields']
        titles = [row for row in fields.get('commercial_name', []) if row.get('catalogue_photo_match')]
        if len(titles) != 1:
            continue
        title = titles[0]
        source = title['references'][0]['url']
        accession = source.rsplit('/', 1)[-1]
        data = {'accession_number': accession, 'title': title['value']}
        for name, key in (('material', 'technique'), ('period', 'creation_date'), ('research_note', 'measurements')):
            for row in fields.get(name, []):
                if not row.get('catalogue_photo_match') or all(ref['url'] != source for ref in row['references']):
                    continue
                if key != 'measurements' or row.get('name') == 'Catalogue dimensions':
                    data[key] = row['value']
        records[accession] = {'data': data, 'sha256': [hashes[f'{lot}/{slot:02}.jpg'] for slot in title['photos']]}
    return records


def replay(output, catalogue_snapshot=None, *, stage='H10'):
    if stage == 'R10':
        evidence, evidence_sha = R10_EVIDENCE, R10_EVIDENCE_SHA
        photos, blind_sha, revision = r10.ARCHIVE, r10.BLIND_SHA, R10_REVISION
        plan, budget_type = r10.read_frozen_plan(), r10.Repair10Budget
    else:
        evidence, evidence_sha = EVIDENCE, EVIDENCE_SHA
        photos, blind_sha, revision = ARCHIVE, BLIND_SHA, REVISION
        plan, budget_type = sealed_plan(verify_runtime=False), Holdout10Budget
        if catalogue_snapshot is None:
            raise ValueError('H10 requires its recorded catalogue snapshot')
    if sha(evidence) != evidence_sha or sha(photos) != blind_sha:
        raise ValueError('Archive does not match the recorded evidence')
    with ZipFile(evidence) as archive:
        ledger = json.loads(archive.read('results/run.json'))
        if ledger['algorithm_revision'] != revision or ledger['blind_sha256'] != blind_sha:
            raise ValueError('Run does not match the sealed cohort')
        replies = {(row['lot'], row['step']): (row['input_tokens_counted'],
                   json.loads(archive.read('results/' + row['response_file'])))
                   for row in ledger['attempts'] if row.get('response_file')}
        records = (json.loads(catalogue_snapshot.read_bytes()) if catalogue_snapshot
                   else _recorded_catalogue(archive, photos, plan['lots']))
    used, missing = [], []

    class ArchiveBudget(budget_type):
        def bind(self, lot, original):
            payload = super().bind(lot, original)
            key = self.pending[:2]
            if key not in replies:
                missing.append(key)
                self.pending = None
                raise LotFailure('ARCHIVED_RESPONSE_UNAVAILABLE')
            return payload

        def send(self, request, session, kwargs):
            key = self.pending[:2]
            if key in used:
                self.stop('DUPLICATE_ARCHIVED_RESPONSE')
            count, raw = replies[key]

            def archived_response(_session, method, url, **_kwargs):
                if method != 'POST' or url not in (API + '/responses/input_tokens', API + '/responses'):
                    raise AssertionError('Unexpected replay transport route')
                reply = requests.Response()
                reply.status_code = 200
                is_count = url.endswith('/input_tokens')
                reply._content = json.dumps({'input_tokens': count} if is_count else raw).encode()
                if not is_count:
                    used.append(key)
                return reply

            return super().send(archived_response, session, kwargs)

    def no_network(*args, **kwargs):
        raise AssertionError('External network disallowed in replay')

    def cached_catalogue(key):
        field, value = key
        row = records.get(value) if field == 'accession_number' else None
        return (row['data'], row['sha256']) if row else None

    import app

    with (TemporaryDirectory() as temporary, patch.object(requests.Session, 'request', no_network),
          patch.multiple(app, OPENAI_API_KEY='offline-archive', EBAY_CLIENT_ID=None, EBAY_CLIENT_SECRET=None,
                         EBAY_REFRESH_TOKEN=None, OPENAI_CREDITS_EXHAUSTED=False),
          patch.object(app, 'museum_claims', lambda *args, **kwargs: museum_claims(
              *args, **kwargs, load=cached_catalogue)),
          patch.dict('os.environ', {'VINTAGE_PRIMARY_DOCUMENTS_FILE': str(DOCUMENTS), 'ENABLE_LIVE_PUBLISH': '0'})):
        run_lots(ArchiveBudget(output, revision), blind_inputs(photos, plan, Path(temporary)), output)
    if used != list(replies):
        raise RuntimeError('An archived response was skipped or reordered')
    predictions = {row['lot']: row for row in json.loads((output / 'predictions.json').read_bytes())}
    results = {}
    for lot in plan['lots']:
        card = json.loads((output / f'{lot}-card.json').read_bytes())
        draft = card.get('draft') or {}
        export = draft.get('product_export') or {}
        review = card['review_card']
        results[lot] = {'http': card.get('stage_http'), 'hold_reopened': review.get('hold_reopened', False),
                        'original_photos_restored': review.get('original_photos_restored'),
                        'hold_pending': draft.get('hold_pending', []), 'type': export.get('type'),
                        'model': predictions.get(lot, {}).get('model'),
                        'material': predictions.get(lot, {}).get('material'),
                        'title': draft.get('title'), 'description': draft.get('description'),
                        'item_specifics': draft.get('item_specifics'),
                        'attributes': export.get('attributes'),
                        'photos_retained_from_partial_reply': any(row.get('lot') == lot and
                            row.get('partial_photo_inventory') for row in card.get('usage', [])),
                        'measurement_actual': {name: entry['actual'] for name, entry in export.get('measurements', {}).items()},
                        'documentary_dimensions': [row['value'] for row in export.get('fields', {}).get('research_note', [])
                                                   if row.get('name') == 'Catalogue dimensions'],
                        'category': (draft.get('category_review') or {}).get('status'),
                        'shipping': draft.get('shipping_status'), 'market_price': (draft.get('market_valuation') or {}).get('price'),
                        'compliance': (draft.get('compliance_review') or {}).get('status')}
    return {'archived_responses': len(used), 'missing': missing, 'new_provider_requests': 0, 'lots': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('catalogue_snapshot', type=Path, nargs='?')
    parser.add_argument('--stage', choices=('H10', 'R10'), default='H10')
    args = parser.parse_args()
    print(json.dumps(replay(args.output, args.catalogue_snapshot, stage=args.stage), ensure_ascii=False, indent=2))
