"""Explicit, one-HOLD paid admission using the already counted P094 request."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

from p109_economy import OUTPUT_LIMIT, TERRA, product_card
from s1_acceptance import StopRun
from terra_live_plan import cost
from p115_hybrid import rebuild_counted


class Paid:
    def __init__(self, bridge, store, approval_path):
        self.bridge = bridge
        self.store = store
        self.approval_path = Path(approval_path) if approval_path else None

    def approval(self):
        if self.approval_path is None:
            raise ValueError('Paid admission disabled')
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
        quality = quote['receipt'].get('vision_quality')
        if not quality or quality.get('status') != 'PHOTO_QUALITY_PASSED':
            raise ValueError('Fresh photo quality review and exact count required')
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
        if row is None or (isinstance(row, dict) and all(value is None for value in row.values())):
            return None
        if not isinstance(row, dict) or row.get('id') != job:
            raise ValueError('Paid request identity mismatch')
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

    def receive(self, job, run, reply):
        if self.store.command('receive', id=job, run=run, revision=self.bridge.revision,
                              response=reply) is not True:
            raise ValueError('Paid result outside reservation')
        self.bridge.discard(job)

    def prepare_result(self, job, row):
        reply = row['provider_response']
        usage = reply.get('usage') or {}
        if not isinstance(usage, dict):
            raise ValueError('Paid usage needs reconciliation')
        used_in, used_out = usage.get('input_tokens'), usage.get('output_tokens')
        if (reply.get('model') != TERRA or reply.get('service_tier') != 'default'
                or type(used_in) is not int or not 0 < used_in <= row['tokens']
                or type(used_out) is not int or not 0 <= used_out <= OUTPUT_LIMIT):
            raise ValueError('Paid usage needs reconciliation')
        amount = cost(TERRA, used_in, used_out, 0)
        spent = int(amount * 1000000)
        if spent > row['ceiling']:
            raise ValueError('Paid usage exceeds reservation')
        entry = {'step': 'photos', 'status': 'COMPLETE', 'input_tokens': used_in, 'output_tokens': used_out,
                 'web_calls': 0, 'metered_usd': str(amount), 'count_job': row['count_id'],
                 'input_tokens_counted': row['tokens'], 'request_sha256': row['digest'],
                 'reserved_usd': str(Decimal(row['ceiling']) / 1000000)}
        seal = row['lineage']['candidate']
        ledger = {'blind_sha256': seal['archive_sha256'], 'attempts': [entry],
                  'metered_usd': str(amount), 'profile': 'P109_ECONOMY'}
        try:
            if reply.get('status') != 'completed' or any(
                    not isinstance(item, dict) or item.get('type') not in {'message', 'reasoning'} for item in reply.get('output', [])):
                raise ValueError('Paid output not eligible for import')
            card, review = product_card(reply, seal, ledger)
        except (ValueError, KeyError, TypeError, StopRun):
            self.store.command('settle_unusable', id=job, spent=spent)
            return self.store.command('read', id=job)
        if self.store.command('finish', id=job, run=row['run'], revision=row['revision'],
                              spent=spent, result={'card': card, 'review': review, 'ledger': ledger}) is not True:
            raise ValueError('Receipt save failed')
        return self.store.command('read', id=job)

    def import_ready(self, job, directory_for, save, *, hydrate=None):
        from lotnexo_p105 import ingest, load
        from owner_photo_trial_live import APPROVAL
        from p115_research import apply_research, research
        from p115_worker import card_lock
        from p110_photo_evidence import scan

        row = self.store.command('read', id=job)
        if not row or row['state'] not in ('RECEIVED', 'RESULT_READY', 'IMPORTED'):
            return row
        with card_lock(row['case_id']):
            row = self.store.command('read', id=job)
            if row['state'] == 'RECEIVED':
                row = self.prepare_result(job, row)
            if row['state'] not in ('RESULT_READY', 'IMPORTED'):
                return row
            replay = row['state'] == 'IMPORTED'
            directory = directory_for(row['case_id'])
            case = load(directory / 'case.json')
            if case['archive_sha256'] != row['hold_sha']:
                raise ValueError('Paid HOLD changed')
            result, lineage = row['result'], row['lineage']
            current = load(directory / 'commercial.json') if (directory / 'commercial.json').is_file() else {}
            if replay and current:
                if (current.get('hold_archive_sha256') != row['hold_sha']
                        or current.get('analysis_archive_sha256') != lineage['candidate']['archive_sha256']
                        or (current.get('p115_analysis') or {}).get('job') != job):
                    raise ValueError('Imported card scope changed')
                if ('recognition_evidence' in current and
                        (current.get('evidence_recovery_revision') == 1 or not row.get('provider_response'))):
                    return row
            raw_card = result['card']
            if replay and row.get('provider_response') and 'sellable_scope' not in raw_card:
                recovered, _ = product_card(row['provider_response'], lineage['candidate'], result['ledger'])
                if recovered.get('sellable_scope'):
                    raw_card = raw_card | {'sellable_scope': recovered['sellable_scope']}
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
                        f"evidence/{case['lot']}-card.json": raw_card,
                    }.items():
                        archive.writestr(f'{APPROVAL}/{name}', json.dumps(value))
                ingest(work, bundle, economy=True)
                card = load(work / 'commercial.json')
            if replay and current:
                current.setdefault('recognition_evidence', card['recognition_evidence'])
                if row.get('provider_response'):
                    fields = current.setdefault('fields', {})
                    recovered_fields = card.get('fields') or {}
                    proof = current.setdefault('field_assessment', {})
                    owner = current.get('owner_fields') or {}
                    for field, assessment in (card.get('field_assessment') or {}).items():
                        if (field not in ('inventory', 'item_count') and field not in owner
                                and fields.get(field) in (None, '', [])
                                and recovered_fields.get(field) not in (None, '', [])
                                and assessment.get('status') in ('DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE')):
                            fields[field] = recovered_fields[field]
                            proof[field] = assessment
                    if ('inventory' in recovered_fields and not {'inventory', 'item_count'} & owner.keys()
                            and fields.get('item_count') in (None, recovered_fields['item_count'])
                            and fields.get('inventory') in (None, recovered_fields['inventory'])):
                        fields.update(inventory=recovered_fields['inventory'], item_count=recovered_fields['item_count'])
                        proof.setdefault('item_count', card['field_assessment']['item_count'])
                    current['field_coverage'] = {
                        'answered': sum(value not in (None, '', []) for value in fields.values()),
                        'total': len(fields),
                    }
                    current['scope_recovery_checked'] = True
                    current['evidence_recovery_revision'] = 1
                save(directory, 'commercial.json', current)
                return row
            if hydrate:
                hydrate(directory.name)
            album = scan(directory / 'originals.zip', ocr_budget=30, preferred_photo=case['main_photo'],
                         ocr_timeout=10, max_ocr_attempts=3)
            apply_research(card, research(directory, case, album, card))
            from p1186_intelligence import attach

            attach(card, album)
            card['p115_analysis'] = {'job': job, 'status': 'PAID_COMPLETE', 'spent_usd_micros': row['spent']}
            save(directory, 'commercial.json', card)
            if not replay:
                self.store.command('imported', id=job)
            return row | {'state': 'IMPORTED'}
