"""Read-only audit of archived catalogue and specimen evidence."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from commercial_evidence import normalized
from product_evidence import catalogue_type_phrase
from s1_acceptance import durable_report

ROOT = Path('test_artifacts/recognition')


def load(path):
    return json.loads(path.read_bytes())


def compare(replay):
    references = {row['lot']: row for row in load(ROOT / 'lotnexo-repair10-reference.json')}
    previous = load(ROOT / 'lotnexo-r10-46245207009-review.json')['lots']
    if len(replay) != len(references) or {row['lot'] for row in replay} != set(references):
        raise ValueError('REPLAY_SCOPE_MISMATCH')
    results = []
    with ZipFile(ROOT / 'lotnexo-r10-46245207009-evidence.zip') as archive:
        for row in replay:
            lot = row['lot']
            ref = references[lot]
            card = json.loads(archive.read(f'results/{lot}-card.json'))
            evidence = (card.get('review_card') or {}).get('evidence') or {}
            title, source = ref['source_record'], ref['source']
            def canonical_url(value):
                url = urlsplit(value)
                return url.scheme, (url.hostname or '').removeprefix('www.'), url.path.rstrip('/')
            exact = any(
                item.get('catalogue_photo_match') is True and item.get('status') == 'CATALOGUE_REFERENCE'
                and normalized(item.get('value')) == normalized(title)
                and any(canonical_url(s['url']) == canonical_url(source) for s in item.get('references', []))
                for item in evidence.get('commercial_name', [])
            )
            judgements = {}
            for version in ('before', 'after'):
                value = row[f'{version}_type']
                if not value:
                    judgement = 'MISSING'
                elif exact and normalized(value) in {normalized(title), normalized(catalogue_type_phrase(title))}:
                    judgement = 'CONFIRMED'
                elif (previous[lot]['identity']['status'] == 'CORRECT'
                      and normalized(value) == normalized(previous[lot]['identity']['reported'])):
                    judgement = 'CONFIRMED'
                else:
                    judgement = 'UNCONFIRMED'
                judgements[version] = judgement
            results.append(row | {'identity': judgements, 'source': source, 'catalogue_title': title,
                                  'material_matches_catalogue': bool(row['material']) and normalized(row['material']) ==
                                  normalized(ref.get('material'))})
    return results


def metrics(rows, version):
    answers = [r for r in rows if r['identity'][version] != 'MISSING']
    verified = sum(r['identity'][version] == 'CONFIRMED' for r in answers)
    return {'confirmed': verified, 'answers': len(answers), 'reference_fields': len(rows),
            'unconfirmed_answers': len(answers) - verified, 'missing_answers': len(rows) - len(answers),
            'conservative_accuracy_percent': round(100 * verified / len(answers), 2) if answers else None,
            'confirmed_coverage_percent': round(100 * verified / len(rows), 2) if rows else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('replay', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    existing = load(args.replay)
    r10 = compare(existing['R10']['rows'])
    references = load(ROOT / 'lotnexo-acceptance-56-reference.json')
    records = [{key: row[key] for key in ('reference_id', 'identity', 'material', 'source_url',
                'photo_sha256', 'source_sha256') if row.get(key)} for row in references]
    durable_report(args.report, {'r10': r10, 'before': metrics(r10, 'before'), 'after': metrics(r10, 'after'),
                                  'unchanged_holdouts': {name: {'products': len(existing[name]['rows']),
                                                               'changed': existing[name]['changed']}
                                                         for name in ('H10', 'N12')},
                                  'source_anchored_reference_records': records, 'new_paid_requests': 0})


if __name__ == '__main__':
    main()
