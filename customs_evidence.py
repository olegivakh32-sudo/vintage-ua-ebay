"""Source-gated tariff leads for a UA-to-US draft."""

import re
from urllib.parse import urlsplit

from product_evidence import text_value


AUTHORITIES = {
    'UKTZED': {'customs.gov.ua', 'cabinet.customs.gov.ua', 'zakon.rada.gov.ua'},
    'US_HTS': {'hts.usitc.gov', 'www.usitc.gov', 'rulings.cbp.gov'},
}


def tariff_candidates(proposal, cited_urls):
    """Record cited leads. A matching source domain cannot prove legal applicability."""
    matches = {}
    rows = proposal.get('candidates')
    for row in rows[:8] if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        system, value, url, reason = (row.get(field) for field in ('system', 'code', 'url', 'basis'))
        if not all(isinstance(part, str) for part in (system, value, url, reason)) or system not in AUTHORITIES:
            continue
        if not re.fullmatch(r'[0-9 .]{10,18}', value) or not text_value(reason, 240) or url not in cited_urls:
            continue
        code = re.sub(r'[ .]', '', value)
        if not re.fullmatch(r'[0-9]{10}', code) or code[:2] == '00':
            continue
        try:
            target = urlsplit(url)
        except ValueError:
            continue
        if target.scheme != 'https' or target.netloc not in AUTHORITIES[system]:
            continue
        matches.setdefault(system, {}).setdefault(code, {'system': system, 'code': code,
                                                        'url': url, 'basis': reason.strip(),
                                                        'confidence': 'REQUIRES_CLASSIFICATION_REVIEW'})
    candidates = [next(iter(codes.values())) for codes in matches.values() if len(codes) == 1]
    conflicts = [system for system, codes in matches.items() if len(codes) > 1]
    return {'status': 'SOURCE_REVIEW' if candidates or conflicts else 'UNVERIFIED',
            'candidates': candidates, 'conflicts': conflicts}
