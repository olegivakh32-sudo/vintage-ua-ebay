"""Permanent worker for verified HOLD files. Paid calls require an explicit admission."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from owner_photo_trial import verified_inputs
from p108_analysis import INTAKE_LIMIT
from p110_photo_evidence import scan
from p111_research import photo_audit_leads
from p114_recognition import catalogue_photo_leads, repeated_markings


def checked_case(root, job):
    from lotnexo_p105 import case_directory, load

    path = case_directory(root, job['case_id'])
    case = load(path / 'case.json')
    seal, _ = verified_inputs(path / 'originals.zip', max_frames=INTAKE_LIMIT)
    if (case['archive_sha256'] != job['seal'] or seal['archive_sha256'] != job['seal']
            or seal['lot'] != case['lot'] or seal['photo_sha256'] != case['photo_sha256']):
        raise ValueError('HOLD_SCOPE_MISMATCH')
    return path, case


def free_result(root, job):
    path, case = checked_case(root, job)
    audit = scan(path / 'originals.zip')
    return {'hold_archive_sha256': case['archive_sha256'], 'free_analysis': {
        'photo_audit': photo_audit_leads(audit, case['photo_sha256']),
        'catalogue_photo_leads': catalogue_photo_leads(audit),
        'marking_review': repeated_markings(audit),
    }}


def process(queue, root, paid_adapter=None):
    """The adapter prepares a quote before receiving admission to send one request."""
    job = queue.claim()
    if not job:
        return False
    try:
        result = free_result(root, job)
    except (ValueError, OSError):
        queue.reject(job)
        return True
    if paid_adapter is not None and queue.enabled(job['owner']):
        from p115_queue import QueueBlocked
        from s1_acceptance import StopRun

        with TemporaryDirectory() as work:
            try:
                proposal = paid_adapter.prepare(job, root, Path(work), result)
            except (StopRun, OSError, ValueError):
                proposal = None
                result['paid_status'] = 'PRECHECK_REVIEW'
            if proposal:
                try:
                    queue.begin_paid(job, proposal.ceiling)
                except QueueBlocked as exc:
                    if str(exc) in {'LEASE_LOST', 'RESERVATION_UNVERIFIED'}:
                        raise
                    result['paid_status'] = str(exc)
                else:
                    # On ambiguity the durable IN_FLIGHT state owns the reservation.
                    # No other worker may claim it for another provider call.
                    paid, spent = paid_adapter.send_once(proposal)
                    queue.finish(job, result | {'paid_analysis': paid}, spent)
                    return True
    queue.finish(job, result)
    return True


def import_results(queue, root, save, owner, case_id):
    from lotnexo_p105 import load

    for job in queue.results(owner, case_id):
        directory, _ = checked_case(root, job)
        result = json.loads(job['result'])
        if result['hold_archive_sha256'] != job['seal']:
            raise ValueError('RESULT_SCOPE_MISMATCH')
        destination = directory / 'commercial.json'
        card = load(destination) if destination.exists() else {
            'status': 'REVIEW', 'fields': {}, 'seo': {}, 'commercial': {},
            'manufacturer_reference': {}, 'publication_enabled': False,
            'hold_archive_sha256': job['seal'], 'cost_usd': '0',
        }
        if card.get('hold_archive_sha256', job['seal']) != job['seal']:
            raise ValueError('CARD_SCOPE_MISMATCH')
        card.setdefault('research', {}).update(result['free_analysis'])
        card['p115_analysis'] = {'job': job['id'], 'status': result.get('paid_status', 'FREE_COMPLETE')}
        if 'paid_analysis' in result:
            from zipfile import ZipFile
            from lotnexo_p105 import ingest
            from owner_photo_trial_live import APPROVAL

            paid = result['paid_analysis']
            seal = paid['lineage']['candidate']
            with TemporaryDirectory() as temp:
                bundle = Path(temp) / 'result.zip'
                with ZipFile(bundle, 'w') as archive:
                    for name, body in {
                        'lineage.json': paid['lineage'], 'reservation.json': seal,
                        'evidence/run.json': paid['ledger'], 'evidence/commercial-review.json': paid['review'],
                        f"evidence/{paid['card']['lot']}-card.json": paid['card'],
                    }.items():
                        archive.writestr(f'{APPROVAL}/{name}', json.dumps(body, ensure_ascii=False))
                # Apply the existing importer against an isolated copy of state.
                tmp_case = Path(temp) / 'case'
                tmp_case.mkdir()
                (tmp_case / 'case.json').write_bytes((directory / 'case.json').read_bytes())
                (tmp_case / 'commercial.json').write_text(json.dumps(card, ensure_ascii=False))
                ingest(tmp_case, bundle, economy=True)
                card = load(tmp_case / 'commercial.json')
            card.setdefault('research', {}).update(result['free_analysis'])
            card['p115_analysis'] = {'job':job['id'],'status':'PAID_COMPLETE','spent_usd_micros':job['spent']}
        save(directory, 'commercial.json', card)
        queue.imported(job)


def serve_worker(queue, root, paid_adapter=None):
    """Run the worker. Without an adapter the process is always free."""
    import logging
    from time import sleep

    while True:
        try:
            if process(queue, root, paid_adapter):
                continue
        except Exception as error:
            logging.getLogger(__name__).error('Analysis worker error: %s', type(error).__name__)
        sleep(2)
