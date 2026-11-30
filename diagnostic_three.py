"""Prepare the blind three-object diagnostic. The CLI performs offline validation only."""
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from identity_evidence import ALTERNATE_OUTPUT_TOKENS, ALTERNATE_RESEARCH_PREFIX, normalized_claim
from multiview_acceptance import blind_inputs
from product_evidence import photo_type
from recognition_research import numbered_evidence
from s1_acceptance import StopRun, run_lots
from terra_live_plan import STEPS, TERRA, Live6Budget, billable_input, cost
from visual_protocol import machine_object


STAGE = 'D3'
LOTS = ('D3-01', 'D3-02', 'D3-03')
ALTERNATE = (TERRA, 'medium', 6000, ALTERNATE_OUTPUT_TOKENS, 1)
OPTIONAL = {'alternate': 1, 'details': 1}
PROFILES = {'photos': STEPS['photos'], 'research': STEPS['research'],
            'alternate': ALTERNATE, 'details': STEPS['details']}
MAX_CALLS = Counter(photos=3, research=3) + Counter(OPTIONAL)


def reserves():
    return {step: cost(model, billable_input(base, output, searches), output, searches)
            for step, (model, _, base, output, searches) in PROFILES.items()}


CAP = sum((reserve * MAX_CALLS[step] for step, reserve in reserves().items()), Decimal(0))


def verified_inputs(archive, manifest, output):
    phase = manifest['blind']
    if (manifest.get('stage') != STAGE or tuple(phase['lots']) != LOTS
            or set(phase['lots']) != phase['photo_counts'].keys()
            or any(type(count) is not int or not 1 <= count <= 3 for count in phase['photo_counts'].values())
            or sha256(archive.read_bytes()).hexdigest() != phase['sha256']):
        raise StopRun('D3_BLIND_INPUT_MISMATCH')
    with ZipFile(archive) as package, TemporaryDirectory() as private:
        expected = {f'{lot}/{number:02}.jpg' for lot, count in phase['photo_counts'].items()
                    for number in range(1, count + 1)} | {'photos.json'}
        if (sorted(package.namelist()) != sorted(expected | {'TASK.txt'})
                or any(not 0 < member.file_size <= 10_000_000 for member in package.infolist())):
            raise StopRun('D3_UNEXPECTED_PACKAGE_MEMBER')
        if sha256(package.read('TASK.txt')).hexdigest() != phase['task_sha256']:
            raise StopRun('D3_TASK_MISMATCH')
        blind = Path(private) / 'photos.zip'
        with ZipFile(blind, 'w') as photos:
            for name in sorted(expected):
                photos.writestr(name, package.read(name))
        return blind_inputs(blind, phase, output)


class DiagnosticBudget(Live6Budget):
    """Use the existing request ledger and add one capped escalation slot."""
    steps = PROFILES
    optional_limits = OPTIONAL
    stage_name = STAGE
    total_cap = new_spend_limit = CAP

    def __init__(self, output, revision, manifest, taxonomy_token=None):
        self.cohort = manifest['blind']['photo_counts']
        self.blind_sha = manifest['blind']['sha256']
        self.reference_sha = manifest['sealed_evaluator_sha256']
        super().__init__(output, revision, taxonomy_token)

    def live_environment(self):
        # Route the one optional hook through the local diagnostic selector.
        return super().live_environment() | {'VINTAGE_RESEARCH_DETAILS': '1'}

    def research_step(self, text):
        if text.startswith(ALTERNATE_RESEARCH_PREFIX):
            return 'alternate'
        return super().research_step(text)

    def skip_optional(self, lot, before=None):
        for name, step in self.sequence[len(self.attempts):]:
            if name != lot or step == before or step not in OPTIONAL:
                break
            self.attempts.append({'lot': lot, 'step': step, 'status': 'SKIPPED',
                                  'reason': 'DIAGNOSTIC_OPTION_NOT_SELECTED'})
            self.save()

    def bind(self, lot, original):
        content = original['input'][0]['content']
        step = self.research_step(content[0]['text']) if original.get('tools') else 'photos'
        if step in OPTIONAL and self.status == 'RUNNING' and not self.pending:
            if any(row['lot'] == lot and row['step'] in OPTIONAL and row['status'] != 'SKIPPED'
                   for row in self.attempts):
                self.stop('D3_ONE_OPTIONAL_PASS_PER_LOT')
            self.skip_optional(lot, before=step)
        return super().bind(lot, original)

    def finish_lot(self, lot):
        self.skip_optional(lot)


def escalation_needed(first_identity, evidence):
    """A model's confidence score alone must never authorize a change of identity."""
    conflicts = any(row.get('status') == 'CONTESTED' for field in ('type', 'model', 'brand')
                    for row in evidence.get(field, []))
    status = str(first_identity.get('identity_status') or '').upper()
    if conflicts or status in {'AMBIGUOUS', 'CONFLICT'}:
        return True
    if status not in {'', 'UNKNOWN', 'PARTIAL', 'PROBABLE', 'UNRESOLVED'}:
        return False
    observed = photo_type(evidence)
    return not observed or normalized_claim(observed) != normalized_claim(str(first_identity.get('type') or ''))


def run_diagnostic(budget, lots, output, application, *, offline_transport):
    """Only exercise the proposed route through an explicitly supplied offline transport."""
    import requests

    if not callable(offline_transport):
        raise TypeError('The D3 preparation requires an offline transport')
    details = application._p026_research_details
    alternate = application._p026_alternate_research

    def choose(analysis, items, identification, market, image_frames, structure, picker_id):
        evidence, _, _ = application._product_evidence_for_review(analysis, identification, market, items, {}, {})
        evidence = evidence or {}
        first = machine_object(identification, 'IDENTITY_JSON')
        if escalation_needed(first, evidence):
            if budget.optional_used('alternate') >= OPTIONAL['alternate']:
                return market
            scenes = application._photo_model_scenes(picker_id, len(items), analysis)
            marks = application._auto_facts_from_analysis(analysis).get('markings', [])
            labels = application._picker_label_observations(analysis, items, scenes)
            context = numbered_evidence(labels, marks, evidence, scenes, len(items))
            frames = [part for pair in image_frames.values() for part in pair]
            updated = alternate(analysis, items, identification, market, context, frames, picker_id,
                                model=TERRA, effort='medium', search_calls=ALTERNATE[-1])
            if updated != market:
                return updated
        if budget.optional_used('details') < OPTIONAL['details']:
            return details(analysis, items, identification, market, image_frames, structure, picker_id)
        return market

    with (patch.object(application, '_p026_research_details', choose),
          patch.object(requests.Session, 'request', side_effect=offline_transport, autospec=True)):
        run_lots(budget, lots, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('manifest', type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as work:
        manifest = json.loads(args.manifest.read_bytes())
        lots = verified_inputs(args.archive, manifest, Path(work))
    print(json.dumps({'lots': len(lots), 'photos': sum(map(len, lots.values())),
                      'paid_calls': 0, 'max_calls': dict(MAX_CALLS), 'maximum_usd': str(CAP),
                      'reservations_usd': {key: str(value) for key, value in reserves().items()}}))


if __name__ == '__main__':
    main()
