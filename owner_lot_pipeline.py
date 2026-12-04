"""Zero-cost intake and evidence review for protected owner-photo analysis."""

import argparse
from datetime import datetime
from hashlib import file_digest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from ai_pilot import inspect_photos
from listing_review import export_review, hold_seo_preview
from owner_photo_trial import quote, verified_inputs
from s1_acceptance import durable_report


def intake(archive, *, lot, expected_sha, photo_count):
    """Verify exact originals and derive photo diagnostics without a network request."""
    with TemporaryDirectory(prefix='lotnexo-intake-') as temporary:
        seal, photos = verified_inputs(archive, Path(temporary))
        if (seal['lot'] != lot or seal['archive_sha256'] != expected_sha
                or len(photos) != photo_count or len(set(seal['photo_sha256'])) != photo_count):
            raise ValueError('ORIGINALS_DO_NOT_MATCH_SEAL')
        checks = inspect_photos(photos)
    return {'seal': seal, 'photos': checks, 'quote': quote(), 'paid_requests': 0}


def discover(roots, *, size, digest):
    """Find the sealed package by size and hash, without trusting its filename."""
    for root in roots:
        paths = (root,) if root.is_file() else root.rglob('*')
        for path in paths:
            if not path.is_file() or path.stat().st_size != size:
                continue
            with path.open('rb') as stream:
                if file_digest(stream, 'sha256').hexdigest() == digest:
                    return path
    return None


def review(card, ledger):
    """Check existing evidence and keep missing commercial fields in review."""
    from app import _p083_compliance

    review_card = card.get('review_card') or {}
    draft = card.get('draft') or {}
    product = export_review(review_card.get('evidence') or {})
    seo = hold_seo_preview(product)
    customs = draft.get('customs_review') or {'status': 'UNVERIFIED'}
    compliance = _p083_compliance(draft | {'hold_preview': True, 'customs_review': customs})
    market = draft.get('market_valuation') or {'status': 'NEEDS_MATCHED_SALES', 'price': None}
    shipping = draft.get('shipping_review') or {}
    category = draft.get('category_review') or {'status': 'UNVERIFIED'}
    shipping_status = draft.get('shipping_status') or 'NEEDS_VERIFIED_MEASUREMENTS'
    stages = card.get('stage_http') or {}
    checks = {
        'recognition': stages.get('visual') == 200 and bool(product['type']),
        'research': stages.get('research') == 200,
        'attributes': any(field.get('evidence') for field in product['attributes'].values()),
        'seo': bool(seo),
        'category': bool(card.get('category_id')),
        'price': market.get('status') == 'MEDIAN_COMPLETED_SALES' and market.get('price') is not None,
        'shipping_estimate': shipping.get('estimated_usd') is not None,
        'customs_candidates': bool(customs.get('candidates')),
        'hold': review_card.get('draft_status') == 'HOLD' and review_card.get('hold_reopened') is True,
    }
    unresolved = [name for name, passed in checks.items() if not passed]
    if ledger.get('status') != 'AWAIT_INDEPENDENT_REVIEW':
        unresolved.append('metering')
    return {
        'lot': card['lot'],
        'status': 'BLOCK' if compliance['status'] == 'BLOCK' else 'REVIEW',
        'publication_enabled': False,
        'checks': checks,
        'unresolved': unresolved,
        'recognition': {
            'type': product['type'],
            'identity_review': product['identity_review'],
            'observations': review_card.get('observations') or [],
        },
        'sources': review_card.get('reference_decisions') or [],
        'attributes': product['attributes'],
        'seo': seo,
        'category': category | {'verified_id': card.get('category_id'),
                                'candidate': review_card.get('unverified_category')},
        'pricing': market,
        'shipping': shipping | {'status': shipping_status, 'measurements': product['measurements']},
        'customs': customs,
        'compliance': compliance,
        'metering': {key: ledger.get(key) for key in
                     ('status', 'reason', 'approved_usd', 'metered_usd', 'unsettled_reserve_usd')},
    }


def main():
    from owner_photo_trial_live import ARCHIVE_BYTES, ARCHIVE_SHA, LOT, PHOTO_COUNT

    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    prepare = modes.add_parser('intake', help='Locate and validate the sealed LOT-004 package')
    prepare.add_argument('roots', type=Path, nargs='+')
    prepare.add_argument('--report', type=Path, required=True)
    recheck = modes.add_parser('review', help='Rebuild a commercial review from private evidence')
    recheck.add_argument('evidence', type=Path)
    recheck.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.mode == 'review':
        card = json.loads((args.evidence / f'{LOT}-card.json').read_bytes())
        ledger = json.loads((args.evidence / 'run.json').read_bytes())
        if card.get('lot') != LOT or ledger.get('blind_sha256') != ARCHIVE_SHA:
            parser.error('EVIDENCE_DOES_NOT_MATCH_LOT_004')
        result = review(card, ledger)
        durable_report(args.report, result)
        print(result['status'])
        return
    archive = discover(args.roots, size=ARCHIVE_BYTES, digest=ARCHIVE_SHA)
    result = {'lot': LOT, 'expected_originals': PHOTO_COUNT, 'paid_requests': 0, 'quote': quote()}
    if archive is None:
        result.update(status='ORIGINALS_NOT_FOUND', verified_originals=0)
    else:
        result.update(intake(archive, lot=LOT, expected_sha=ARCHIVE_SHA, photo_count=PHOTO_COUNT))
        valid_rates = datetime.now(ZoneInfo('Europe/Kyiv')).date().isoformat() < result['quote']['rate_review_date']
        status = 'AWAITING_APPROVAL' if valid_rates else 'RATE_PROFILE_EXPIRED'
        result.update(status=status, verified_originals=PHOTO_COUNT)
    durable_report(args.report, result)
    print(result['status'])


if __name__ == '__main__':
    main()
