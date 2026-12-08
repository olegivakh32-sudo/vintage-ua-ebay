from unittest import TestCase

from commercial_evidence import photo_search_leads
from p108_assessment import field_assessment, visible_defects


class P110EvidenceTests(TestCase):
    def test_distinct_defects_coexist_and_keep_photo_references(self):
        rows = [{'value': 'Worn edges', 'status': 'PHOTO_OBSERVATION', 'photos': [3]},
                {'value': 'Stains', 'status': 'PHOTO_OBSERVATION', 'photos': [4, 9]},
                {'value': 'Tear', 'status': 'PHOTO_OBSERVATION', 'photos': [7]},
                {'value': 'Tear', 'status': 'CONTESTED', 'photos': [8]}]
        evidence = {'defect': rows}
        values = {'defect': visible_defects(evidence)}
        self.assertEqual(values['defect'], ['Worn edges', 'Stains'])
        self.assertEqual(field_assessment(values, evidence)['defect']['photos'], [3, 4, 9])

    def test_numbered_frames_are_discovery_only(self):
        evidence = {'feature': [{'value': 'Red background', 'status': 'PHOTO_OBSERVATION', 'photos': [2]},
                                {'value': 'Numbered faces: 03, 17, 36 and 47', 'status': 'PHOTO_OBSERVATION',
                                 'photos': [2]},
                                {'value': 'Card numbers: 10, 11', 'status': 'HYPOTHESIS', 'photos': [2]}]}
        lead, = photo_search_leads(evidence)
        self.assertEqual(lead['frame_numbers'], ['03', '17', '36', '47'])
        self.assertEqual(lead['status'], 'DISCOVERY_ONLY')
        self.assertIn('LH_Sold=1', lead['url'])
