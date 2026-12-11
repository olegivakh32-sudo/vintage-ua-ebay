"""Permanent worker for verified HOLD files. Paid calls require an explicit admission."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from weakref import WeakValueDictionary
import json

from owner_photo_trial import verified_inputs
from p108_analysis import INTAKE_LIMIT
from p110_photo_evidence import scan
from p115_research import apply_research, research


RECOGNITION_REVISION = 7
_card_locks = WeakValueDictionary()
_locks_guard = RLock()


def card_lock(case_id):
    with _locks_guard:
        lock = _card_locks.get(case_id)
        if lock is None:
            lock = _card_locks[case_id] = RLock()
        return lock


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
    current = path / 'commercial.json'
    card = json.loads(current.read_bytes()) if current.is_file() else {}
    album = scan(path / 'originals.zip', ocr_budget=150, preferred_photo=case['main_photo'],
                 ocr_timeout=25, max_ocr_attempts=8)
    discovery = research(path, case, album, card)
    return {'hold_archive_sha256': case['archive_sha256'], 'recognition_revision': RECOGNITION_REVISION,
            'free_analysis': discovery.pop('research'), 'discovery': discovery,
            'paid_card_exists': bool(card.get('analysis_archive_sha256')
                                     or (card.get('p115_analysis') or {}).get('status') == 'PAID_COMPLETE')}


def process(queue, root, paid_adapter=None, *, save=None, hydrate=None):
    """The adapter prepares a quote before receiving admission to send one request."""
    job = queue.claim()
    if not job:
        return False
    try:
        if hydrate:
            hydrate(job['case_id'])
        result = free_result(root, job)
    except (ValueError, OSError):
        queue.reject(job)
        return True
    if (paid_adapter is not None and job.get('result') is None
            and not result.get('paid_card_exists') and queue.enabled(job['owner'])):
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
                    if save:
                        import_results(queue, root, save, job['owner'], job['case_id'])
                    return True
    queue.finish(job, result)
    if save:
        import_results(queue, root, save, job['owner'], job['case_id'])
    return True


def import_results(queue, root, save, owner, case_id, *, hydrate=None):
    with card_lock(case_id):
        _import_results(queue, root, save, owner, case_id, hydrate=hydrate)


def _import_results(queue, root, save, owner, case_id, *, hydrate=None):
    from lotnexo_p105 import load

    for job in queue.results(owner, case_id):
        if hydrate:
            hydrate(case_id)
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
        if 'discovery' in result:
            apply_research(card, result['discovery'] | {'research': result['free_analysis']})
        else:
            card.setdefault('research', {}).update(result['free_analysis'])
        analysis = {'job': job['id'], 'status': result.get('paid_status', 'FREE_COMPLETE')}
        if (card.get('p115_analysis') or {}).get('status') == 'PAID_COMPLETE':
            card['p115_enrichment'] = analysis
        else:
            card['p115_analysis'] = analysis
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
            if 'discovery' in result:
                apply_research(card, result['discovery'] | {'research': result['free_analysis']})
            else:
                card.setdefault('research', {}).update(result['free_analysis'])
            case = load(directory / 'case.json')
            evidence = scan(directory / 'originals.zip', ocr=False)
            enrichment = research(directory, case, evidence, card)
            # Retain the earlier OCR evidence while enriching the recognized identity.
            for key in ('photo_audit', 'marking_review', 'catalogue_photo_leads'):
                if key in result['free_analysis']:
                    enrichment['research'][key] = result['free_analysis'][key]
            apply_research(card, enrichment)
            card['p115_analysis'] = {'job':job['id'],'status':'PAID_COMPLETE','spent_usd_micros':job['spent']}
        save(directory, 'commercial.json', card)
        queue.imported(job)


def serve_worker(queue, root, paid_adapter=None, *, save=None, wakeup=None, paid_recovery=None, hydrate=None):
    """Run the worker. Without an adapter the process is always free."""
    import logging
    from threading import Event
    from time import monotonic

    wakeup = wakeup if wakeup is not None else Event()
    next_recovery = 0
    idle_wait = 2
    logger = logging.getLogger(__name__)
    while True:
        wakeup.clear()
        if save and monotonic() >= next_recovery:
            next_recovery = monotonic() + 30
            try:
                if paid_recovery:
                    paid_recovery()
                for case_id in queue.ready_cases('owner'):
                    try:
                        if hydrate:
                            hydrate(case_id)
                        import_results(queue, root, save, 'owner', case_id)
                    except Exception as error:
                        logger.error('Card recovery error: %s', type(error).__name__)
            except Exception as error:
                logger.error('Recovery queue error: %s', type(error).__name__)
        try:
            if process(queue, root, paid_adapter, save=save, hydrate=hydrate):
                idle_wait = 2
                continue
        except Exception as error:
            logger.error('Analysis worker error: %s', type(error).__name__)
        wakeup.wait(idle_wait)
        idle_wait = min(idle_wait * 2, 30)
