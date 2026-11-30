"""Replay the completed D3 run from its private photos and archived responses."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import requests

from acceptance_stage import sha
from diagnostic_three import LOTS, OPTIONAL, DiagnosticBudget, run_diagnostic, verified_inputs
from holdout10_replay import _recorded_catalogue
from museum_photo_evidence import museum_claims
from s1_acceptance import LotFailure
from terra_live_plan import API


EVIDENCE_SHA = 'a17f33ff5fc32d8b71c0a8f7db7ee0bc0828d41893ebf75a4ec27ebd1fc1b18c'
WORKFLOW_REVISION = 'c43738341b9b6ba9f5599239e841be8adb31e2b3'


def replay(evidence, archive, manifest, output):
    import app

    if sha(evidence) != EVIDENCE_SHA:
        raise ValueError('D3 evidence checksum mismatch')
    with ZipFile(evidence) as source:
        ledger = json.loads(source.read('results/run.json'))
        if (ledger['preflight']['revision'] != WORKFLOW_REVISION or ledger['blind_sha256'] != sha(archive)
                or ledger['reference_sha256'] != manifest['sealed_evaluator_sha256']):
            raise ValueError('D3 ledger and blind package do not match')
        saved = {(row['lot'], row['step']): (row['input_tokens_counted'],
                 json.loads(source.read('results/' + row['response_file'])))
                 for row in ledger['attempts'] if row.get('response_file')}
        records = _recorded_catalogue(source, archive, LOTS)
        original = {lot: json.loads(source.read(f'results/{lot}-card.json')) for lot in LOTS}
    used, optional = [], []

    class RecordedBudget(DiagnosticBudget):
        def bind(self, lot, original):
            payload = super().bind(lot, original)
            key = self.pending[:2]
            if key[1] in OPTIONAL and key not in saved:
                self.pending = None
                optional.append(key)
                raise LotFailure('OPTIONAL_RESPONSE_NOT_ARCHIVED')
            return payload

        def send(self, request, session, kwargs):
            key = self.pending[:2]
            if key not in saved or key in used:
                self.stop('UNEXPECTED_ARCHIVE_REQUEST')
            count, raw = saved[key]

            def response(_session, method, url, **_kwargs):
                if method != 'POST' or url not in (API + '/responses/input_tokens', API + '/responses'):
                    raise AssertionError('External transport is disabled')
                body = raw if url.endswith('/responses') else {'input_tokens': count}
                if body is raw:
                    used.append(key)
                result = requests.Response()
                result.status_code = 200
                result._content = json.dumps(body).encode()
                return result

            return super().send(response, session, kwargs)

    def no_network(*args, **kwargs):
        raise AssertionError('External transport is disabled')

    def catalogue(key):
        field, value = key
        row = records.get(value) if field == 'accession_number' else None
        return (row['data'], row['sha256']) if row else None

    with (TemporaryDirectory() as temp, patch.multiple(app, OPENAI_API_KEY='offline-replay',
            OPENAI_CREDITS_EXHAUSTED=False, EBAY_CLIENT_ID=None, EBAY_CLIENT_SECRET=None, EBAY_REFRESH_TOKEN=None),
          patch.object(app, 'museum_claims', lambda *args, **kwargs: museum_claims(*args, **kwargs, load=catalogue)),
          patch.dict('os.environ', {'VINTAGE_PRIMARY_DOCUMENTS_FILE': ''})):
        lots = verified_inputs(archive, manifest, Path(temp))
        run_diagnostic(RecordedBudget(output, ledger['algorithm_revision'], manifest), lots, output, app,
                       offline_transport=no_network)
    if used != list(saved):
        raise ValueError('The replay did not reuse every archived response exactly once')

    report = {}
    for lot in LOTS:
        card = json.loads((output / f'{lot}-card.json').read_bytes())
        draft, hold = card['draft'], card['review_card']
        candidates = original[lot]['draft']['category_review'].get('rejected_candidates', [])
        type_name = draft['product_export']['type']
        title = draft.get('title') or ''
        compatible = []
        for candidate in candidates:
            category, _, detail = candidate.partition(' — ')
            path, _, _ = detail.rpartition(' (')
            leaf = path.rsplit(' > ', 1)[-1]
            if app._category_semantic_match(type_name, leaf, path)[0]:
                compatible.append(category)
        report[lot] = {'type': type_name, 'hold': hold.get('hold_reopened'),
                       'photos_restored': hold.get('original_photos_restored'), 'pending': draft['hold_pending'],
                       'title_present': bool(type_name and 0 < len(title) <= 80 and title == hold.get('title')),
                       'description_present': bool(draft.get('description')),
                       'archived_category_matches': compatible, 'missing_aspects_not_replayed': bool(compatible),
                       'item_specifics': draft.get('item_specifics'), 'valuation': draft['market_valuation']['status'],
                       'shipping': draft['shipping_status']}
    return {'archived_responses': len(used), 'new_provider_requests': 0, 'optional_without_archive': optional,
            'lots': report}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('evidence', 'photos', 'manifest', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.evidence, args.photos, json.loads(args.manifest.read_bytes()), args.output),
                     indent=2, ensure_ascii=False))
