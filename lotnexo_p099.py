"""Offline commercial acceptance from frozen sources and archived adjudication."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from s1_acceptance import durable_report


FIELDS = {
    'object_identity': 'identity', 'title': 'title', 'brand': 'brand', 'model': 'model',
    'material': 'material', 'condition': 'condition', 'defects': 'defects',
    'catalog_dimensions': 'documentary_dimensions', 'actual_dimensions': 'actual_dimensions',
    'catalog_weight': 'documentary_weight', 'actual_weight': 'actual_weight',
    'ebay_category': 'category_id', 'seo': 'seo', 'price': 'price_usd',
    'shipping': 'shipping_usd', 'customs_code': 'customs_code',
}
REFERENCE_KEYS = {
    'object_identity': ('identity',), 'title': ('listing_title',), 'brand': ('brand',),
    'model': ('model',), 'material': ('material',), 'condition': ('condition',),
    'defects': ('defects',), 'catalog_dimensions': ('documentary_dimensions',),
    'actual_dimensions': ('actual_dimensions_cm', 'measured_dimensions_cm'),
    'catalog_weight': ('documentary_weight', 'documentary_weight_kg'),
    'actual_weight': ('actual_weight_kg', 'measured_weight_kg'), 'ebay_category': ('leaf_category_id',),
    'seo': ('seo_reference',), 'price': ('completed_sales',), 'shipping': ('verified_shipping_quote',),
    'customs_code': ('verified_customs_code',),
}


def frozen_cases(reference_path, review_path):
    references = json.loads(reference_path.read_bytes())
    frozen = {row['lot']: row for row in references}
    reviews = json.loads(review_path.read_bytes())['lots']
    if len(frozen) != len(references) or set(reviews) != set(frozen):
        raise ValueError('REFERENCE_REVIEW_LOT_MISMATCH')
    return [(reference, reviews[lot]) for lot, reference in frozen.items()]


def source_fields(reference):
    return {field: value for field, keys in REFERENCE_KEYS.items()
            if (value := next((reference[key] for key in keys if reference.get(key) not in (None, '', [], {})), None))
            is not None}


def verdicts(case):
    reference, review = case
    eligible = source_fields(reference)
    output = {}
    for field, name in FIELDS.items():
        item = review.get(name, {})
        status = item.get('status')
        if field not in eligible:
            output[field] = ('asserted_without_reference'
                             if item.get('reported') not in (None, '', [], {}) else 'no_reference')
        elif status in ('CORRECT', 'INCORRECT', 'UNCONFIRMED') and item.get('reference') == eligible[field]:
            output[field] = status.lower()
        else:
            output[field] = 'without_adjudicated_prediction'
    return output


def summarize(cases):
    rows = [verdicts(case) for case in cases]
    fields = {}
    for field in FIELDS:
        n = Counter(row[field] for row in rows)
        eligible = len(rows) - n['no_reference'] - n['asserted_without_reference']
        reviewed = n['correct'] + n['incorrect']
        fields[field] = {
            'reference_count': eligible, 'verified_correct': n['correct'], 'verified_incorrect': n['incorrect'],
            'unconfirmed': n['unconfirmed'], 'without_adjudicated_prediction': n['without_adjudicated_prediction'],
            'without_reference': n['no_reference'] + n['asserted_without_reference'],
            'asserted_without_reference': n['asserted_without_reference'],
            'accuracy_percent': round(100 * n['correct'] / reviewed, 2) if reviewed else None,
            'conservative_answer_accuracy_percent': round(100 * n['correct'] / (reviewed + n['unconfirmed']), 2) if reviewed + n['unconfirmed'] else None,
            'confirmed_coverage_percent': round(100 * n['correct'] / eligible, 2) if eligible else None,
        }
    return fields


def capacity(cases, *, jobs=100, workers=4):
    def run(index):
        initial = perf_counter()
        case = cases[index % len(cases)]
        row = summarize([case])
        if set(row) != set(FIELDS):
            raise ValueError('INCOMPLETE_REPLAY')
        return perf_counter() - initial

    started = perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        times = sorted(pool.map(run, range(jobs)))
    elapsed = perf_counter() - started
    return {'scope': 'LOCAL_ARCHIVED_COMMERCIAL_SCORING_ONLY', 'jobs': jobs, 'workers': workers,
            'seconds': round(elapsed, 6), 'median_seconds': round(median(times), 6),
            'p95_seconds': round(times[(95 * jobs + 99) // 100 - 1], 6),
            'needed_average_per_hour_for_100_per_day': round(100 / 24, 3),
            'local_jobs_per_hour': round(jobs * 3600 / elapsed),
            'live_capacity_verified': False}


def checksum(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, default=Path('test_artifacts/recognition'))
    args = parser.parse_args()
    cohorts = {
        'H10': ('lotnexo-holdout10-reference.json', 'lotnexo-h10-46197770958-review.json'),
        'R10': ('lotnexo-repair10-reference.json', 'lotnexo-r10-46245207009-review.json'),
    }
    report, all_cases = {}, []
    for cohort, (references, review) in cohorts.items():
        paths = args.artifacts / references, args.artifacts / review
        cases = frozen_cases(*paths)
        report[cohort] = {'lots': len(cases), 'source_sha256': [checksum(path) for path in paths],
                          'fields': summarize(cases)}
        all_cases.extend(cases)
    durable_report(args.report, {'cohorts': report, 'capacity': capacity(all_cases), 'new_paid_requests': 0})


if __name__ == '__main__':
    main()
