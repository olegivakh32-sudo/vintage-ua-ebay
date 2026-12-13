from unittest import TestCase

from product_semantics import compare, score, same_sale_identity
from p11811_search import hypotheses


class ProductSemanticsTests(TestCase):
    """Independent examples outside the frozen benchmark lots."""

    def test_synonyms_and_translations(self):
        for left, right in [
            ('couch', 'диван'), ('settee', 'canapé'), ('sleeper sofa', 'диван-ліжко'),
            ('tournevis', 'Schraubendreher'), ('bouilloire', 'чайник для кип’ятіння'),
            ('encrier', 'Tintenfass'), ('vinyl turntable', 'програвач платівок'),
            ('Wanduhr', 'настінний годинник'),
        ]:
            with self.subTest(left=left, right=right):
                self.assertEqual(compare(left, right), 'EQUIVALENT')

    def test_nearby_categories_are_separate(self):
        cases = [
            ('sofa', 'sleeper sofa', 'BROADER_OR_NARROWER'),
            ('Phillips screwdriver', 'Pozidriv screwdriver', 'RELATED_CATEGORY'),
            ('kettle', 'teapot', 'DISTINCT'),
            ('record player', 'open-reel tape recorder', 'DISTINCT'),
            ('decorative object', 'inkwell', 'UNKNOWN'),
            ('sleeper sofa PX-100', 'sleeper sofa PX-101', 'MODEL_CONFLICT'),
        ]
        for left, right, expected in cases:
            with self.subTest(left=left, right=right):
                self.assertEqual(compare(left, right), expected)
                self.assertEqual(score(left, [right]), ('UNVERIFIED', None))

    def test_model_proof_for_market_synonyms(self):
        item = {'identity':'North sofa PX-100','type':'sofa','brand':'North','model':'PX-100'}
        comparable = {'identity':'North canapé PX100','type':'canapé','brand':'North',
                      'model':'PX100','variant_verified':True}
        self.assertTrue(same_sale_identity(item, comparable))
        self.assertFalse(same_sale_identity(item, comparable | {'model':'PX101'}))
        self.assertFalse(same_sale_identity(item, comparable | {'variant_verified':False}))
        self.assertFalse(same_sale_identity(item, comparable | {'type':'sofa bed'}))

    def test_search_localization_preserves_confirmed_model(self):
        fields = {'type':'couch','model':'PX-100'}
        proof = {field:{'status':'DIRECT_EVIDENCE'} for field in fields}
        rows = hypotheses('North couch', {}, fields, proof)
        self.assertIn({'kind':'semantic_alias','query':'диван PX-100'}, rows)

    def test_verified_analogue_excludes_conflicts_from_weight_and_dimensions(self):
        from p111_research import compare_verified_analogues

        subject = {'type':'sofa','brand':'North','model':'PX-100'}
        fixture = {
            'provenance':'INDEPENDENT_REVIEW','quantity':1,'variant_verified':True,
            'measurement_basis':'ITEM_ONLY','brand':'North','model':'PX100',
            'measurements':{'weight_kg':'20','width_cm':'180'},
        }
        rows = [
            fixture | {'type':'canapé','source_object_id':'a','url':'https://first.example/item'},
            fixture | {'type':'диван','source_object_id':'b','url':'https://second.example/item'},
            fixture | {'type':'sofa bed','model':'PX101','asset_sha256':'same-image','source_object_id':'c',
                       'measurements':{'weight_kg':'40','width_cm':'210'},'url':'https://third.example/item'},
        ]
        result = compare_verified_analogues(rows, subject, {'same-image'})
        self.assertEqual(result['rejected'], 1)
        self.assertEqual(result['measurements']['weight_kg']['low'], '20')
        self.assertEqual(result['measurements']['width_cm']['high'], '180')

    def test_seo_does_not_append_type_synonym(self):
        from listing_review import hold_seo_preview

        preview = hold_seo_preview({'type':'Sofa','fields':{
            'commercial_name':[{'value':'Couch','status':'CATALOGUE_REFERENCE'}],
        }})
        self.assertEqual(preview['title'], 'Couch')

    def test_descriptions_are_compositional_across_unregistered_types(self):
        comparisons = [
            ('Ornamental wall mirror', 'wall mirror'),
            ('Vintage fountain pen', 'fountain pen'),
            ('Decorative garden lantern', 'garden lantern'),
            ('декоративна настільна лампа', 'настільна лампа'),
            ('Dekorative Tischleuchte', 'Tischleuchte'),
            ('Vintage encrier', 'чорнильниця'),
        ]
        for extended, kind in comparisons:
            with self.subTest(extended=extended):
                self.assertEqual(compare(extended, kind), 'EQUIVALENT')

    def test_function_and_scope_are_not_descriptive_fillers(self):
        pairs = [('Wall mirror mount', 'wall mirror'), ('Wall mirror', 'hand mirror'),
                 ('Decorative teapot stand', 'teapot'), ('Handheld microphone case', 'microphone'),
                 ('Replica bronze medal', 'medal'), ('Toy electric drill', 'electric drill'),
                 ('Vintage floor lamp', 'table lamp'), ('Pair of decorative lanterns', 'lantern')]
        for extended, kind in pairs:
            with self.subTest(extended=extended):
                self.assertEqual(score(extended, [kind]), ('UNVERIFIED', None))

    def test_verified_brand_and_model_are_separate_from_type(self):
        from product_semantics import parse_name
        name = parse_name('North PX-150 ornamental desk lamp', brand='North', model='PX-150')
        self.assertEqual(name.base_type, 'desk lamp')
        self.assertEqual(name.descriptive_prefixes, ('ornamental',))
        self.assertEqual(name.brand, 'north')
        self.assertEqual(name.models, frozenset({'px150'}))
        self.assertEqual(compare('North PX-150 desk lamp', 'desk lamp',
                                 left_brand='North', left_model='PX-150'), 'EQUIVALENT')
        self.assertEqual(compare('desk lamp', 'desk lamp', left_model='PX-150', right_model='PX-151'),
                         'MODEL_CONFLICT')
        self.assertEqual(compare('desk lamp', 'desk lamp', left_brand='North', right_brand='South'),
                         'BRAND_CONFLICT')

    def test_known_subtype_survives_descriptive_prefix(self):
        from product_semantics import parse_name
        self.assertEqual(parse_name('Vintage canapé-lit').subtype_of, 'sofa')
        self.assertEqual(compare('Vintage canapé-lit', 'sofa'), 'BROADER_OR_NARROWER')
