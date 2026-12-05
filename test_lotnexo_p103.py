from unittest import TestCase

from official_product_sources import manufacturer_reference


class ManufacturerReferenceTests(TestCase):
    def test_exact_verified_identity_produces_scoped_reference(self):
        result = manufacturer_reference(' Raspberry Pi ', 'raspberry pi 5')
        self.assertEqual(result['status'], 'DOCUMENTED_MODEL_REFERENCE')
        self.assertEqual(result['reference_id'], 'RP-PI5')
        self.assertIn('Do not infer RAM', result['scope_limit'])
        self.assertNotIn('specimen', result)

    def test_family_only_and_wrong_brand_do_not_inherit_catalogue(self):
        self.assertEqual(manufacturer_reference('Raspberry Pi', '')['status'], 'NEEDS_VERIFIED_BRAND_AND_MODEL')
        self.assertEqual(manufacturer_reference('Raspberry Pi', 'Raspberry Pi')['status'], 'REVIEW')
        self.assertEqual(manufacturer_reference('Other', 'Raspberry Pi 5')['status'], 'REVIEW')
