"""Compare completed sales in their native markets and currencies."""

from datetime import date
from decimal import Decimal
from statistics import median
from urllib.parse import urlsplit

from commercial_evidence import normalized
from market_evidence import completed_sale_valuation, same_sale_quantity
from market_profit import RATE_URL, amount
from product_semantics import same_sale_identity


def ukrainian_sales(records, subject, *, as_of):
    match_fields = ('identity', 'condition', 'completeness')
    key = tuple(normalized(subject.get(field) or '') for field in match_fields)
    if any(value in ('', 'unknown', 'unresolved', 'untested', 'not specified') for value in key):
        return {'status': 'NEEDS_VERIFIED_SUBJECT', 'currency': 'UAH', 'price': None, 'sales': []}
    accepted, conflicts = {}, set()
    for row in records:
        if (row.get('currency') != 'UAH' or row.get('status') != 'SOLD'
                or row.get('verification') != 'MARKETPLACE_COMPLETED_SALE'
                or not same_sale_quantity(row, subject)
                or not same_sale_identity(subject, row)
                or tuple(normalized(row.get(field) or '') for field in match_fields[1:]) != key[1:]):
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


def active_asking_estimate(records, subject, *, region, as_of):
    """Only recent, independently reviewed, like-for-like active offers."""
    currency, hosts = {
        'US': ('USD', {'ebay.com', 'www.ebay.com'}),
        'UA': ('UAH', {'olx.ua', 'www.olx.ua', 'violity.com', 'www.violity.com'}),
    }[region]
    fields = ('identity', 'condition', 'completeness', 'quantity')
    key = tuple(normalized(subject.get(field) or '') for field in fields)
    estimates = {}
    if all(value and value not in {'unknown', 'unresolved', 'untested', 'not specified'} for value in key):
        for row in records[:60]:
            if (row.get('status') != 'ACTIVE' or row.get('currency') != currency
                    or row.get('verification') != 'INDEPENDENT_REVIEW'
                    or not same_sale_identity(subject, row)
                    or tuple(normalized(row.get(field) or '') for field in fields[1:]) != key[1:]):
                continue
            try:
                url = urlsplit(row['url'])
                age = (as_of - date.fromisoformat(row['observed_on'])).days
                seller = normalized(row.get('seller_id') or '')
                price = amount(row.get('item_price'))
                if (url.scheme != 'https' or url.hostname not in hosts or url.username or url.password
                        or url.port not in (None, 443) or not url.path.strip('/')
                        or not 0 <= age <= 30 or not seller or not price):
                    continue
            except (KeyError, TypeError, ValueError):
                continue
            estimates.setdefault(seller, {'price': price, 'url': row['url']})
    offers = list({row['url'].split('?')[0].split('#')[0]: row for row in estimates.values()}.values())
    values = [row['price'] for row in offers]
    return {'status': 'ACTIVE_ASKING_ESTIMATE' if len(values) >= 2 else 'INSUFFICIENT_ACTIVE_MATCHES',
            'confidence': 'LOW' if len(values) >= 2 else None, 'currency': currency, 'count': len(values),
            'price': str(median(values).quantize(Decimal('.01'))) if len(values) >= 2 else None,
            'sources': [row['url'] for row in offers]}
