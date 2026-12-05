"""Score frozen independent references without rewarding missing predictions."""

import argparse
from collections import defaultdict
import csv
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from urllib.parse import urlsplit

from commercial_evidence import normalized
from s1_acceptance import durable_report


def documented_cohort(path):
    """Reuse reviewed manufacturer/museum facts and photo provenance."""
    with path.open(newline='', encoding='utf-8') as stream:
        rows = list(csv.DictReader(stream))
    cohort = {}
    for row in rows:
        if (not row['reference_id'] or row['reference_id'] in cohort
                or urlsplit(row['fact_url']).scheme != 'https'):
            raise ValueError('INVALID_COHORT_REFERENCE')
        fields = {}
        for column, name in (('object_type', 'type'), ('brand', 'brand'), ('model', 'model'),
                             ('material', 'material'), ('catalog_dimensions', 'catalog_dimensions')):
            if row[column] and (name != 'model' or row['model_scope'] == 'exact'):
                fields[name] = {'value': row[column], 'source': row['fact_url']}
        cohort[row['reference_id']] = {'group': row['group'], 'fields': fields,
                                       'photo_sha256': row['sha256'], 'photo_source': row['photo_source']}
    return cohort


def match(actual, expected):
    if 'absolute_tolerance' not in expected:
        return normalized(actual) == normalized(expected['value'])
    if not isinstance(actual, dict) or actual.get('unit') != expected.get('unit'):
        return False
    try:
        value = Decimal(str(actual['value']))
        reference = Decimal(str(expected['value']))
        tolerance = Decimal(str(expected['absolute_tolerance']))
        return all(x.is_finite() for x in (value, reference, tolerance)) and 0 <= tolerance and abs(value - reference) <= tolerance
    except (InvalidOperation, KeyError, TypeError):
        return False


def score(cohort, predictions):
    fields = defaultdict(lambda: {'matched': 0, 'incorrect': 0, 'missing': 0})
    groups = defaultdict(lambda: {'matched': 0, 'incorrect': 0, 'missing': 0})
    for item, case in cohort.items():
        for name, expected in case['fields'].items():
            if not expected.get('source') or urlsplit(expected['source']).scheme != 'https':
                raise ValueError('REFERENCE_SOURCE_REQUIRED')
            actual = predictions.get(item, {}).get(name)
            result = ('missing' if actual in (None, '') else 'matched' if match(actual, expected) else 'incorrect')
            fields[name][result] += 1
            groups[case['group']][result] += 1

    def metrics(counts):
        good, wrong, missing = (counts[key] for key in ('matched', 'incorrect', 'missing'))
        observed = good + wrong
        total = observed + missing
        return counts | {'accuracy_percent': round(good / observed * 100, 2) if observed else None,
                         'coverage_percent': round(observed / total * 100, 2) if total else None}

    overall = {name: sum(count[name] for count in fields.values()) for name in ('matched', 'incorrect', 'missing')}
    return {'cases': len(cohort), 'overall': metrics(overall),
            'fields': {name: metrics(count) for name, count in sorted(fields.items())},
            'groups': {name: metrics(count) for name, count in sorted(groups.items())}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, default=Path('benchmark_acceptance_cohort.csv'))
    parser.add_argument('--supplement', type=Path, help='Frozen independent additional field references')
    parser.add_argument('--predictions', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    options = parser.parse_args()
    cohort = documented_cohort(options.reference)
    if options.supplement:
        for item, fields in json.loads(options.supplement.read_bytes()).items():
            if item not in cohort or set(fields) & set(cohort[item]['fields']):
                parser.error('supplement must add new fields to known reference items')
            cohort[item]['fields'].update(fields)
    durable_report(options.report, score(cohort, json.loads(options.predictions.read_bytes())))


if __name__ == '__main__':
    main()
