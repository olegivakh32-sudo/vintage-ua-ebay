"""Read-only lookup in a reviewed manufacturer reference inventory."""
import csv
from pathlib import Path
from urllib.parse import urlsplit


def key(value):
    return ' '.join(str(value or '').casefold().split())


def manufacturer_reference(brand, model, *, inventory=None):
    if not key(brand) or not key(model):
        return {'status': 'NEEDS_VERIFIED_BRAND_AND_MODEL'}
    source = inventory or Path(__file__).with_name('benchmark_product_sources.csv')
    with source.open(newline='', encoding='utf-8') as stream:
        rows = [row for row in csv.DictReader(stream)
                if (key(row['brand']), key(row['model'])) == (key(brand), key(model))]
    if len(rows) != 1:
        return {'status': 'REVIEW', 'reason': 'NO_UNIQUE_MANUFACTURER_RECORD'}
    row = rows[0]
    url = urlsplit(row['source_url'])
    if url.scheme != 'https' or not url.hostname or url.username or url.password:
        return {'status': 'REVIEW', 'reason': 'INVALID_MANUFACTURER_SOURCE'}
    return {'status': 'DOCUMENTED_MODEL_REFERENCE', 'reference_id': row['reference_id'],
            'source': row['source_url'], 'checked_on': row['checked_on'], 'brand': row['brand'],
            'model': row['model'], 'catalogue_attributes': row['confirmed_attributes'],
            'scope_limit': row['scope']}
