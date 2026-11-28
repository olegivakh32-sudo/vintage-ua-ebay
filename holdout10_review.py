"""Evaluate H10 offline after the paid runner has released its results."""
import argparse
from decimal import Decimal
import json
from pathlib import Path

from acceptance_stage import sha
from holdout10_acceptance import CAP, PHOTO_COUNTS, REFERENCE, REFERENCE_SHA, STAGE, sealed_plan
from multiview_review import FIELDS, review_run
from visual_protocol import machine_object


def references():
    if sha(REFERENCE) != REFERENCE_SHA:
        raise ValueError('H10 evaluator references changed')
    rows = json.loads(REFERENCE.read_bytes())
    if [row['lot'] for row in rows] != list(PHOTO_COUNTS):
        raise ValueError('H10 evaluator reference cohort differs from sealed photos')
    return {row['lot']: {field: row[field] for field in FIELDS if row.get(field)}
            | {'primary_source': [row['source']], 'period': row.get('documented_period')}
            for row in rows}


def stage_components(card):
    draft = card.get('draft') or {}
    exported = draft.get('product_export') or {}
    category = draft.get('category_review') or {}
    measurements = exported.get('measurements') or {}
    title = (draft.get('title') or '').strip()
    stages = card.get('stage_http') or {}
    visual = machine_object(card.get('analysis') or '', 'AUTO_FACTS_JSON')
    researched = machine_object(card.get('identification') or '', 'IDENTITY_JSON')
    return {'photo_analysis_http': stages.get('visual'), 'search_http': stages.get('research'),
            'visual_type': visual.get('object_type'), 'research_type': researched.get('type'),
            'stage_messages': card.get('stage_messages') or [],
            'title': title or None, 'title_in_ebay_limit': 0 < len(title) <= 80,
            'description': draft.get('description'), 'category': category.get('status'),
            'category_reason': category.get('reason'), 'ebay_leaf': category.get('id'),
            'missing_required_specifics': category.get('missing_aspects'),
            'item_specifics': draft.get('item_specifics') or {},
            'quote': draft.get('shipping_usd'), 'shipping': draft.get('shipping_status'),
            'market': draft.get('market_valuation'), 'compliance': draft.get('compliance_review'),
            'hold_reopened': (card.get('review_card') or {}).get('hold_reopened') is True,
            'actual_measurements': {field: row['actual'] for field, row in measurements.items()
                                    if row.get('actual') is not None},
            'nominal_measurements': {field: row['reference'] for field, row in measurements.items()
                                     if row.get('reference')}}


def review(results, revision, judgments):
    plan = sealed_plan(verify_runtime=False)
    reference = {lot: {field: value for field, value in row.items() if value} for lot, row in references().items()}
    baseline = {'stages': {STAGE: plan}, 'algorithm_revision': revision, 'reference_sha256': REFERENCE_SHA}
    summary = review_run(baseline, STAGE, reference, results, judgments)
    cost = summary['cost']
    if Decimal(cost['metered_usd']) + Decimal(cost['unsettled_reserve_usd']) > CAP:
        raise ValueError('Archived spending or unsettled exposure exceeded approval')
    summary['components'] = {}
    summary['exact_identities'] = {}
    for lot, row in summary['lots'].items():
        path = results / f'{lot}-card.json'
        summary['components'][lot] = stage_components(json.loads(path.read_bytes()) if path.exists() else {})
        statuses = [row['identity']['status']]
        if 'model' in reference[lot]:
            statuses.append(row['model']['status'])
        summary['exact_identities'][lot] = ('CORRECT' if all(status == 'CORRECT' for status in statuses)
                                            else 'INCORRECT' if 'INCORRECT' in statuses
                                            else 'PENDING' if 'PENDING' in statuses else 'UNCONFIRMED')
    correct = list(summary['exact_identities'].values()).count('CORRECT')
    summary['correct_identities'] = correct
    summary['pilot_identity_checkpoint_met'] = (summary['paid_run_status'] == 'AWAIT_INDEPENDENT_REVIEW'
                                                  and correct >= plan['minimum_correct']
                                                  and not summary['admitted']
                                                  and 'PENDING' not in summary['exact_identities'].values())
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', type=Path)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--judgments', type=Path)
    args = parser.parse_args()
    verdicts = json.loads(args.judgments.read_bytes()) if args.judgments else {}
    print(json.dumps(review(args.results, args.revision, verdicts), ensure_ascii=False, indent=2))
