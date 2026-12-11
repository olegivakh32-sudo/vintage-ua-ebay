from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from lotnexo_p105 import load, save_case
from p115_ebay_draft import draft_for, write_draft
import test_p107_upload


class EbayDraftTests(TestCase):
    def test_archive_preserves_cover_and_does_not_treat_estimates_as_confirmations(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = test_p107_upload.P107UploadTests.pictures(2)
            directory = root / save_case(root, 'LOT-901', [BytesIO(photo) for photo in raw], 2)
            case = load(directory / 'case.json')
            card = {'seo': {'title': 'Small ceramic dish', 'description': 'One dish as shown.'},
                    'commercial': {'valuation': {'price': '20', 'status': 'MEDIAN_COMPLETED_SALES'},
                                   'shipping': {'status': 'TARIFF_ESTIMATE'},
                                   'compliance': {'status': 'REVIEW'}}}
            draft = draft_for(case, card, [2, 1])
            self.assertFalse(draft['publication_enabled'])
            self.assertIsNone(draft['asking_price_usd'])
            self.assertIn('shipping', draft['blockers'])
            out = BytesIO()
            write_draft(directory, case, draft, out)
            with ZipFile(out) as archive:
                self.assertEqual(archive.read('photos/01.png'), raw[1])
                self.assertIn(b'Small ceramic dish', archive.read('listing-en.txt'))
            blocked = BytesIO()
            write_draft(directory, case, draft_for(case, card | {'status': 'BLOCK'}, [2, 1]), blocked)
            with ZipFile(blocked) as archive:
                self.assertEqual(set(archive.namelist()), {'ebay-draft.json', 'review-uk.txt'})

    def test_active_browse_sources_are_bound_to_identity_and_stay_separate_from_price(self):
        from datetime import datetime, timedelta, timezone
        from p115_ebay_draft import active_browse_evidence

        now = datetime.now(timezone.utc)
        browse = {'query': 'Film camera', 'checked_at': (now - timedelta(days=2)).isoformat(),
                  'offers': [{'url': 'https://www.ebay.com/itm/123456789', 'title': 'Film camera',
                              'price': '50', 'currency': 'USD'},
                             {'url': 'https://example.com/itm/123456789', 'title': 'Film camera',
                              'price': '40', 'currency': 'USD'}]}
        card = {'fields': {'type': 'Film camera'},
                'field_assessment': {'type': {'status': 'DIRECT_EVIDENCE'}},
                'commercial': {'ebay_browse': browse}}
        evidence = active_browse_evidence(card)
        self.assertEqual(evidence['status'], 'STALE')
        self.assertEqual(len(evidence['offers']), 1)
        draft = draft_for({'lot': 'LOT-901', 'archive_sha256': 'a' * 64}, card, [1])
        self.assertIsNone(draft['market_valuation'])
        self.assertIsNone(draft['asking_price_usd'])
        self.assertEqual(draft['active_market_evidence'], evidence)
        card['fields']['type'] = 'Radio'
        self.assertIsNone(active_browse_evidence(card))
