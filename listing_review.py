"""Evidence-backed export and draft text for an unpublished HOLD listing."""
from copy import deepcopy
import json
from pathlib import Path
import re

from identity_evidence import PRIMARY, UNCERTAIN_CLAIM, normalized_claim
from product_evidence import AMBIGUOUS_TYPE, PHYSICAL_FIELDS, TYPE_TAIL, concise_type, photo_type, reviewed_product_type, text_value


DIRECT = {'SELLER_VERIFIED', 'PHOTO_OBSERVATION'}
DOCUMENTED = {'CATALOGUE_REFERENCE', 'CORROBORATED_REFERENCE'}
IDENTIFIER = re.compile(r'[A-Z0-9]+(?:-[A-Z0-9]+)+')
VISUAL_SUBSTITUTIONS = {frozenset(pair) for pair in ('I1', 'O0', 'S5', 'B8', 'Z2', 'G6')}
CODE_RECORDS = Path(__file__).with_name('catalogue_identifiers.json')
TITLE_FEATURE = re.compile(r'^(pierced|engraved|embossed|scalloped|folding|retractable|adjustable)\b', re.I)
TITLE_DETAIL = re.compile(r'\b(?:carved|embossed|engraved|geometric|glazed|inlaid|iridescent|patterned|ribbed|woven)\b', re.I)
VISUAL_PROSE_EXCLUDE = re.compile(
    r'\b(?:appears?|seems?|estimated|shipping|pricing|tested|operational|working|authentic)\b|'
    r'\d\s*(?:mm|cm|kg|lbs?|oz|inches|grams?)\b', re.I)
MATERIAL_REFINEMENTS = {
    'textile': r'\b(?:wool|linen|cotton|silk|hemp|felt|polyester|nylon)\b',
    'wood': r'\b(?:wood|oak|walnut|mahogany|beech|pine|teak|cedar|maple|birch|rosewood)\b',
    'metal': r'\b(?:metal|bronze|brass|steel|copper|iron|alumin(?:ium|um)|silver|gold|tin|pewter)\b',
    'glass': r'\bglass\b',
    'ceramic': r'\b(?:ceramics?|stoneware|porcelain|earthenware|terracotta)\b',
}
FORM_CLUES = {
    'panel': r'\b(?:flat|rectangular|square|planar)\b',
    'strip': r'\b(?:long and narrow|narrow strip|elongated and narrow)\b',
    'disc': r'\b(?:flat and circular|circular outline|flat round)\b',
}


def evidence_value(evidence, field, statuses):
    rows = evidence.get(field, [])
    if 'SELLER_VERIFIED' in statuses:
        seller = {normalized_claim(str(row['value'])): row['value'] for row in rows
                  if row['status'] == 'SELLER_VERIFIED'}
        if seller:
            return next(iter(seller.values())) if len(seller) == 1 else None
    values = {normalized_claim(str(row['value'])): row['value'] for row in rows if row['status'] in statuses}
    if len(values) != 1:
        return None
    key, value = next(iter(values.items()))
    disputed = [row for row in rows if row['status'] == 'CONTESTED']
    if not disputed:
        return value
    if (field != 'model' or 'PHOTO_OBSERVATION' not in statuses
            or any(normalized_claim(str(row['value'])) != key for row in disputed)):
        return None
    photographed = {slot for row in rows if row['status'] == 'PHOTO_OBSERVATION'
                    and normalized_claim(str(row['value'])) == key for slot in row.get('photos', [])}
    # A disputed research row for the same model cannot erase an independently visible model marking.
    if any(row['status'] == 'PHOTO_OBSERVATION' and row.get('marking_kind') == 'MODEL_NUMBER'
           and normalized_claim(str(row['value'])) == key and photographed.intersection(row.get('photos', []))
           for row in evidence.get('marking', [])):
        return value
    return None


def display_material(evidence):
    """Promote a compatible exact catalogue refinement while preserving seller overrides."""
    observed = evidence_value(evidence, 'material', DIRECT)
    documented = evidence_value(evidence, 'material', DOCUMENTED)
    if any(row['status'] == 'SELLER_VERIFIED' for row in evidence.get('material', [])):
        return observed
    if documented and any(row.get('catalogue_photo_match') and row['value'] == documented
                          for row in evidence.get('material', [])):
        compatible = MATERIAL_REFINEMENTS.get(normalized_claim(observed or ''))
        if not observed or (compatible and re.search(compatible, documented, re.I)):
            return documented
    return observed or evidence_value(evidence, 'material', DIRECT | DOCUMENTED)


def canonical_product_type(evidence, suggested=''):
    if review := reviewed_product_type(evidence):
        return review['type']
    if any(row['status'] == 'SELLER_VERIFIED' for row in evidence.get('type', [])):
        return photo_type(evidence)
    observed = photo_type(evidence)
    if not observed:
        return ''
    phrase = TYPE_TAIL.split(observed, maxsplit=1)[0].strip(' .,:/-')
    documented = evidence_value(evidence, 'type', DOCUMENTED)
    normalized = normalized_claim(phrase)
    values = (documented,) if AMBIGUOUS_TYPE.search(phrase) else (documented, suggested)
    for value in values:
        if (text_value(value, 65) and not AMBIGUOUS_TYPE.search(value)
                and re.search(r'(?<!\w)' + re.escape(normalized_claim(value)) + r'(?!\w)', normalized)):
            return value.strip()
    # Permit a plain description of photographed form without claiming an exact
    # museum record, purpose, construction, provenance or model.
    candidate = concise_type(suggested) if isinstance(suggested, str) else ''
    if (candidate and normalized_claim(candidate) == normalized_claim(suggested)
            and not AMBIGUOUS_TYPE.search(observed)
            and not any(row['status'] == 'CONTESTED' for row in evidence.get('type', []))):
        words = normalized_claim(candidate).split()
        observed_words = set(normalized.split())
        form = words[-1] if words else ''
        slots = {slot for row in evidence.get('type', []) if row['status'] == 'PHOTO_OBSERVATION'
                 and normalized_claim(row['value']) == normalized_claim(observed) for slot in row.get('photos', [])}
        for row in evidence.get('type', []):
            if (form in FORM_CLUES and len(words) >= 2 and form not in observed_words
                    and set(words[:-1]) <= observed_words and row['status'] == 'HYPOTHESIS'
                    and normalized_claim(row['value']) == normalized_claim(candidate)
                    and not row.get('contradictions')):
                same_photos = slots.intersection(row.get('photos', []))
                if any(feature['status'] == 'PHOTO_OBSERVATION'
                       and same_photos.intersection(feature.get('photos', []))
                       and re.search(FORM_CLUES[form], feature['value'], re.I)
                       for feature in evidence.get('feature', [])):
                    return candidate
    return concise_type(phrase) if len(phrase) > 2 else ''


def _model_marking(evidence):
    """Separate a corroborated model code from additional visible label text."""
    rows = evidence.get('model', [])
    observed = evidence_value(evidence, 'model', DIRECT)
    if not observed or ';' not in observed or any(row['status'] == 'SELLER_VERIFIED' for row in rows):
        return None
    labels = [part.strip() for part in observed.split(';')]
    codes = [part for part in labels if IDENTIFIER.fullmatch(part) and any(char.isdigit() for char in part)]
    if len(labels) != 2 or len(codes) != 1 or not all(labels):
        return None
    code = codes[0]
    visible = {row['value']: set(row.get('photos', [])) for row in evidence.get('marking', [])
               if row['status'] == 'PHOTO_OBSERVATION' and row.get('marking_kind') == 'MODEL_NUMBER'}
    common_photos = visible.get(labels[0], set()) & visible.get(labels[1], set())
    exact_code = re.compile(r'(?<![\w-])' + re.escape(code) + r'(?![\w-])', re.I)
    for row in rows:
        if not common_photos.intersection(row.get('photos', [])) or row.get('contradictions'):
            continue
        for source in row.get('references', []):
            if source['kind'] in PRIMARY and exact_code.search(source['excerpt']):
                return {'code': code, 'visible_text': observed, 'labels': labels, 'url': source['url']}
    return None


def _identifier_corrections(evidence):
    brand = evidence_value(evidence, 'brand', DIRECT)
    model = evidence_value(evidence, 'model', DIRECT)
    if not (brand and model):
        return []
    try:
        records = json.loads(CODE_RECORDS.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        records = []
    codes = {code: record['url'] for record in records
             if normalized_claim(record['brand']) == normalized_claim(brand)
             and normalized_claim(record['model']) == normalized_claim(model)
             for code in record['codes']}
    documented_model = evidence_value(evidence, 'model', DOCUMENTED)
    if documented_model and IDENTIFIER.fullmatch(documented_model):
        for row in evidence.get('model', []):
            if row['status'] in DOCUMENTED and row.get('references'):
                codes.setdefault(documented_model, row['references'][0]['url'])
    if not codes:
        return []
    corrections = []
    for observation in evidence.get('marking', []):
        if observation['status'] != 'PHOTO_OBSERVATION':
            continue
        for original in IDENTIFIER.findall(observation['value']):
            if original in codes or not any(c.isdigit() for c in original):
                continue
            matches = []
            for code in codes:
                if len(original) != len(code):
                    continue
                differences = {frozenset((a, b)) for a, b in zip(original, code) if a != b}
                if sum(a != b for a, b in zip(original, code)) == 1 and differences <= VISUAL_SUBSTITUTIONS:
                    matches.append(code)
            if len(matches) == 1:
                code = matches[0]
                correction = {'observed': original, 'value': code, 'status': 'DOCUMENT_MATCH',
                              'photos': observation.get('photos', []), 'url': codes[code]}
                if correction not in corrections:
                    corrections.append(correction)
    return corrections


def _structured_attributes(evidence, kind, identity, model_marking):
    values = {field: evidence_value(evidence, field, DIRECT | DOCUMENTED)
              for field in ('country', 'purpose', 'commercial_name')}
    for field in ('brand', 'model'):
        values[field] = evidence_value(evidence, field, DIRECT) or evidence_value(evidence, field, DIRECT | DOCUMENTED)
    values['period'] = evidence_value(evidence, 'period', DOCUMENTED | {'SELLER_VERIFIED'})
    values['material'] = display_material(evidence)
    attributes = {}
    for field, value in values.items():
        if value is None:
            continue
        rows = [row for row in evidence.get(field, []) if row['status'] in DIRECT | DOCUMENTED
                and normalized_claim(row['value']) == normalized_claim(value)]
        if rows:
            attributes[field] = {'value': value, 'evidence': deepcopy(rows)}
    if identity:
        attributes['type'] = {'value': kind, 'evidence': [deepcopy(identity)]}
    elif kind:
        attributes['type'] = {'value': kind, 'evidence': deepcopy([
            row for row in evidence.get('type', []) if row['status'] in DIRECT or (
                row['status'] in DOCUMENTED and normalized_claim(concise_type(row['value'])) == normalized_claim(kind))
        ])}
    if model_marking:
        attributes['model_marking'] = deepcopy(model_marking)
    return attributes


def export_review(evidence, suggested_type=''):
    """Keep all observations, source statuses and the original OCR in the export."""
    identity = reviewed_product_type(evidence)
    kind = canonical_product_type(evidence, suggested_type)
    model_marking = _model_marking(evidence)
    return {'type': kind, 'fields': deepcopy(evidence),
            'identity_review': deepcopy(identity),
            'attributes': _structured_attributes(evidence, kind, identity, model_marking),
            'documentary_dimensions': deepcopy([row for row in evidence.get('research_note', [])
                                                if row.get('name') == 'Catalogue dimensions'
                                                and row['status'] in DOCUMENTED]),
            'model_marking': model_marking,
            'ocr_corrections': _identifier_corrections(evidence),
            'measurements': {field: {
                'actual': evidence_value({field: [row for row in evidence.get(field, [])
                                        if row['status'] in {'PHOTO_MEASUREMENT', 'SELLER_VERIFIED'}]},
                                         field, {'PHOTO_MEASUREMENT', 'SELLER_VERIFIED'}),
                'reference': [row for row in evidence.get(field, []) if row['status'] in DOCUMENTED],
                'documentary_candidates': [row for row in evidence.get(field, [])
                                           if row['status'] in {'HYPOTHESIS', 'CONTESTED'}
                                           and any(source['kind'] in PRIMARY for source in row.get('references', []))],
                'analogs': [row for row in evidence.get(field, [])
                            if row.get('analog_references') or row.get('basis') == 'REFERENCE_ANALOG_ESTIMATE'],
                'uncertain': [row for row in evidence.get(field, [])
                              if row['status'] in {'HYPOTHESIS', 'CONTESTED'} and not row.get('analog_references')],
                'estimate': [row for row in evidence.get(field, []) if row['status'] == 'SHIPPING_ESTIMATE'
                             and row.get('basis') != 'REFERENCE_ANALOG_ESTIMATE'],
            } for field in PHYSICAL_FIELDS}}


def corrected_ocr(text, corrections):
    replacements = {row['observed']: row['value'] for row in corrections}
    return IDENTIFIER.sub(lambda match: replacements.get(match[0], match[0]), text or '')


def _marked_product_family(evidence, kind, brand, model):
    if not (brand and model and len(kind.split()) > 1):
        return None
    head = kind.split()[-1]
    pattern = re.compile(rf'{re.escape(brand)} ([A-Za-z][A-Za-z0-9 -]{{1,24}}) {re.escape(head)}', re.I)
    families = {}
    for row in evidence.get('marking', []):
        if row['status'] != 'PHOTO_OBSERVATION':
            continue
        match = pattern.fullmatch(row['value'])
        if match and not AMBIGUOUS_TYPE.search(match[1]) and normalized_claim(match[1]) not in normalized_claim(model):
            families.setdefault(normalized_claim(match[1]), match[1])
    if len(families) == 1:
        label = f'{brand} {next(iter(families.values()))} {model} {head.capitalize()}'
        if len(label) <= 80:
            return label
    return None


def _observed_title_feature(evidence):
    observed = TITLE_FEATURE.match(photo_type(evidence))
    if observed and any(row['status'] == 'PHOTO_OBSERVATION'
                        and re.search(rf'\b{re.escape(observed[1])}\b', row['value'], re.I)
                        for row in evidence.get('feature', [])):
        return observed[1].capitalize()
    return None


def _hold_identity_value(evidence, attributes, field):
    # A documented model hypothesis can be useful for research without being a specimen identifier.
    observed = evidence_value(evidence, field, DIRECT)
    entry = attributes.get(field, {})
    if observed is None and any(row.get('catalogue_photo_match') for row in entry.get('evidence', [])):
        return entry['value']
    return observed


def hold_seo_preview(review):
    """Build internal SEO text from checked fields, without pricing or shipping guesses."""
    from product_semantics import compare

    kind = review['type']
    if not kind:
        return None
    evidence = review['fields']
    attributes = review.get('attributes') or {}
    brand = _hold_identity_value(evidence, attributes, 'brand')
    model = _hold_identity_value(evidence, attributes, 'model')
    model_marking = review.get('model_marking')
    model_title = ' '.join(model_marking['labels']) if model_marking else model
    if model_marking:
        model = model_marking['code']
    material = evidence_value(evidence, 'material', DIRECT)
    reference_material = evidence_value(evidence, 'material', DOCUMENTED)
    refined_material = display_material(evidence)
    exact_material = refined_material and any(row.get('catalogue_photo_match') and row['value'] == refined_material
                                              for row in evidence.get('material', []))
    if exact_material:
        material = refined_material
    title = kind
    for value in (model_title, brand):
        if value and normalized_claim(value) not in normalized_claim(title) and len(value) + len(title) < 80:
            title = f'{value} {title}'
    title = _marked_product_family(evidence, kind, brand, model_title) or title
    commercial_name = evidence_value(evidence, 'commercial_name', DOCUMENTED)
    if commercial_name and text_value(commercial_name, 75) and not AMBIGUOUS_TYPE.search(commercial_name):
        identity = commercial_name
        if brand and not re.search(r'(?<!\w)' + re.escape(brand) + r'(?!\w)', identity, re.I):
            identity = f'{brand} {identity}'
        if model_title and not re.search(r'(?<![\w-])' + re.escape(model_title) + r'(?![\w-])', identity, re.I):
            identity = f'{identity} {model_title}'
        full_identity = review.get('identity_review')
        same_type = compare(kind, commercial_name) in {'EXACT', 'EQUIVALENT'}
        description_title = (identity if full_identity or same_type or normalized_claim(kind) in normalized_claim(identity)
                             else f'{identity} {kind}')
        if len(description_title) <= 80:
            title = description_title
        elif len(identity) <= 80:
            title = identity
    title_material = material or reference_material
    feature = _observed_title_feature(evidence)
    if title_material and normalized_claim(title_material) not in normalized_claim(title):
        if title == kind and not (exact_material and len(title_material.split()) > 3) and len(f'{title_material} {title}') <= 80:
            title = f'{title_material.title() if title_material.islower() else title_material} {title}'
        elif len(f'{title} {title_material}') <= 80:
            title += f' {title_material}'
    if feature and not re.search(rf'\b{re.escape(feature)}\b', title, re.I) and len(f'{feature} {title}') <= 80:
        title = f'{feature} {title}'
    features = list(dict.fromkeys(row['value'] for row in evidence.get('feature', [])
                                 if row['status'] == 'PHOTO_OBSERVATION' and 8 <= len(row['value']) <= 110
                                 and not UNCERTAIN_CLAIM.search(row['value'])
                                 and not VISUAL_PROSE_EXCLUDE.search(row['value'])))
    if title == kind:
        known_words = set(normalized_claim(kind).split())
        detail = next((value for value in features if 8 <= len(value) <= 38
                       and re.fullmatch(r'[\w -]+', value) and TITLE_DETAIL.search(value)
                       and not known_words.intersection(normalized_claim(value).split())), None)
        if detail and len(f'{title} - {detail}') <= 80:
            title = f'{title} - {detail}'
    specifics = {'Type': kind}
    country = _hold_identity_value(evidence, attributes, 'country')
    period = (attributes.get('period') or {}).get('value')
    for label, value in (('Brand', brand), ('Model', model), ('Material', material),
                         ('Country/Region of Manufacture', country), ('Time Period Manufactured', period)):
        if value:
            specifics[label] = value
    details = [f'Item shown in the photos: {kind}.']
    if brand and evidence_value(evidence, 'brand', DIRECT):
        details.append(f'Brand: {brand}.')
    if model_marking or (model and evidence_value(evidence, 'model', DIRECT)):
        details.append(f'Visible model marking: {model}.')
    for field, label in (('brand', 'maker'), ('model', 'model'), ('country', 'country of manufacture')):
        if evidence_value(evidence, field, DIRECT) is None:
            documented = evidence_value(evidence, field, DOCUMENTED)
            if documented and not any(row['status'] in DIRECT for row in evidence.get(field, [])):
                details.append(f'Documented {label}: {documented}.')
    if material and (not exact_material or material != reference_material):
        details.append(f'Material: {material}.')
    if reference_material and (exact_material or normalized_claim(reference_material) != normalized_claim(material or '')):
        details.append(f'Documented catalogue material: {reference_material}.')
    period = evidence_value(evidence, 'period', DOCUMENTED | {'SELLER_VERIFIED'})
    if period:
        details.append(f'Recorded period: {period}.')
    for field, label in zip(PHYSICAL_FIELDS, ('Item Weight', 'Item Length', 'Item Width', 'Item Height')):
        measurement = review.get('measurements', {}).get(field, {})
        actual = measurement.get('actual')
        unit = 'kg' if field == 'weight_kg' else 'cm'
        if type(actual) in (int, float):
            specifics[label] = f'{actual:g} {unit}'
        else:
            documented = evidence_value(evidence, field, DOCUMENTED)
            if type(documented) in (int, float):
                details.append(f'Documented {label.lower()}: {documented:g} {unit}.')
    dimensions = {row['value'] for row in review.get('documentary_dimensions', [])}
    if len(dimensions) == 1:
        details.append(f"Catalogue dimensions (reference): {next(iter(dimensions)).rstrip('.')}.")
    if features:
        details.extend(value.rstrip('.!?') + '.' for value in features[:3])
    defects = [row['value'] for row in evidence.get('defect', []) if row['status'] == 'PHOTO_OBSERVATION']
    if defects:
        details.append('Visible condition details: ' + ' '.join(defects))
    details.append('Refer to the photographs for visible condition and included parts.')
    if len(title) > 80:
        preview = title[:80]
        title = preview.rpartition(' ')[0] or preview
    return {'title': title, 'description': ' '.join(details), 'item_specifics': specifics,
            'condition_note': 'Review visible condition and included parts against the photos.',
            'seo_keywords': list(dict.fromkeys([kind, title]))}
