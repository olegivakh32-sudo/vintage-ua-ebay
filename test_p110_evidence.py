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

    def test_high_confidence_short_model_suffixes_survive_ocr(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from PIL import Image
        from p110_photo_evidence import ocr_candidates

        # Tesseract TSV word rows retain single-character variant labels.
        rows = [
            f'5\t1\t1\t1\t1\t{i}\t0\t0\t10\t10\t{confidence}\t{word}'
            for i, (word, confidence) in enumerate([('Zero', 95), ('2', 97), ('W', 93), ('1', 84)], 1)
        ]
        with Image.new('RGB', (20, 20)) as image, patch(
            'p110_photo_evidence.subprocess.run', return_value=SimpleNamespace(stdout='\n'.join(rows).encode()),
        ):
            self.assertEqual(ocr_candidates(image, 'tesseract'), ['Zero', '2', 'W'])

    def test_worker_prioritizes_cover_for_ocr_but_preserves_frame_numbering(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from lotnexo_p105 import save_case
        from p110_photo_evidence import scan
        from test_p107_upload import P107UploadTests

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            photos = P107UploadTests.pictures(3)
            case_id = save_case(root, 'LOT-907', list(map(BytesIO, photos)), 3)
            with patch('p110_photo_evidence.ocr_runtime', return_value={'available': True, 'engine': 'system'}), \
                    patch('p110_photo_evidence.which', return_value='tesseract'), patch(
                'p110_photo_evidence.ocr_candidates', side_effect=[['cover'], ['front'], ['back']],
            ):
                result = scan(root / case_id / 'originals.zip', preferred_photo=3)
        self.assertEqual([row['photo'] for row in result['frames']], [1, 2, 3])
        self.assertEqual(result['frames'][2]['ocr_candidates'], ['cover'])
        self.assertEqual(result['ocr_attempts'], 3)

    def test_ocr_diagnostics_distinguish_failure_modes_without_stderr(self):
        from subprocess import CalledProcessError, TimeoutExpired
        from unittest.mock import patch

        from PIL import Image
        from p110_photo_evidence import ocr_candidates

        failures = [(TimeoutExpired('ocr', 2), 'OCR_TIMEOUT', None),
                    (CalledProcessError(30, 'ocr', stderr=b'private'), 'OCR_INPUT_DECODE_FAILED', 30),
                    (CalledProcessError(31, 'ocr'), 'OCR_MEMORY_ERROR', 31),
                    (CalledProcessError(-9, 'ocr'), 'OCR_SIGKILL_CAUSE_UNVERIFIED', -9),
                    (CalledProcessError(2, 'ocr'), 'OCR_PROCESS_EXIT', 2)]
        with Image.new('RGB', (20, 20)) as image:
            for error, reason, code in failures:
                with self.subTest(reason=reason), patch('p110_photo_evidence.subprocess.run', side_effect=error):
                    status = {}
                    self.assertIsNone(ocr_candidates(image, 'bundled', 2, diagnostic=status))
                    self.assertEqual((status['reason'], status['returncode']), (reason, code))
                    self.assertGreaterEqual(status['duration_ms'], 0)
                    self.assertNotIn('private', str(status))
