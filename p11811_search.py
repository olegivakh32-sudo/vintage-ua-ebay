"""Bounded discovery from photo observations, with auditable source outcomes."""
import requests

from concurrent.futures import ThreadPoolExecutor
import re

from commercial_evidence import archive_search, catalogue_fallback, query_plan
from p111_research import met_discovery
from p112_visual_search import discover_olx_status
from product_semantics import search_names


def fragment(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w .,'&()/+-]{3,80}", value):
        return ''
    return ' '.join(value.split())


def hypotheses(identity, evidence, fields, proof):
    def observed(name):
        return list(dict.fromkeys(fragment(row.get('value')) for row in evidence.get(name, [])))[:3]

    features = list(filter(None, observed('feature') + observed('symbol')))
    material = fragment(fields.get('material')) if (proof.get('material') or {}).get('status') in {
        'DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE'} else ''
    rows = [('identity', identity),
            ('structure', ' '.join(features[:2])),
            ('construction', ' '.join(filter(None, [material, *features[-2:]])))]
    typed = fields.get('type') if (proof.get('type') or {}).get('status') in {
        'DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE'} else None
    identifiers = [fragment(fields.get(field)) for field in ('brand', 'model')
                   if (proof.get(field) or {}).get('status') in {'DIRECT_EVIDENCE', 'DOCUMENTED_REFERENCE'}]
    rows.extend(('semantic_alias', ' '.join(filter(None, [alias, *identifiers])))
                for alias in search_names(typed or identity))
    result = {}
    for kind, phrase in rows:
        if phrase and len(phrase) <= 160:
            result.setdefault(phrase.casefold(), {'kind': kind, 'query': phrase})
    return list(result.values())


def cleveland(phrase):
    try:
        with requests.get('https://openaccess-api.clevelandart.org/api/artworks/',
                          params={'q': phrase, 'limit': 5}, stream=True,
                          timeout=(4, 8), allow_redirects=False) as response:
            if response.status_code != 200:
                return {'status': f'HTTP_{response.status_code}', 'urls': []}
            raw = bytearray()
            for chunk in response.iter_content(4096):
                raw.extend(chunk)
                if len(raw) > 128_000:
                    return {'status': 'RESPONSE_TOO_LARGE', 'urls': []}
        import json
        rows = json.loads(raw)['data']
        if not isinstance(rows, list):
            raise ValueError('Invalid catalogue result')
        records = [{'title': row.get('title'), 'url': f"https://www.clevelandart.org/art/{row['accession_number']}",
                    'materials': row.get('technique'), 'measurements': row.get('measurements')}
                   for row in rows[:5] if isinstance(row, dict) and
                   re.fullmatch(r'[0-9][0-9.a-z-]{1,35}', str(row.get('accession_number', '')))]
        return {'status': 'DISCOVERY_ONLY', 'urls': [row['url'] for row in records], 'records': records}
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return {'status': 'UNAVAILABLE', 'urls': []}


def search(hypotheses, *, online):
    if not online:
        return []
    tasks = []
    for candidate in hypotheses:
        if candidate['kind'] == 'identity':
            continue  # The primary commercial audit already issues this query.
        if re.search(r'[а-яіїєґ]', candidate['query'], re.IGNORECASE):
            tasks.append((candidate, 'olx.ua', discover_olx_status, candidate['query']))
        plan = query_plan(candidate['query'])
        tasks.extend([(candidate, 'archive.org', archive_search, plan),
                      (candidate, 'wikidata.org', catalogue_fallback, plan),
                      (candidate, 'metmuseum.org', met_discovery, candidate['query']),
                      (candidate, 'clevelandart.org', cleveland, candidate['query'])])

    def fetch(task):
        candidate, source, retrieve, argument = task
        result = retrieve(argument)
        status = result['status']
        if status == 'DISCOVERY_ONLY':
            status = 'RESULTS' if result['urls'] else 'NO_RESULTS'
        return candidate | {'source': source, 'status': status,
                            'request_url': result.get('request_url'), 'urls': result.get('urls', []), 'records': result.get('records', []), 'evidence_status': 'UNVERIFIED_LEADS'}

    with ThreadPoolExecutor(max_workers=3) as executor:
        return list(executor.map(fetch, tasks))
