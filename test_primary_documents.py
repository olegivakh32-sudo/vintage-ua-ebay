from hashlib import sha256
import unittest

from listing_review import export_review, hold_seo_preview
from primary_documents import primary_document_claims
from product_evidence import build_product_evidence


class PrimaryDocumentTests(unittest.TestCase):
    def test_exact_primary_document_keeps_configuration_and_physical_values_separate(self):
        url = 'https://maker.example/air-handbook.pdf'
        text = ('Northstar Air Q-400\nManufacturer: Northstar\nModel: Q-400\nMaterial: Steel\n'
                'Country of manufacture: Japan\nPeriod: 2018\nIntended use: Workshop ventilation\n'
                'Dimensions (W x H x D) 180 x 70 x 32 mm\nWeight\nQ-300:\n200 g\nQ-400:\n230 g without bracket')
        record = {'url': url, 'authority': 'Northstar', 'models': ['Q-300', 'Q-400'],
                  'text': text, 'text_sha256': sha256(text.encode()).hexdigest()}
        anchor = {'brand': 'Northstar', 'model': 'Q-400', 'photos': [1]}
        claims = primary_document_claims([record], {url}, anchor, 'Northstar Air Q-400')
        values = {row['field']: row['value'] for row in claims}
        self.assertEqual(values, {'brand': 'Northstar', 'model': 'Q-400', 'material': 'Steel',
                                 'country': 'Japan', 'period': '2018', 'purpose': 'Workshop ventilation',
                                 'commercial_name': 'Northstar Air', 'width_cm': 18.0,
                                 'height_cm': 7.0, 'length_cm': 3.2, 'weight_kg': .23})
        observations = [{'field': field, 'value': value, 'photos': [1], 'confidence': 99, 'basis': 'Product label'}
                        for field, value in {'type': 'Extractor Fan', 'brand': 'Northstar', 'model': 'Q-400'}.items()]
        evidence = build_product_evidence(observations, claims, {}, {'weight_kg': .31, 'weight_source': 'SELLER_VERIFIED'}, 1)
        review = export_review(evidence)
        weight = review['measurements']['weight_kg']
        self.assertEqual(weight['actual'], .31)
        self.assertEqual(weight['reference'][0]['value'], .23)
        self.assertIn('without bracket', weight['reference'][0]['references'][0]['excerpt'])
        self.assertIsNone(review['measurements']['width_cm']['actual'])
        draft = hold_seo_preview(review)
        self.assertEqual(draft['title'], 'Northstar Air Q-400 Extractor Fan Steel')
        self.assertEqual(draft['item_specifics']['Item Weight'], '0.31 kg')
        self.assertNotIn('Item Width', draft['item_specifics'])
        for candidate, urls, known in ((record, set(), anchor), (record, {url}, anchor | {'model': 'Q-4'}),
                                        (record | {'text': text + '\nWeight: 8 kg'}, {url}, anchor)):
            self.assertEqual(primary_document_claims([candidate], urls, known), [])

    def test_analogs_and_long_names_do_not_replace_item_facts(self):
        def row(value, status, **extra):
            return {'value': value, 'status': status, 'photos': [1], **extra}

        review = export_review({
            'type': [row('Very long ' * 10 + 'name', 'SELLER_VERIFIED')],
            'commercial_name': [row('Unsupported name', 'HYPOTHESIS')],
            'weight_kg': [row(.8, 'SHIPPING_ESTIMATE', basis='REFERENCE_ANALOG_ESTIMATE'),
                          row(.9, 'HYPOTHESIS')],
        })
        mass = review['measurements']['weight_kg']
        self.assertIsNone(mass['actual'])
        self.assertEqual([value['value'] for value in mass['analogs']], [.8])
        self.assertEqual([value['value'] for value in mass['uncertain']], [.9])
        title = hold_seo_preview(review)['title']
        self.assertLessEqual(len(title), 80)
        self.assertNotIn('Unsupported', title)
