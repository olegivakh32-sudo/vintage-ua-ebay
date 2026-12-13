from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from PIL import Image, ImageDraw

from lotnexo_p105 import load, save_case
from p115_hybrid import prepare_hold, rebuild_counted
from p1188_photo_quality import VisionQualityReview, choose, verify_encoded


def image(size, alternate=False):
    with Image.new('RGB', size, 'white') as frame, BytesIO() as raw:
        draw = ImageDraw.Draw(frame)
        w, h = size
        for x in range(1, 8, 2):
            if alternate:
                draw.rectangle((w//8, x*h//10, (x+1)*w//10, (x+1)*h//10), fill='black')
            else:
                draw.rectangle((x*w//10, h//8, (x+1)*w//10, 7*h//8), fill='black')
        frame.save(raw, 'JPEG', quality=94)
        return raw.getvalue()


class PhotoGateTests(TestCase):
    def test_rejects_thumbnail_and_single_view_before_payload_preparation(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            case = root / save_case(root, 'LOT-801', [BytesIO(image((240, 61)))], 1)
            archive = case / 'originals.zip'
            before = archive.read_bytes()
            data = load(case / 'case.json')
            with self.assertRaises(VisionQualityReview) as error:
                prepare_hold(case, {'hold_archive_sha256': data['archive_sha256'], 'worker': [1], 'roles': {}}, root)
            self.assertEqual(error.exception.report['frames'][0]['issue'], 'LOW_RESOLUTION')
            self.assertFalse((root / 'optimized').exists())
            self.assertEqual(archive.read_bytes(), before)

    def test_source_fallback_beyond_old_worker_cap_and_rebuild_exact_request(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            photos = [BytesIO(image((650, 580))), BytesIO(image((670, 600), alternate=True))]
            case = root / save_case(root, 'LOT-802', photos, 1)
            data = load(case / 'case.json')
            result = prepare_hold(case, {'hold_archive_sha256': data['archive_sha256'], 'worker': [1], 'roles': {}},
                                  root, role_overrides={'1': 'product', '2': 'product'})
            self.assertEqual(result.receipt['source_indices'], [1, 2])
            replay = root / 'replay'
            replay.mkdir()
            self.assertEqual(rebuild_counted(case, result.receipt, replay).payload, result.payload)

    def test_technical_photo_requires_resolution_and_does_not_count_as_product_view(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            photos = [BytesIO(image((640, 580))), BytesIO(image((640, 550), alternate=True))]
            case = root / save_case(root, 'LOT-803', photos, 1)
            from owner_photo_trial import verified_inputs

            archive = case / 'originals.zip'
            seal, _ = verified_inputs(archive)
            with self.assertRaises(VisionQualityReview) as error:
                choose(archive, seal, {2: 'ruler'}, [1, 2])
            self.assertEqual(error.exception.report['distinct_product_views'], 1)
            with self.assertRaises(VisionQualityReview):
                verify_encoded((500, 500), image((600, 600)), 'markings', {})
