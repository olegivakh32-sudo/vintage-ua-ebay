from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from commercial_evidence import ResearchCache, audit
from lotnexo_p104_load import fixture
from owner_photo_trial import verified_inputs


class ScalingEvidenceTests(TestCase):
    def test_fixture_is_distinct_and_supports_maximum_photo_count(self):
        with TemporaryDirectory() as path:
            first = Path(path) / 'a.zip'
            second = Path(path) / 'b.zip'
            fixture(first, 'LOT-955', 6)
            fixture(second, 'LOT-956', 24)
            a, _ = verified_inputs(first)
            b, _ = verified_inputs(second)
            self.assertEqual((a['lot'], b['lot']), ('LOT-955', 'LOT-956'))
            self.assertEqual(len(set(a['photo_sha256'])), 6)
            self.assertEqual(len(set(b['photo_sha256'])), 24)
            self.assertFalse(set(a['photo_sha256']) & set(b['photo_sha256']))

    def test_hypothesis_does_not_trigger_exact_manufacturer_lookup(self):
        with TemporaryDirectory() as path:
            attributes = {field: {'value': value, 'evidence': [{'value': value, 'status': 'HYPOTHESIS'}]}
                          for field, value in [('brand', 'Raspberry Pi'), ('model', 'Raspberry Pi 5')]}
            cache = ResearchCache(Path(path) / 'leads.sqlite3')
            card = {'lot': 'LOT-955'}
            review = {'attributes': attributes}
            report = audit(card, review, {}, {}, cache, today=date(2026, 12, 5))
            self.assertEqual(report['manufacturer_reference']['status'], 'NEEDS_VERIFIED_BRAND_AND_MODEL')
            for row in attributes.values():
                row['evidence'][0]['status'] = 'PHOTO_OBSERVATION'
            report = audit(card, review, {}, {}, cache, today=date(2026, 12, 5))
            self.assertEqual(report['manufacturer_reference']['reference_id'], 'RP-PI5')
