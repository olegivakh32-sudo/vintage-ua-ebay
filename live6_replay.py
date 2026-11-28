"""Replay the five completed Live 6 lots without provider or marketplace requests."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import requests

from ai_pilot import _public_catalogue_url
from s1_acceptance import LotFailure, run_lots
from terra_live_plan import (API, CONTINUATION_ARCHIVE, CONTINUATION_REVISION, FINAL_LOT,
                             PHOTO_COUNTS, Live6Budget, continuation_checkpoint, sealed_photos)


def replay(output):
    historical = continuation_checkpoint()
    with ZipFile(CONTINUATION_ARCHIVE) as archive:
        ledger = json.loads(archive.read('results/run.json'))
        replies = {(row['lot'], row['step']): (row['input_tokens_counted'],
                   json.loads(archive.read('results/' + row['response_file'])))
                   for row in ledger['attempts'] if row.get('response_file')}
        before = {lot: json.loads(archive.read(f'results/{lot}-card.json'))['draft']
                  for lot in PHOTO_COUNTS if lot != FINAL_LOT}

    class ReplayBudget(Live6Budget):
        cohort = {lot: PHOTO_COUNTS[lot] for lot in before}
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
            app, 'OPENAI_API_KEY', 'offline-archive'):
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
            'hold_reopened': card['review_card']['hold_reopened'],
            'measurements': draft['product_export']['measurements'],
            'market_valuation': draft['market_valuation'],
        }
    return {'mode': 'offline_replay', 'prior_run': historical['previous_run'],
            'archived_responses': len(budget.used), 'new_provider_requests': 0,
            'new_provider_cost_usd': '0', 'lots': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    print(json.dumps(replay(parser.parse_args().output), indent=2, ensure_ascii=False))
