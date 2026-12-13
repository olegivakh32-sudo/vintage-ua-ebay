"""Count the quality-approved photo cohort using the fixed free P109 endpoint."""

import argparse
from pathlib import Path
import json
import os
from tempfile import TemporaryDirectory

from p109_economy import OUTPUT_LIMIT
from p115_hybrid import CountOnly, exact_count, prepare_hold


def quotes(root, counter):
    cohort = json.loads((root / 'cohort.json').read_bytes())
    if len(cohort) > 10 or len({row['lot'] for row in cohort}) != len(cohort):
        raise ValueError('Unexpected benchmark scope')
    results = []
    for row in cohort:
        directory = root / row['lot']
        seal = row['seal']
        with TemporaryDirectory() as temp:
            prepared = prepare_hold(directory, {'hold_archive_sha256': seal['archive_sha256'],
                'worker': row['quality']['selected'], 'roles': {}}, Path(temp),
                role_overrides={str(slot): 'product' for slot in row['quality']['selected']})
        tokens = exact_count(prepared, counter.post_count)
        priced = {'lot': row['lot'], 'type_reference': row['type'], 'catalogue_category': row['category'],
                  'input_tokens': tokens, 'maximum_micros': tokens + OUTPUT_LIMIT * 5,
                  'paid_requests': 0, 'budget_reserved': False,
                  'payload_sha256': prepared.receipt['payload_sha256'],
                  'candidate_sha256': prepared.receipt['candidate_sha256'],
                  'sources': [{'source': item['source'], 'sha256': item['sha256'], 'view': item['view'],
                               'license': item['license'], 'license_url': item['license_url'],
                               'creator': item['creator']} for item in row['photos']],
                  'selected_photos': prepared.receipt['source_indices']}
        results.append(priced)
        print('::notice title=P118.8 lot count::' + json.dumps(priced, ensure_ascii=True, separators=(',', ':')), flush=True)
    return {'counted_lots': len(results), 'input_tokens': sum(row['input_tokens'] for row in results),
            'maximum_micros': sum(row['maximum_micros'] for row in results),
            'within_per_lot_input_cap': all(row['input_tokens'] <= 18_000 for row in results),
            'paid_requests': 0, 'budget_reserved': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    report = quotes(args.root, CountOnly(os.environ['P094_PILOT_OPENAI_API_KEY']))
    (args.root / 'count-summary.json').write_text(json.dumps(report, separators=(',', ':')))
