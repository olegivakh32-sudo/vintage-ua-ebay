"""Compare completed sales in their native markets and currencies."""

from datetime import date
from decimal import Decimal
from statistics import median
from urllib.parse import urlsplit

from commercial_evidence import normalized
from market_evidence import completed_sale_valuation
from market_profit import RATE_URL, amount


def ukrainian_sales(records, subject, *, as_of):
    match_fields = ('identity', 'condition', 'completeness')
    key = tuple(normalized(subject.get(field) or '') for field in match_fields)
    if any(value in ('', 'unknown', 'unresolved', 'untested', 'not specified') for value in key):
        return {'status': 'NEEDS_VERIFIED_SUBJECT', 'currency': 'UAH', 'price': None, 'sales': []}
    accepted, conflicts = {}, set()
    for row in records:
        if (row.get('currency') != 'UAH' or row.get('status') != 'SOLD'
                or row.get('verification') != 'MARKETPLACE_COMPLETED_SALE'
                or tuple(normalized(row.get(field) or '') for field in match_fields) != key):
            continue
        price = amount(row.get('item_price_uah'))
        try:
            sold = date.fromisoformat(row['sold_date'])
            url = urlsplit(row['url'])
            if url.scheme != 'https' or url.username or url.password or url.port not in (None, 443):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        host = url.hostname or ''
        if (host not in {'www.olx.ua', 'olx.ua', 'violity.com', 'www.violity.com'}
                or not url.path.strip('/') or not price or not 0 <= (as_of - sold).days <= 180):
            continue
        identity = (host.removeprefix('www.'), url.path.rstrip('/'))
        sale = {'url': row['url'], 'sold_date': sold.isoformat(), 'item_price_uah': str(price)}
        if identity in accepted and any(sale[k] != accepted[identity][k] for k in ('sold_date', 'item_price_uah')):
            conflicts.add(identity)
        else:
            accepted.setdefault(identity, sale)
    sales = [row for key, row in accepted.items() if key not in conflicts]
    price = median(Decimal(row['item_price_uah']) for row in sales) if len(sales) >= 3 else None
    return {'status': 'MEDIAN_COMPLETED_SALES' if price is not None else 'NEEDS_MATCHED_SALES',
            'currency': 'UAH', 'price': str(price.quantize(Decimal('.01'))) if price is not None else None, 'sales': sales}


def compare_markets(us_sales, ua_sales, subject, *, as_of, rate=None):
    us = completed_sale_valuation(us_sales, subject, as_of=as_of)
    ua = ukrainian_sales(ua_sales, subject, as_of=as_of)
    output = {'US': us, 'UA': ua, 'status': 'NEEDS_COMPARABLE_SALES', 'ua_in_usd': None}
    if us['price'] is None or ua['price'] is None:
        return output
    output['status'] = 'NEEDS_CURRENT_NBU_RATE'
    try:
        effective = date.fromisoformat(rate['effective_on'])
        value = amount(rate['value'])
        if rate['source'] != RATE_URL or not value or not 0 <= (as_of - effective).days <= 3:
            return output
    except (ValueError, TypeError, KeyError):
        return output
    output.update(status='COMPARABLE_GROSS_ITEM_PRICES', rate=rate,
                  ua_in_usd=str((Decimal(ua['price']) / value).quantize(Decimal('.01'))))
    return output
