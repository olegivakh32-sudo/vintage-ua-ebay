from unittest import TestCase

from p113_card import estimate_commercial, photo_inventory, structure


class CommercialCardTests(TestCase):
    def test_old_card_can_display_fallback_without_claiming_product_weight(self):
        card = {'fields': {'weight_kg': 0.0015}}
        estimate_commercial(card)
        self.assertEqual(card['fields']['weight_kg'], 0.0015)
        self.assertEqual(card['commercial']['shipping']['packed_weight_kg'], 0.5)
        self.assertNotIn('profit', card['commercial'])

    def test_carrier_restriction_survives_manual_parcel_measurements(self):
        card = {'commercial': {'shipping': {'status': 'REVIEW', 'trigger': 'battery'}},
                'owner_inputs': {'weight_kg': '0.5', 'length_cm': '10'}}
        estimate_commercial(card)
        self.assertEqual(card['commercial']['shipping']['trigger'], 'battery')

    def test_visual_variant_promotes_only_numbering_and_keeps_dimensions_estimated(self):
        card = {'seo': {'description': 'Four numbered illustrations (03, 17, 36 and 47) featuring Teenage Mutant Ninja Turtles on a red brick-pattern background.'},
                'research': {'p112_visual_comparison': {'status': 'MATCHED_FRONT_PRINT_VARIANT',
                             'matched_numbers': ['03', '17', '47'], 'unmatched_numbers': ['36'],
                             'dimensions': {'status': 'PHOTO_ESTIMATE', 'length_cm': 6, 'width_cm': 3, 'photos': [20, 21]}}}}
        structure(card)
        self.assertEqual(card['fields']['item_count'], 4)
        self.assertNotIn('length_cm', card['fields'])
        self.assertEqual(card['estimates']['length_cm']['status'], 'PHOTO_ESTIMATE')
        self.assertEqual(card['seo']['title'], 'Teenage Mutant Ninja Turtles 4 Cards 03 17 36 47')

    def test_inventory_from_different_categories_uses_photo_mapping(self):
        scope = {'scope': 'MULTIPLE_PHYSICAL_ITEMS', 'physical_item_count': 2,
                 'components': [{'label': 'Camera', 'role': 'PRODUCT', 'quantity': 1, 'photos': [1]},
                                {'label': 'Spare lens', 'role': 'PRODUCT', 'quantity': 1, 'photos': [2]}]}
        inventory = photo_inventory(scope, 2, {1: 4, 2: 7})
        self.assertEqual([row['photos'] for row in inventory], [[4], [7]])
        self.assertEqual(photo_inventory(scope, 2, {1: 4}), [])
