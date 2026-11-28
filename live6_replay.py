"""Replay all six completed Live 6 lots without provider or marketplace requests."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import requests

from ai_pilot import _public_catalogue_url
from acceptance_stage import sha
from s1_acceptance import LotFailure, run_lots
from terra_live_plan import (API, CONTINUATION_ARCHIVE, CONTINUATION_REVISION, FINAL_LOT, PHOTO_COUNTS,
                             Live6Budget, continuation_checkpoint, final_photo_checkpoint, sealed_photos)

FINAL_RUN = 46180262266
FINAL_ARCHIVE = CONTINUATION_ARCHIVE.with_name(f'lotnexo-live6-{FINAL_RUN}-evidence.zip')
FINAL_SHA = '2a4b145c08b7c28b90c97348dd6fc71c14c1a18f5531d64cb2531d689483feb2'


def replay(output, documents=None):
    continuation_checkpoint()
    final_photo_checkpoint()
    if sha(FINAL_ARCHIVE) != FINAL_SHA:
        raise ValueError('Final Live 6 archive differs from its recorded checksum')
    replies, before = {}, {}
    for path, lots in ((CONTINUATION_ARCHIVE, list(PHOTO_COUNTS)[:-1]), (FINAL_ARCHIVE, [FINAL_LOT])):
        with ZipFile(path) as archive:
            ledger = json.loads(archive.read('results/run.json'))
            replies.update({(row['lot'], row['step']): (row['input_tokens_counted'],
                            json.loads(archive.read('results/' + row['response_file'])))
                            for row in ledger['attempts'] if row.get('response_file')})
            before.update({lot: json.loads(archive.read(f'results/{lot}-card.json'))['draft'] for lot in lots})

    class ReplayBudget(Live6Budget):
        cohort = PHOTO_COUNTS
        used = []

        def send(self, request, session, kwargs):
            key = self.pending[:2]
            if key not in replies and key[1] == 'details':
                self.pending = None
                raise LotFailure('OPTIONAL_RESPONSE_NOT_ARCHIVED')
            if key not in replies or key in self.used:
                self.stop('UNEXPECTED_ARCHIVE_REQUEST')
            count, saved = replies[key]

            def recorded_response(session, method, url, **kwargs):
                assert method == 'POST' and url in (API + '/responses/input_tokens', API + '/responses')
                body = {'input_tokens': count} if url.endswith('/input_tokens') else saved
                return response(200, body)

            result = super().send(recorded_response, session, kwargs)
            self.used.append(key)
            return result

    def response(status, body):
        result = requests.Response()
        result.status_code = status
        result._content = json.dumps(body).encode()
        return result

    def no_network(session, method, url, **kwargs):
        if method.upper() == 'GET' and _public_catalogue_url(url):
            return response(503, {})
        raise AssertionError('Unexpected network request in replay')

    import app

    budget = ReplayBudget(output, CONTINUATION_REVISION)
    with TemporaryDirectory() as root, patch.object(requests.Session, 'request', no_network), patch.object(
            app, 'OPENAI_API_KEY', 'offline-archive'), patch.dict('os.environ', {
                'VINTAGE_PRIMARY_DOCUMENTS_FILE': str(documents) if documents else '',
            }):
        inputs = sealed_photos(Path(root))
        run_lots(budget, {lot: inputs[lot] for lot in before}, output)
    if budget.used != list(replies):
        raise RuntimeError('An archived response was missing or used out of order')
    results = {}
    for lot, old in before.items():
        card = json.loads((output / f'{lot}-card.json').read_bytes())
        draft = card['draft']
        results[lot] = {
            'before': old['product_export']['type'], 'after': draft['product_export']['type'],
            'title_before': old['title'], 'title_after': draft['title'],
            'hold_reopened': card['review_card']['hold_reopened'],
            'measurements': draft['product_export']['measurements'],
            'archive_taxonomy': old['category_review'],
            'replay_taxonomy': draft['category_review'],
            'market_valuation': draft['market_valuation'],
            'shipping_status': draft['shipping_status'],
            'compliance': draft['compliance_review'],
        }
    return {'mode': 'offline_replay', 'final_run': FINAL_RUN,
            'archived_responses': len(budget.used), 'new_provider_requests': 0,
            'new_provider_cost_usd': '0', 'lots': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--documents', type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.output, args.documents), indent=2, ensure_ascii=False))
