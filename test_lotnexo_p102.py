from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from commercial_evidence import ResearchCache, audit
from lotnexo_catalogue_recovery import discover, recover
from lotnexo_p101 import metrics
from museum_photo_evidence import museum_claims


class RecoveryTests(TestCase):
    def test_candidate_must_match_exact_photo_on_independent_fixture(self):
        result = {'accession_number': '1998.108', 'title': 'Glass Measuring Cup', 'type': 'Glass'}
        url = 'https://www.clevelandart.org/art/1998.108'
        read = Mock(return_value=b'{"data":[{"accession_number":"1998.108"},{"accession_number":"../invalid"}]}')
        self.assertEqual(discover('measuring cup', read=read), [url])
        def reconcile(proposal, urls, digests):
            return museum_claims(proposal, urls, digests, load=lambda key: (result, {'exact-photo'}))
        self.assertEqual(recover('measuring cup', {1: 'different-photo'},
                                 search=lambda _: [url], reconcile=reconcile)['status'], 'REVIEW')
        checked = recover('measuring cup', {1: 'exact-photo'}, search=lambda _: [url], reconcile=reconcile)
        self.assertEqual(checked['status'], 'EXACT_PHOTO_MATCH')
        self.assertEqual(checked['claims'][0]['references'][0]['url'], url)

    def test_archived_leads_do_not_suppress_fresh_source_search(self):
        with TemporaryDirectory() as temporary:
            cache = ResearchCache(Path(temporary) / 'leads.db')
            card = {'lot': 'LOT-089', 'market': 'WEB_TOOL_SOURCES_JSON {"urls":["https://example.org/archive"]}'}
            review = {'recognition': {'type': 'bench vise'}}
            with patch('commercial_evidence.archive_search', return_value={'status': 'DISCOVERY_ONLY',
                       'urls': ['https://archive.org/details/tool-manual']}) as search:
                args = card, review, {}, {}, cache
                audit(*args, today=date(2026, 12, 5))
                report = audit(*args, today=date(2026, 12, 5), online=True)
                later = audit(*args, today=date(2026, 12, 5), online=True)
            search.assert_called_once()
            self.assertEqual(report['archive_search']['status'], 'DISCOVERY_ONLY')
            self.assertEqual(later['archive_search']['status'], 'CACHE_HIT')

    def test_unknown_answer_counts_are_reconciled(self):
        rows = [{'identity': {'after': value}} for value in ('CONFIRMED', 'UNCONFIRMED', 'MISSING')]
        self.assertEqual(metrics(rows, 'after'), {'confirmed': 1, 'answers': 2, 'reference_fields': 3,
                         'unconfirmed_answers': 1, 'missing_answers': 1,
                         'conservative_accuracy_percent': 50, 'confirmed_coverage_percent': 33.33})
