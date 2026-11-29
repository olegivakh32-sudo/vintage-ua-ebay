"""Evaluate the R10 archive separately from the credentialed blind runner."""
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from acceptance_stage import sha
from holdout10_review import stage_components
from listing_review import DIRECT, DOCUMENTED, evidence_value
from multiview_review import FIELDS, grade, reported_fields, review_run
from repair10_acceptance import (
    ALGORITHM, ARCHIVE, ARTIFACTS, CAP, PHOTO_COUNTS, PLAN, REFERENCE_SHA, STAGE, read_frozen_plan,
)

REFERENCE = ARTIFACTS / 'lotnexo-repair10-reference.json'
COMPARISON = ARTIFACTS / 'lotnexo-repair10-comparison.zip'


def sealed_references(plan):
    if sha(REFERENCE) != REFERENCE_SHA:
        raise ValueError('R10 references changed')
    if sha(COMPARISON) != plan['comparison_zip_sha256']:
        raise ValueError('R10 ChatGPT packet changed')
    rows = json.loads(REFERENCE.read_bytes())
    if [row['lot'] for row in rows] != list(PHOTO_COUNTS):
        raise ValueError('R10 references cover a different cohort')
    with ZipFile(ARCHIVE) as blind, ZipFile(COMPARISON) as comparison:
        if (sorted(comparison.namelist()) != sorted(blind.namelist() + ['TASK.txt'])
                or any(blind.read(name) != comparison.read(name) for name in blind.namelist())
                or sha256(comparison.read('TASK.txt')).hexdigest() != plan['task_sha256']):
            raise ValueError('R10 comparison packet differs from the sealed blind inputs')
        pictures = {row['file']: row['sha256'] for row in json.loads(blind.read('photos.json'))}
        for row in rows:
            if [photo['sha256'] for photo in row['photos']] != [
                    pictures[f"{row['lot']}/{index:02}.jpg"] for index in range(1, PHOTO_COUNTS[row['lot']] + 1)]:
                raise ValueError('R10 reference photograph binding changed')
    return {row['lot']: {field: row[field] for field in FIELDS if row.get(field)}
            | {'primary_source': [row['source']], 'period': row['documented_period']} for row in rows}


def stored_fields(card):
    draft = card.get('draft') or {}
    export = draft.get('product_export') or {}
    evidence = draft.get('product_evidence') or {}
    facts = {field: evidence_value(evidence, field, DIRECT | DOCUMENTED)
             for field in ('brand', 'model', 'period')}
    facts['model'] = (export.get('model_marking') or {}).get('code') or facts['model']
    material = ((export.get('attributes') or {}).get('material', {}).get('value')
                or (draft.get('item_specifics') or {}).get('Material')
                or evidence_value(evidence, 'material', DIRECT)
                or evidence_value(evidence, 'material', DOCUMENTED))
    return reported_fields(facts | {'identity': export.get('type'), 'material': material,
                                   'product_export': export}, {})


def review(results, revision, judgments):
    plan = read_frozen_plan()
    references = sealed_references(plan)
    binding = {'stages': {STAGE: plan}, 'algorithm_revision': revision, 'reference_sha256': REFERENCE_SHA}
    summary = review_run(binding, STAGE, references, results)
    ledger = json.loads((results / 'run.json').read_bytes())
    receipt = ledger.get('preflight') or {}
    if (receipt.get('revision') != revision or receipt.get('recognition_revision') != ALGORITHM
            or receipt.get('plan_sha256') != sha(PLAN) or receipt.get('blind_sha256') != plan['blind_sha256']
            or receipt.get('budget_usd') != str(CAP) or receipt.get('publication_disabled') is not True):
        raise ValueError('R10 run lacks its sealed preflight binding')
    cost = summary['cost']
    exposure = Decimal(cost['metered_usd']) + Decimal(cost['unsettled_reserve_usd'])
    if exposure > CAP:
        raise ValueError('Archived spending or unsettled exposure exceeded approval')

    components, reported = {}, {}
    for lot in references:
        path = results / f'{lot}-card.json'
        card = json.loads(path.read_bytes()) if path.exists() else {}
        if card and card.get('lot') != lot:
            raise ValueError('Card does not match its sealed lot')
        part = stage_components(card)
        part['main_photo'] = card.get('main_photo')
        part['photo_roles'] = card.get('photo_roles') or {}
        part['ocr'] = card.get('ocr')
        part['defects'] = card.get('defects')
        components[lot] = part
        reported[lot] = stored_fields(card) if part['hold_reopened'] else {}
    summary.update(grade(references, reported, judgments), components=components)
    exact = {}
    for lot, row in summary['lots'].items():
        required = [row['identity']['status']]
        if 'model' in references[lot]:
            required.append(row['model']['status'])
        exact[lot] = ('CORRECT' if all(value == 'CORRECT' for value in required)
                      else 'INCORRECT' if 'INCORRECT' in required
                      else 'PENDING' if 'PENDING' in required else 'UNCONFIRMED')
    reopened = sum(part['hold_reopened'] for part in components.values())
    correct = list(exact.values()).count('CORRECT')
    complete_run = summary['paid_run_status'] == 'AWAIT_INDEPENDENT_REVIEW'
    categories = Counter(part['category'] or 'NO_CATEGORY' for part in components.values())
    summary.update(exact_identities=exact, correct_identities=correct, sqlite_holds_reopened=reopened,
                   category_outcomes=dict(categories), recognized_revision=ALGORITHM, workflow_revision=revision,
                   identity_review_pending='PENDING' in exact.values(),
                   pilot_identity_checkpoint_met=(complete_run and correct >= plan['minimum_correct']
                                                  and 'PENDING' not in exact.values() and not summary['admitted']),
                   pilot_hold_checkpoint_met=reopened == plan['minimum_reopened'])
    summary['r10_checkpoint_met'] = (summary['pilot_identity_checkpoint_met'] and summary['pilot_hold_checkpoint_met']
                                    and Decimal(cost['unsettled_reserve_usd']) == 0)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', nargs='?', type=Path)
    parser.add_argument('--revision')
    parser.add_argument('--judgments', type=Path)
    args = parser.parse_args()
    if args.results:
        if not args.revision:
            parser.error('--revision is required with archived results')
        marks = json.loads(args.judgments.read_bytes()) if args.judgments else {}
        report = review(args.results, args.revision, marks)
    else:
        references = sealed_references(read_frozen_plan())
        report = {'lots': len(references), 'photos': sum(PHOTO_COUNTS.values()),
                  'reference_coverage': {field: sum(field in row for row in references.values())
                                         for field in FIELDS}, 'live': 'NOT_RUN'}
    print(json.dumps(report, ensure_ascii=False, indent=2))
