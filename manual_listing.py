"""Seller-reviewed listing fields and evidence without a model request."""

from decimal import Decimal, DecimalException, ROUND_HALF_UP
import re

from catalog_policy import catalog_key
from measurement_units import metric_value
from product_evidence import ASPECTS, PHYSICAL_FIELDS


TEXT_FIELDS = {
    'primary_type': ('Тип товару англійською', 65),
    'title': ('Заголовок для eBay', 80),
    'description': ('Опис для покупця', 4000),
    'condition_note': ('Стан, дефекти та що входить у комплект', 1000),
    'seller_brand': ('Бренд або виробник', 65),
    'seller_model': ('Модель', 65),
    'confirmed_material': ('Матеріали через кому', 120),
    'seller_confirmed_country': ('Країна виробництва', 65),
    'seller_period': ('Період або рік виробництва', 65),
    'manual_category_id': ('ID кінцевої категорії eBay US', 12),
    'physical_item_count': ('Кількість предметів у цьому лоті', 3),
    'price': ('Ціна товару, USD', 16),
    'shipping_usd': ('Доставка у США для покупця, USD', 14),
    'weight_kg': ('Фактична вага товару, кг', 16),
    'length_cm': ('Фактична довжина, см', 16),
    'width_cm': ('Фактична ширина, см', 16),
    'height_cm': ('Фактична висота, см', 16),
    'specifics_text': ('Інші Item Specifics, один рядок «Назва: значення»', 3000),
}
TEST_STATES = {'': 'Оберіть, якщо відомо', 'Untested': 'Не тестувався', 'Tested working': 'Перевірено, працює',
               'Tested not working': 'Перевірено, не працює', 'Not applicable': 'Тестування не застосовується'}
CONDITIONS = {'': 'Оберіть стан', 'USED': 'Вживаний', 'NEW': 'Новий'}
FACT_KEYS = {'primary_type': 'Type', 'seller_brand': 'Brand', 'seller_model': 'Model',
             'confirmed_material': 'Material', 'seller_confirmed_country': 'Country of Origin',
             'seller_period': 'Time Period Manufactured'}
PROTECTED_KEYS = {catalog_key(key) for key in FACT_KEYS.values()} | {
    'item type', 'product type', 'object type', 'reel type', 'manufacturer', 'maker', 'manufacturer brand',
    'country', 'origin', 'country region of manufacture', 'country region of origin', 'country of manufacture',
    'item weight', 'item length', 'item width', 'item height', 'item dimensions', 'weight', 'dimensions',
    'length', 'width', 'height', 'package weight', 'package dimensions', 'shipping weight',
}


def _money(raw, limit, label):
    if not raw:
        return ''
    try:
        value = Decimal(raw.replace(',', '.'))
        if value.is_finite() and Decimal('0.01') <= value <= limit:
            return format(value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP), 'f')
    except DecimalException:
        pass
    raise ValueError(f'{label}: сума має бути від $0,01 до ${limit}.')


def parse_fields(form):
    values = {name: form.get(name, '').strip() for name in TEXT_FIELDS}
    for name, (label, limit) in TEXT_FIELDS.items():
        value = values[name]
        allowed = '\r\n\t' if name in {'description', 'condition_note', 'specifics_text'} else ''
        if len(value) > limit or any(ord(char) < 32 and char not in allowed for char in value):
            raise ValueError(f'{label}: перевірте формат і ліміт у {limit} символів.')
        if re.search(r'<\s*/?\s*[a-zA-Z][^<>]*>', value):
            raise ValueError(f'{label}: використовуйте звичайний текст без HTML.')
    category = values['manual_category_id']
    if category and not re.fullmatch(r'[1-9][0-9]{0,11}', category):
        raise ValueError('ID категорії має містити лише цифри та починатися з 1–9.')
    count = values['physical_item_count']
    if count and not re.fullmatch(r'[1-9][0-9]{0,2}', count):
        raise ValueError('Введіть кількість предметів від 1 до 999.')
    values['physical_item_count'] = int(count) if count else None
    for name, limit in (('price', 999999), ('shipping_usd', 9999)):
        values[name] = _money(values[name], limit, TEXT_FIELDS[name][0])
    for index, name in enumerate(PHYSICAL_FIELDS):
        try:
            measured = metric_value(values[name], 'kg' if index == 0 else 'cm', weight=index == 0)
        except ValueError:
            raise ValueError(f'{TEXT_FIELDS[name][0]}: перевірте значення.') from None
        values[name] = round(measured, 4 if index == 0 else 2) if measured is not None else None
    values['seller_tested_status'] = form.get('seller_tested_status', '')
    values['seller_declared_condition'] = form.get('seller_declared_condition', '')
    if values['seller_tested_status'] not in TEST_STATES or values['seller_declared_condition'] not in CONDITIONS:
        raise ValueError('Оберіть стан і результат тестування зі списку.')
    specifics = {}
    names = set()
    for line in values.pop('specifics_text').splitlines():
        if not line.strip():
            continue
        name, _, value = map(str.strip, line.partition(':'))
        key = catalog_key(name)
        if not key or not value or len(name) > 65 or len(value) > 65 or key in names or len(specifics) >= 30:
            raise ValueError('Для Item Specifics введіть до 30 різних рядків «Назва: значення» (до 65 символів кожне).')
        if key in PROTECTED_KEYS or re.fullmatch(r'(?:item |package |shipping )?(?:weight|length|width|height|depth|dimensions)(?: \w+)?', key):
            raise ValueError(f'Для «{name}» використайте окреме поле форми.')
        names.add(key)
        specifics[name] = value
    return values, specifics


def seller_evidence(previous, values, specifics):
    fields = {'Type': 'type', 'Material': 'material', 'Country of Origin': 'country'}
    evidence = {key: [row for row in rows if row.get('basis') != 'OWNER_LISTING_EDITOR']
                for key, rows in previous.items()}
    updated = {field: [] for field in (*PHYSICAL_FIELDS, *fields.values(), *ASPECTS.values())}
    for name, value in specifics.items():
        field = fields.get(name) or ASPECTS.get(re.sub(r'[^a-z0-9]', '', name.casefold()))
        if field and value and value not in updated[field]:
            updated[field].append(value)
    if values['condition_note'] and not updated['condition']:
        updated['condition'].append(values['condition_note'])
    for field in PHYSICAL_FIELDS:
        if values[field] is not None:
            updated[field].append(values[field])
    for field, claims in updated.items():
        old = [row for row in evidence.get(field, []) if row['status'] != 'SELLER_VERIFIED']
        manual = [{'value': value, 'status': 'SELLER_VERIFIED', 'basis': 'OWNER_LISTING_EDITOR'} for value in claims]
        for row in manual:
            if field in PHYSICAL_FIELDS:
                row['unit'] = 'kg' if field == 'weight_kg' else 'cm'
        evidence[field] = manual + old
    return {key: rows for key, rows in evidence.items() if rows}
