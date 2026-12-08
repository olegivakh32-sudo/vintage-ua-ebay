"""Presentation and provisional commercial calculations for the isolated HOLD app."""

from market_profit import amount

STATUS_LABELS = {
    'CLEAR': 'Перевірку пройдено',
    'REVIEW': 'Потрібна перевірка',
    'BLOCK': 'Продаж заблоковано',
    'TAXONOMY_MATCH': 'Категорію підтверджено',
    'NEEDS_SALE_SCOPE': 'Уточніть, що саме входить у пропозицію',
    'MEDIAN_COMPLETED_SALES': 'Медіана підтверджених продажів',
    'TARIFF_ESTIMATE': 'Попередній тариф перевізника',
    'NEEDS_VERIFIED_PACKED_MEASUREMENTS': 'Потрібні габарити й вага посилки',
    'SOURCE_REVIEW': 'Є джерело, потрібна перевірка',
    'UNVERIFIED': 'Підтвердження відсутнє',
    'PACKED_WEIGHT_ESTIMATE': 'Попередній тариф, потрібна перевірка габаритів',
}


def status_label(status):
    return STATUS_LABELS.get(status, 'Потрібна перевірка')


def provisional_shipping(result, package):
    """Display the tariff band as a scenario without asserting eligibility."""
    if result.get('status') != 'NEEDS_VERIFIED_PACKED_MEASUREMENTS' or 'weight_kg' not in result['missing']:
        return result
    from app import PRIME_US_RATE_REVISION, PRIME_US_RATES, PRIME_US_SOURCE, _ukrposhta_prime_us_shipping

    axes = [amount((package.get(field) or {}).get('value')) if field not in result['missing'] else None
            for field in ('length_cm', 'width_cm', 'height_cm')]
    quote = _ukrposhta_prime_us_shipping('0.5', *axes) if all(axes) else {}
    band = dict(PRIME_US_RATES)[500]
    outside_limits = any(value is not None and value > 60 for value in axes)
    outside_limits |= sum(value for value in axes if value is not None) > 90
    return result | {
        'status': 'PACKED_WEIGHT_ESTIMATE',
        'packed_weight_kg': 0.5,
        'packed_weight_basis': 'ASSUMED_500_G',
        'conditional_postage_usd': None if outside_limits else quote.get('base_usd', band),
        'tariff_source': PRIME_US_SOURCE,
        'tariff_revision': PRIME_US_RATE_REVISION,
        'includes_duties': False,
    }
