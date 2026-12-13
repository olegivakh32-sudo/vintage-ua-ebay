"""Compare public candidate thumbnails locally without sending lot images."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import re

from PIL import Image, ImageOps
import requests

# Public OLX picture URLs returned by the marketplace, never arbitrary URLs.
IMAGE_URL = re.compile(
    r'https://ireland\.apollo\.olxcdn\.com(?::443)?/v1/files/[a-z0-9]+-[A-Z]{2}/image(?:;s=\d{1,4}x\d{1,4})?'
)


def visual_candidates(audit, urls):
    from p110_photo_evidence import image_signature

    frames = [(row['photo'], int(row['visual_signature'], 16)) for row in audit.get('frames', [])
              if not row.get('instrument_hint') and re.fullmatch('[0-9a-f]{16}', row.get('visual_signature', ''))]
    allowed = list(dict.fromkeys(url for url in urls[:40] if isinstance(url, str) and IMAGE_URL.fullmatch(url)))[:8]
    if not frames or not allowed:
        return []

    def compare(url):
        try:
            with requests.get(url.split(';')[0] + ';s=640x0', stream=True, timeout=(4, 6),
                              allow_redirects=False) as response:
                if response.status_code != 200 or not response.headers.get('Content-Type', '').startswith('image/'):
                    return {'url': url, 'status': 'UNAVAILABLE'}
                data = bytearray()
                for block in response.iter_content(64 * 1024):
                    data.extend(block)
                    if len(data) > 1024 * 1024:
                        return {'url': url, 'status': 'UNAVAILABLE'}
            with Image.open(BytesIO(data)) as image:
                if image.width * image.height > 4_000_000:
                    return {'url': url, 'status': 'UNAVAILABLE'}
                signature = image_signature(ImageOps.exif_transpose(image))
            distance, frame = min(((signature ^ value).bit_count(), photo) for photo, value in frames)
            return {'url': url, 'status': 'VISUAL_REVIEW', 'nearest_photo': frame, 'distance': distance}
        except (requests.RequestException, OSError, ValueError, Image.DecompressionBombError):
            return {'url': url, 'status': 'UNAVAILABLE'}

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(compare, allowed))
    return sorted(rows, key=lambda row: row.get('distance', 65))


def listing_thumbnails(urls, *, phrase=None, observations=None):
    """Read a few already discovered public OLX listings for their preview images."""
    from html.parser import HTMLParser
    from urllib.parse import urlsplit

    class Preview(HTMLParser):
        image = None
        title = ''
        price = ''
        currency = ''
        category = ''

        def handle_starttag(self, tag, attributes):
            if tag == 'meta':
                values = dict(attributes)
                if values.get('property') == 'og:image':
                    self.image = values.get('content')
                if values.get('property') == 'og:title':
                    self.title = values.get('content') or ''
                if values.get('property') == 'product:price:amount':
                    self.price = values.get('content') or ''
                if values.get('property') == 'product:price:currency':
                    self.currency = values.get('content') or ''
                if values.get('property') == 'product:category':
                    self.category = values.get('content') or ''

    found = []
    for url in urls[:6]:
        target = urlsplit(url)
        if (target.scheme != 'https' or target.netloc != 'www.olx.ua'
                or not target.path.startswith('/d/') or '/obyavlenie/' not in target.path):
            continue
        try:
            with requests.get(url, stream=True, timeout=(4, 6), allow_redirects=False) as response:
                if response.status_code != 200:
                    continue
                parser = Preview()
                for index, chunk in enumerate(response.iter_content(16 * 1024), 1):
                    text = chunk.decode('utf-8', errors='replace')
                    parser.feed(text)
                    if '</head>' in text.lower():
                        break
                    if len(parser.rawdata) > 64 * 1024:
                        break
                    # Bound the number of bytes processed even on malformed pages.
                    if index >= 8:
                        break
                if (parser.image and IMAGE_URL.fullmatch(parser.image)
                        and (phrase is None or matching_olx_title(phrase, parser.title))):
                    found.append(parser.image)
                    if observations is not None:
                        observations.append({'url': url, 'image_url': parser.image, 'title': parser.title[:160],
                                             'category': parser.category[:120], 'status': 'ASKING_PRICE_LEAD',
                                             'price': parser.price if parser.currency == 'UAH' and
                                             re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,2})?', parser.price) else None,
                                             'currency': 'UAH' if parser.currency == 'UAH' else None})
        except (requests.RequestException, OSError, ValueError):
            continue
    return found


def matching_olx_title(phrase, title):
    expected = set(re.findall(r"[\w’'-]{3,}", phrase.casefold()))
    words = set(re.findall(r"[\w’'-]{3,}", title.casefold()))
    if not expected or not words:
        return False
    return all(token in words or any(len(token) >= 5 and re.fullmatch(r'[а-яіїєґ]+', token) and word.startswith(token[:-1]) for word in words)
               for token in expected)


def discover_olx_status(phrase):
    """Bounded public discovery. Retail offers remain unverified search leads."""
    from urllib.parse import quote

    if not phrase:
        return {'status': 'NOT_APPLICABLE', 'urls': []}
    base = 'https://www.olx.ua'
    query = quote('-'.join(phrase[:120].split()), safe='')
    url = f'{base}/uk/list/q-{query}/'
    try:
        with requests.get(url, stream=True, timeout=(4, 6),
                          allow_redirects=False) as response:
            if response.status_code != 200:
                return {'status': f'HTTP_{response.status_code}', 'urls': [], 'request_url': url}
            data = bytearray()
            for chunk in response.iter_content(32 * 1024):
                data.extend(chunk)
                if len(data) >= 384 * 1024:
                    break
                if re.search(rb'href="/d/uk/obyavlenie/', data):
                    # The next part often contains neighboring listing links.
                    matches = re.findall(rb'href="(/d/uk/obyavlenie/[a-zA-Z0-9_-]+\.html)', data)
                    if len(set(matches)) >= 4:
                        break
            matches = re.findall(rb'href="(/d/uk/obyavlenie/[a-zA-Z0-9_-]+\.html)', data)
            return {'status': 'DISCOVERY_ONLY', 'request_url': url,
                    'urls': [base + match.decode('ascii') for match in list(dict.fromkeys(matches))[:4]]}
    except (requests.RequestException, OSError, ValueError):
        return {'status': 'UNAVAILABLE', 'urls': [], 'request_url': url}


def discover_olx_listings(phrase):
    return discover_olx_status(phrase)['urls']
