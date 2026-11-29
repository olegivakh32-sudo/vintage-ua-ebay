"""Replay the sealed H10 transport without provider or marketplace access."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import requests

from acceptance_stage import sha
from holdout10_acceptance import ARCHIVE, BLIND_SHA, DOCUMENTS, PHOTO_COUNTS, Holdout10Budget, blind_inputs, sealed_plan
from museum_photo_evidence import museum_claims
from s1_acceptance import LotFailure, run_lots
from terra_live_plan import API


EVIDENCE = ARCHIVE.with_name('lotnexo-h10-46197770958-evidence.zip')
EVIDENCE_SHA = '5f1196ce42495f0c79ac08263ea8bd06b338ab815f9b37ec8c5361a11799911e'
REVISION = '3cebb0864df6046f579f6dac7db9bf3956473f4d'


def replay(output, catalogue_snapshot):
    if sha(EVIDENCE) != EVIDENCE_SHA or sha(ARCHIVE) != BLIND_SHA:
        raise ValueError('H10 archive does not match the recorded evidence')
    with ZipFile(EVIDENCE) as archive:
        ledger = json.loads(archive.read('results/run.json'))
        if ledger['algorithm_revision'] != REVISION or ledger['blind_sha256'] != BLIND_SHA:
            raise ValueError('H10 run does not match the sealed cohort')
        replies = {(row['lot'], row['step']): (row['input_tokens_counted'],
                   json.loads(archive.read('results/' + row['response_file'])))
                   for row in ledger['attempts'] if row.get('response_file')}
    records = json.loads(catalogue_snapshot.read_bytes())
    used, missing = [], []

    class ArchiveBudget(Holdout10Budget):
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
                reply._content = json.dumps({'input_tokens': count} if url.endswith('/input_tokens') else raw).encode()
                return reply

            response = super().send(archived_response, session, kwargs)
            used.append(key)
            return response

    def no_network(*args, **kwargs):
        raise AssertionError('External network disallowed in H10 replay')

    def cached_catalogue(key):
        field, value = key
        row = records.get(value) if field == 'accession_number' else None
        return (row['data'], row['sha256']) if row else None

    import app

    plan = sealed_plan(verify_runtime=False)
    with (TemporaryDirectory() as temporary, patch.object(requests.Session, 'request', no_network),
          patch.multiple(app, OPENAI_API_KEY='offline-archive', EBAY_CLIENT_ID=None, EBAY_CLIENT_SECRET=None,
                         EBAY_REFRESH_TOKEN=None, OPENAI_CREDITS_EXHAUSTED=False),
          patch.object(app, 'museum_claims', lambda *args, **kwargs: museum_claims(
              *args, **kwargs, load=cached_catalogue)),
          patch.dict('os.environ', {'VINTAGE_PRIMARY_DOCUMENTS_FILE': str(DOCUMENTS), 'ENABLE_LIVE_PUBLISH': '0'})):
        run_lots(ArchiveBudget(output, REVISION), blind_inputs(ARCHIVE, plan, Path(temporary)), output)
    if used != list(replies):
        raise RuntimeError('An archived H10 response was skipped or reordered')
    predictions = {row['lot']: row for row in json.loads((output / 'predictions.json').read_bytes())}
    results = {}
    for lot in PHOTO_COUNTS:
        card = json.loads((output / f'{lot}-card.json').read_bytes())
        draft = card.get('draft') or {}
        export = draft.get('product_export') or {}
        review = card['review_card']
        results[lot] = {'http': card.get('stage_http'), 'hold_reopened': review.get('hold_reopened', False),
                        'hold_pending': draft.get('hold_pending', []), 'type': export.get('type'),
                        'model': predictions.get(lot, {}).get('model'),
                        'material': predictions.get(lot, {}).get('material'),
                        'title': draft.get('title'), 'description': draft.get('description'),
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
    parser.add_argument('catalogue_snapshot', type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.output, args.catalogue_snapshot), ensure_ascii=False, indent=2))
