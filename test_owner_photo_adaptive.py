from base64 import b64encode
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from zipfile import ZipFile
from hashlib import sha256
import json

from PIL import Image

from owner_photo_adaptive import AdaptiveOwnerPhotoBudget, quote_plan
from owner_photo_trial import verified_inputs


class AdaptiveBudgetTests(unittest.TestCase):
    def test_lot004_full_plan_fits_without_reducing_detail(self):
        quote = quote_plan(14_001)
        self.assertEqual(quote['maximum_usd'], '0.929501')
        self.assertEqual(quote['photo_token_limit'], 14_500)
        self.assertTrue(quote['fits'])
        self.assertTrue(quote_plan(14_500)['fits'])
        self.assertFalse(quote_plan(14_501)['fits'])
        self.assertFalse(quote_plan(14_001, Decimal('0.9235'))['fits'])

    def budget(self, directory, count, reserve):
        return AdaptiveOwnerPhotoBudget(Path(directory) / 'evidence', 'revision',
                                        {'lot': 'LOT-004', 'archive_sha256': '0' * 64,
                                         'photo_sha256': ['0' * 64] * count}, reserve_paid=reserve)

    def test_24_frames_can_fit_with_full_frame_derivatives_and_one_reservation(self):
        raw = BytesIO()
        Image.new('RGB', (2300, 1200), 'navy').save(raw, format='PNG', compress_level=0)
        original = {'type': 'input_image', 'image_url': 'data:image/png;base64,' +
                    b64encode(raw.getvalue()).decode('ascii'), 'detail': 'high'}
        payload = {'input': [{'role': 'user', 'content': [original] * 24}]}
        with TemporaryDirectory() as directory:
            reserve = Mock()
            budget = self.budget(directory, 24, reserve)
            counter = Mock(return_value=14_000)
            fitted, counted = budget.fit_input('photos', payload, 16_000, counter)
            self.assertEqual(len(fitted['input'][0]['content']), 24)
            self.assertTrue(all(part['detail'] == 'high' for part in fitted['input'][0]['content']))
            self.assertTrue(payload['input'][0]['content'][0]['image_url'].startswith('data:image/png;'))
            self.assertEqual(budget.state['adaptive_plan']['mode'], 'RESIZED_FULL_FRAME')
            reserve.assert_not_called()
            budget.state['free_input_count'] = {'lot': 'LOT-004', 'step': 'photos', 'input_tokens': counted}
            self.assertIn('next', budget.progress())
            self.assertIn('next', budget.progress())
            reserve.assert_called_once_with()

    def test_over_budget_plan_never_reserves(self):
        with TemporaryDirectory() as directory:
            reserve = Mock()
            budget = self.budget(directory, 1, reserve)
            payload = {'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'frame'}]}]}
            budget.fit_input('photos', payload, 14_501, Mock())
            budget.state['free_input_count'] = {'lot': 'LOT-004', 'step': 'photos', 'input_tokens': 14_501}
            self.assertIn('stop', budget.progress())
            reserve.assert_not_called()

    def test_intake_accepts_one_and_twenty_four_originals(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'photos.zip'
            for count in (1, 24):
                names, originals = [], []
                with ZipFile(path, 'w') as archive:
                    for index in range(1, count + 1):
                        image = BytesIO()
                        Image.new('RGB', (8, 8), (index, 0, 0)).save(image, format='PNG')
                        raw = image.getvalue()
                        name = f'photos/{index:02d}.png'
                        names.append(name)
                        originals.append({'photo': index, 'sha256': sha256(raw).hexdigest()})
                        archive.writestr(name, raw)
                    archive.writestr('lot.json', json.dumps({'lot': 'LOT-004', 'photos': names, 'originals': originals}))
                seal, _ = verified_inputs(path)
                self.assertEqual(len(seal['photo_sha256']), count)
