"""P109 provider adapter. Only the queue worker may create a paid admission."""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from owner_photo_trial import verified_inputs
from p109_economy import OUTPUT_LIMIT, TERRA, one_request, payload_for, product_card
from p109_economy import provider, require_rate_check, token_count, verified_lineage
from p110_photo_evidence import scan
from p114_economy_prep import prepare
from p115_worker import checked_case
from terra_live_plan import cost


@dataclass(frozen=True)
class Proposal:
    payload: dict
    lineage: dict
    tokens: int
    ceiling: int


class Economy:
    def __init__(self, secret, rates_path, allowed_holds):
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

    def check_rates(self):
        require_rate_check(json.loads(self.rates_path.read_bytes()), datetime.now(timezone.utc))

    def prepare(self, job, root, work, free):
        if not job.get('seal') or self.allowed_holds.get(job.get('case_id')) != job['seal'] or job.get('result') is not None:
            return None
        self.check_rates()
        case, data = checked_case(root, job)
        source = case / 'originals.zip'
        # Legacy grants remain isolated from permanent billing.
        decision = json.loads((case / 'commercial.json').read_bytes()) if (case / 'commercial.json').is_file() else {}
        if decision.get('analysis_archive_sha256') or data['lot'] in {'LOT-001', 'LOT-002', 'LOT-003', 'LOT-004'}:
            return None
        pack = work / 'optimized'
        prepare(case, pack, scan(source))
        candidate = pack / 'candidate.zip'
        seal, lineage = verified_lineage(candidate, source, json.loads((pack / 'lineage-map.json').read_bytes()))
        with TemporaryDirectory(dir=work) as location:
            checked, paths = verified_inputs(candidate, Path(location))
            if checked != seal:
                raise ValueError('Analysis package changed.')
            payload = payload_for(paths)
        tokens = token_count(payload, self.post)
        ceiling = int(cost(TERRA, tokens, OUTPUT_LIMIT, 0) * 1_000_000)
        return Proposal(payload, lineage, tokens, ceiling) if ceiling <= 40_000 else None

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
