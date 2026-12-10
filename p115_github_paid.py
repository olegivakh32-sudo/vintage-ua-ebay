"""Explicit, one-HOLD paid admission using the already counted P094 request."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from p109_economy import one_request, product_card
from p115_hybrid import rebuild_counted


class Paid:
    def __init__(self, bridge, store, approval_path):
        self.bridge = bridge
        self.store = store
        self.approval_path = Path(approval_path)

    def approval(self):
        grant = json.loads(self.approval_path.read_bytes())
        if grant.get('historical_billing_verified') is not True or any(
            type(grant.get(name)) is not int for name in ('maximum_micros','day_cap_micros','month_cap_micros')
        ) or not (
            0 < grant['maximum_micros'] <= 40000
            and grant['maximum_micros'] <= grant['day_cap_micros'] <= grant['month_cap_micros'] <= 1_000_000_000
        ):
            raise ValueError('Paid approval invalid')
        expiry = datetime.fromisoformat(grant['expires_at'])
        now = datetime.now(timezone.utc)
        if expiry.tzinfo is None or not now < expiry <= now + timedelta(days=1):
            raise ValueError('Paid approval expired or too broad')
        return grant

    def rate(self):
        self.bridge.checked_rates()

    def stage(self, case_id, directory, quote_id):
        from lotnexo_p105 import load

        approved = self.approval()
        self.rate()
        case = load(directory / 'case.json')
        if (case_id, case['archive_sha256'], quote_id) != (
                approved['case_id'], approved['hold_sha256'], approved['count_id']):
            raise ValueError('Paid scope mismatch')
        commercial = directory / 'commercial.json'
        previous = load(commercial) if commercial.is_file() else {}
        if previous.get('analysis_archive_sha256') or Decimal(previous.get('cost_usd', '0')) != 0:
            raise ValueError('Existing paid analysis')
        quote = self.bridge.store.command('read', id=quote_id)
        if not quote or quote['state'] != 'COUNTED' or quote['case'] != case_id:
            raise ValueError('Missing exact count')
        with TemporaryDirectory() as work:
            derived = rebuild_counted(directory, quote['receipt'], Path(work))
        job = uuid4().hex
        self.bridge.stage_payload(job, derived, record=False)
        try:
            staged = self.store.command('stage', id=job, case=case_id, hold=case['archive_sha256'],
                                        count_id=quote_id, count_run=quote['run'], revision=self.bridge.revision,
                                        ceiling=approved['maximum_micros'], digest=derived.receipt['payload_sha256'],
                                        lineage=derived.lineage)
        except Exception:
            self.bridge.discard(job)
            raise
        if staged != job:
            self.bridge.discard(job)
            raise ValueError('Already requested or outside the exact ceiling')
        self.bridge.dispatch(job)
        return job

    def claim(self, job, run):
        row = self.store.command('read', id=job)
        if not row:
            return None
        approved = self.approval()
        self.rate()
        if (row['case_id'], row['hold_sha'], row['count_id'], row['ceiling']) != (
                approved['case_id'], approved['hold_sha256'], approved['count_id'], approved['maximum_micros']):
            raise ValueError('Paid scope mismatch')
        packed = self.bridge.verified_spool(job, row['digest'])
        reservation = self.store.command('claim', id=job, run=run, revision=self.bridge.revision,
                                         day_cap=approved['day_cap_micros'], month_cap=approved['month_cap_micros'])
        if not reservation:
            raise ValueError('Paid reservation unavailable')
        return packed, row['digest']

    def finish(self, job, run, reply):
        import gzip

        row = self.store.command('read', id=job)
        if not row or row['run'] != run or row['revision'] != self.bridge.revision or row['state'] != 'IN_FLIGHT':
            raise ValueError('Paid result outside reservation')
        packed = self.bridge.verified_spool(job, row['digest'])
        payload = json.loads(gzip.decompress(packed))
        seal = row['lineage']['candidate']
        ceiling = Decimal(row['ceiling']) / 1000000

        def check_reserved(amount):
            if amount != ceiling:
                raise ValueError('Reservation mismatch')

        result, entry = one_request(payload, lambda path, _: reply if path == '/responses' else None,
                                    check_reserved, lambda _: None, ceiling,
                                    photo_count=len(seal['photo_sha256']), prior_count=row['tokens'],
                                    input_ceiling=row['tokens'], count_provenance={'count_job': row['count_id']})
        ledger = {'blind_sha256': seal['archive_sha256'], 'attempts': [entry],
                  'metered_usd': entry['metered_usd'], 'profile': 'P109_ECONOMY'}
        card, review = product_card(result, seal, ledger)
        spent = int(Decimal(entry['metered_usd']) * 1000000)
        if self.store.command('finish', id=job, run=run, revision=self.bridge.revision,
                              spent=spent, result={'card': card, 'review': review, 'ledger': ledger}) is not True:
            raise ValueError('Receipt save failed')
        self.bridge.discard(job)

    def import_ready(self, job, directory_for, save):
        from lotnexo_p105 import ingest, load
        from owner_photo_trial_live import APPROVAL
        from p115_research import apply_research, research
        from p115_worker import card_lock
        from p110_photo_evidence import scan

        row = self.store.command('read', id=job)
        if not row or row['state'] != 'RESULT_READY':
            return row
        with card_lock(row['case_id']):
            row = self.store.command('read', id=job)
            if row['state'] != 'RESULT_READY':
                return row
            directory = directory_for(row['case_id'])
            case = load(directory / 'case.json')
            if case['archive_sha256'] != row['hold_sha']:
                raise ValueError('Paid HOLD changed')
            result, lineage = row['result'], row['lineage']
            with TemporaryDirectory() as tmp:
                work = Path(tmp)
                (work / 'case.json').write_bytes((directory / 'case.json').read_bytes())
                if (directory / 'commercial.json').is_file():
                    (work / 'commercial.json').write_bytes((directory / 'commercial.json').read_bytes())
                bundle = work / 'bundle.zip'
                with ZipFile(bundle, 'w') as archive:
                    for name, value in {
                        'lineage.json': lineage, 'reservation.json': lineage['candidate'],
                        'evidence/run.json': result['ledger'], 'evidence/commercial-review.json': result['review'],
                        f"evidence/{case['lot']}-card.json": result['card'],
                    }.items():
                        archive.writestr(f'{APPROVAL}/{name}', json.dumps(value))
                ingest(work, bundle, economy=True)
                card = load(work / 'commercial.json')
            album = scan(directory / 'originals.zip', ocr=False)
            apply_research(card, research(directory, case, album, card))
            card['p115_analysis'] = {'job': job, 'status': 'PAID_COMPLETE', 'spent_usd_micros': row['spent']}
            save(directory, 'commercial.json', card)
            self.store.command('imported', id=job)
            return row | {'state': 'IMPORTED'}
