"""Photo-bound recognition leads and conservative measurement presentation."""

import csv
import re
from pathlib import Path

from official_product_sources import manufacturer_reference
from p111_research import regional_queries


def catalogue_photo_leads(audit):
    """Match a documented brand/model marking pair across distinct photo views."""
    frames = []
    for row in audit.get('frames', []):
        if row.get('instrument_hint'):
            continue
        words = [word.casefold() for word in row.get('ocr_candidates', [])]
        frames.append((row, words))
    leads = []
    with Path(__file__).with_name('benchmark_product_sources.csv').open(newline='', encoding='utf-8') as stream:
        for entry in csv.DictReader(stream):
            brand = entry['brand'].casefold().split()
            model = entry['model'].casefold()
            # Generic family words and bare numeric labels are weak identifiers.
            if not brand or not re.fullmatch(r'(?=.*[a-z])(?=.*\d)[a-z0-9 -]{3,40}', model):
                continue
            views = []
            for row, words in frames:
                if (not set(brand) <= set(words) or f' {model} ' not in ' ' + ' '.join(words) + ' '
                        or set(views).intersection(row.get('similar_view_candidates', []))):
                    continue
                views.append(row['photo'])
            if len(views) < 2:
                continue
            reference = manufacturer_reference(entry['brand'], entry['model'])
            if reference.get('status') == 'DOCUMENTED_MODEL_REFERENCE':
                phrase = f"{entry['brand']} {entry['model']}"
                leads.append({'status': 'REVIEW_PHOTO_MARKING', 'photos': views,
                              'reference': reference | {'object_type': entry['object_type']}, 'regional_queries': regional_queries(phrase)})
    return leads[:4]



def repeated_markings(audit):
    """Retain repeated OCR as a review queue. Never infer fields from these strings."""
    candidates = {}
    for frame in audit.get('frames', []):
        if frame.get('instrument_hint'):
            continue
        for word in frame.get('ocr_candidates', []):
            if not re.fullmatch(r'[A-ZА-ЯІЇЄ0-9-]{2,20}', word) or word.isdecimal():
                continue
            slots = candidates.setdefault(word, [])
            if not set(slots).intersection(frame.get('similar_view_candidates', [])):
                slots.append(frame['photo'])
    return [{'text': word, 'photos': slots, 'status': 'OCR_REVIEW'}
            for word, slots in candidates.items() if len(slots) >= 2][:8]

def field_estimates(card):
    """Keep estimates keyed by their card field with explicit origins."""
    estimates = dict(card.get('estimates') or {})
    measurements = card.get('measurement_references') or {}
    for field in ('length_cm', 'width_cm', 'height_cm', 'weight_kg'):
        for key, status in (('analogs', 'ANALOGUE_ESTIMATE'), ('catalogue', 'CATALOGUE_ESTIMATE')):
            row = (measurements.get(key) or {}).get(field) or {}
            prior = estimates.get(field, {}).get('status')
            if (prior in (None, 'PHOTO_ESTIMATE') or
                    (prior == 'CATALOGUE_ESTIMATE' and status == 'ANALOGUE_ESTIMATE')) and (
                    row.get('value') or (row.get('low') and row.get('high'))):
                value = row.get('value') or f"{row['low']}–{row['high']}"
                estimates[field] = {'value': value, 'status': status, 'source': row.get('source')}
    if estimates:
        card['estimates'] = estimates
    return card
