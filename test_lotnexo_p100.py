from unittest import TestCase

from listing_review import export_review


class ExactCatalogueFallbackTests(TestCase):
    def review(self, title='Measuring Cup', **overrides):
        name = {'value': title, 'status': 'CATALOGUE_REFERENCE', 'catalogue_photo_match': True,
                'photos': [1], 'references': [{'kind': 'MUSEUM', 'url': 'https://example.org/collection/1'}]}
        return export_review({'type': [{'value': 'Vessel', 'status': 'PHOTO_OBSERVATION', 'photos': [1]}],
                              'commercial_name': [name | overrides]})

    def test_exact_matched_catalogue_preserves_specific_type_and_provenance(self):
        result = self.review()
        self.assertEqual(result['type'], 'Measuring Cup')
        self.assertEqual(result['attributes']['type']['evidence'][0]['photos'], [1])

    def test_unsupported_titles_and_conflicts_preserve_visual_type(self):
        for title, overrides in (('Portrait of a Measuring Cup', {}), ('Measuring Cup', {'photos': [2]}),
                                 ('Measuring Cup', {'catalogue_photo_match': False}),
                                 ('Measuring Cup', {'contradictions': ['different object']})):
            with self.subTest(title=title, overrides=overrides):
                self.assertEqual(self.review(title, **overrides)['type'], 'Vessel')
