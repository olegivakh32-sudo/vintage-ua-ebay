"""Extract nominal specifications from locally approved primary-source text."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from identity_evidence import UNCERTAIN_CLAIM, normalized_claim
from measurement_units import metric_value


LABELS = {'product name': 'commercial_name', 'commercial name': 'commercial_name',
          'manufacturer': 'brand', 'brand': 'brand', 'model': 'model', 'material': 'material',
          'materials': 'material', 'date of manufacture': 'period', 'period': 'period',
          'country of manufacture': 'country', 'product type': 'type', 'intended use': 'purpose',
          'rated voltage': 'feature', 'power rating': 'feature', 'display': 'feature', 'capacity': 'feature',
          'connectivity': 'feature', 'battery type': 'battery'}
AXES = {'w': 'width_cm', 'h': 'height_cm', 'd': 'length_cm', 'l': 'length_cm'}
NUMBER = r'[0-9]+(?:[.,][0-9]+)?'
TRIPLE = re.compile(rf'({NUMBER})\s*[×x]\s*({NUMBER})\s*[×x]\s*({NUMBER})\s*(mm|cm)\b', re.I)
ORDER = re.compile(r'\(\s*(w(?:idth)?|h(?:eight)?|d(?:epth)?|l(?:ength)?)\s*[×x]\s*'
                   r'(w(?:idth)?|h(?:eight)?|d(?:epth)?|l(?:ength)?)\s*[×x]\s*'
                   r'(w(?:idth)?|h(?:eight)?|d(?:epth)?|l(?:ength)?)\s*\)', re.I)
MASS = re.compile(rf'(?<![\w.,])({NUMBER})\s*(kg|g)\b', re.I)
AXIS = re.compile(rf'^(width|height|depth|length)\s*:\s*({NUMBER})\s*(mm|cm)\b', re.I)


@lru_cache(maxsize=4)
def _load(path, _version):
    with Path(path).open('rb') as source:
        records = json.loads(source.read(2_000_001))
    if not isinstance(records, list) or len(records) > 100:
        return ()
    return records


def approved_documents(path):
    """Read a bounded operator-reviewed registry. URLs in model output cannot add records."""
    try:
        file = Path(path)
        info = file.stat()
        return _load(file, (info.st_mtime_ns, info.st_size)) if info.st_size <= 2_000_000 else ()
    except (OSError, ValueError, TypeError):
        return ()


def _literal(value):
    return r'(?<![\w-])' + re.escape(value) + r'(?![\w-])'


def _name_in_document(name, text):
    words = re.findall(r'[^\W_]+', name.casefold())
    return bool(words) and re.search(r'(?<!\w)' + r'[\W_]*'.join(map(re.escape, words)) + r'(?!\w)', text.casefold())


def _spec_lines(text, model):
    lines = [' '.join(line.split()) for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if re.match(r'^(?:external |overall |body )?dimensions\b', line, re.I) and line.casefold() != 'dimensions/weight':
            span = [line]
            for next_line in lines[index + 1:index + 5]:
                if not re.match(r'^(?:approx\b|[0-9]|\()', next_line, re.I):
                    break
                span.append(next_line)
            value = ' '.join(span)
            match, order = TRIPLE.search(value), ORDER.search(value)
            fields = [AXES[axis[0].lower()] for axis in order.groups()] if order else []
            if match and len(set(fields)) == 3:
                for field, number in zip(fields, match.groups()[:3]):
                    yield field, number, match[4], value
        elif re.match(r'^(?:net |body )?(?:weight|mass)\b', line, re.I):
            candidates = [line]
            if not MASS.search(line):
                for offset, following in enumerate(lines[index + 1:index + 7], index + 1):
                    if re.match(_literal(model) + r'\s*:', following, re.I):
                        candidates = [following + ' ' + lines[offset + 1]] if offset + 1 < len(lines) else []
                        break
                    if offset == index + 1 and MASS.search(following):
                        candidates = [line + ' ' + following]
                        break
            for value in candidates:
                matches = list(MASS.finditer(value))
                if len(matches) == 1 and not re.search(r'\b(?:packed|shipping|gross|adapter only|up to|at least)\b', value, re.I):
                    yield 'weight_kg', matches[0][1], matches[0][2], value
        elif match := AXIS.match(line):
            yield AXES[match[1][0].lower()], match[2], match[3], line
        elif ':' in line:
            label, value = (part.strip() for part in line.split(':', 1))
            field = LABELS.get(label.casefold())
            if field and value and not UNCERTAIN_CLAIM.search(value):
                if field == 'model' and normalized_claim(value) != normalized_claim(model):
                    continue
                yield field, value, None, line


def primary_document_claims(records, source_urls, anchor, model_hint=''):
    """Only admitted citations tied to an exact photographed model can supply passport fields."""
    if not anchor:
        return []
    brand, model = anchor['brand'], anchor['model']
    claims = []
    for record in records:
        if not isinstance(record, dict) or record.get('url') not in source_urls:
            continue
        url, text = record['url'], record.get('text')
        models = record.get('models')
        if (not isinstance(models, list) or not 1 <= len(models) <= 24
                or normalized_claim(model) not in {normalized_claim(item) for item in models if isinstance(item, str)}):
            continue
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or normalized_claim(str(record.get('authority', ''))) != normalized_claim(brand)
                or not isinstance(text, str) or sha256(text.encode()).hexdigest() != record.get('text_sha256')
                or not re.search(_literal(model), text, re.I)):
            continue
        rows = list(_spec_lines(text, model))
        # The identity hint supplies a candidate label. The approved text must
        # independently contain that label and the exact code.
        hint = re.fullmatch(r'(.{3,70})\s+' + _literal(model), model_hint.strip(), re.I) if isinstance(model_hint, str) else None
        if hint and _name_in_document(hint[1], text):
            rows.append(('commercial_name', hint[1], None, hint[1]))
        for field, value, unit, quote in rows:
            if len(str(value)) > 160 or (field == 'brand' and normalized_claim(value) != normalized_claim(brand)):
                continue
            if unit:
                try:
                    value = metric_value(value, unit.lower(), weight=field == 'weight_kg')
                except ValueError:
                    continue
            citation = {'url': url, 'kind': 'MANUAL', 'excerpt': quote[:300],
                        'document_id': record.get('document_sha256', record['text_sha256'])}
            claim = {'field': field, 'value': value, 'status': 'CATALOGUE_REFERENCE', 'photos': anchor['photos'],
                     'references': [citation], 'contradictions': []}
            if unit:
                claim['specimen_basis'] = 'NOMINAL'
            if field == 'feature':
                claim['name'] = quote.split(':', 1)[0]
            if claim not in claims:
                claims.append(claim)
    return claims
