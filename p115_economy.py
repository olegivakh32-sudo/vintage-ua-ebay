"""P109 provider adapter. Only the queue worker may create a paid admission."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from p109_economy import one_request, product_card, provider, require_rate_check
from p115_hybrid import count_receipt, prepare_hold
from p115_worker import checked_case



@dataclass(frozen=True)
class Proposal:
    payload: dict
    lineage: dict
    tokens: int
    ceiling: int


class Economy:
    def __init__(self, secret, rates_path, allowed_holds, *, quotes_path=None, photo_analysis=None):
        if not secret:
            raise ValueError('P094 binding unavailable.')
        scope = json.loads(allowed_holds)
        if not isinstance(scope, dict) or not scope or any(
            not re.fullmatch(r'[a-f0-9]{32}', case_id) or not isinstance(seal, str)
            or not re.fullmatch(r'[a-f0-9]{64}', seal) for case_id, seal in scope.items()
        ):
            raise ValueError('Paid analysis needs explicit case and HOLD scope.')
        self.allowed_holds = scope
        self.post = provider(secret)
        self.rates_path = Path(rates_path)
        self.quotes_path = Path(quotes_path) if quotes_path else None
        self.photo_analysis = photo_analysis

    def check_rates(self):
        require_rate_check(json.loads(self.rates_path.read_bytes()), datetime.now(timezone.utc))

    def prepare(self, job, root, work, free):
        if not job.get('seal') or self.allowed_holds.get(job.get('case_id')) != job['seal'] or job.get('result') is not None:
            return None
        if self.quotes_path is None or self.photo_analysis is None:
            return None
        self.check_rates()
        case, data = checked_case(root, job)
        # Legacy grants remain isolated from permanent billing.
        decision = json.loads((case / 'commercial.json').read_bytes()) if (case / 'commercial.json').is_file() else {}
        if len(set(data['photo_sha256'])) != len(data['photo_sha256']):
            return None
        if decision.get('analysis_archive_sha256') or data['lot'] in {'LOT-001', 'LOT-002', 'LOT-003', 'LOT-004'}:
            return None
        approved = json.loads(self.quotes_path.read_bytes()).get(job['case_id'])
        if not isinstance(approved, dict):
            return None
        prepared = prepare_hold(case, self.photo_analysis(case), work,
                                role_overrides=approved.get('role_overrides'))
        keys = ('hold_sha256', 'candidate_sha256', 'payload_sha256')
        if any(approved.get(key) != prepared.receipt[key] for key in keys):
            return None
        rate = json.loads(self.rates_path.read_bytes())
        receipt = count_receipt(prepared, rate, self.post)
        if (receipt['status'] != 'OWNER_APPROVAL_REQUIRED'
                or any(receipt[key] != approved.get(key) for key in ('input_tokens', 'maximum_usd'))):
            return None
        ceiling = int(Decimal(receipt['maximum_usd']) * 1_000_000)
        return Proposal(prepared.payload, prepared.lineage, receipt['input_tokens'], ceiling)

    def send_once(self, proposal):
        self.check_rates()
        planned = Decimal(proposal.ceiling) / 1_000_000
        def check_reservation(amount):
            if amount != planned:
                raise ValueError('Reservation mismatch.')
        seal = proposal.lineage['candidate']
        response, entry = one_request(proposal.payload, self.post, check_reservation, lambda _: None,
                                      planned, photo_count=len(seal['photo_sha256']),
                                      prior_count=proposal.tokens, input_ceiling=proposal.tokens,
                                      count_provenance={'count_source':'P115_DIRECT_PREFLIGHT'})
        ledger = {'blind_sha256':seal['archive_sha256'], 'attempts':[entry],
                  'metered_usd':entry['metered_usd'], 'profile':'P109_ECONOMY'}
        product, review = product_card(response, seal, ledger)
        return {'lineage':proposal.lineage,'card':product,'review':review,'ledger':ledger}, int(
            Decimal(entry['metered_usd']) * 1_000_000)
