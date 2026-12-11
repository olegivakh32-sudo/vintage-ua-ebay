"""Multipart backup integrity checks without a cloud account."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from hashlib import sha256

spec = importlib.util.spec_from_file_location('p116_backup', Path(__file__).with_name('backup.py'))
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


class BackupPartsTests(TestCase):
    def test_source_size_fits_four_40mb_objects(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory / 'source'
            with source.open('wb') as output:
                output.truncate(155_003_114)
            manifest = backup.split_archive(source, directory, '123', 40_000_000)
            self.assertEqual([p['bytes'] for p in manifest['parts']],
                             [40_000_000, 40_000_000, 40_000_000, 35_003_114])

    def test_missing_changed_reordered_and_existing_output(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source, result = directory / 'source', directory / 'result'
            source.write_bytes(b'P116 backup test payload')
            manifest = backup.split_archive(source, directory, '123', 5)

            def reader(row, out):
                data = (directory / row['name']).read_bytes()
                out.write(data)
                return sha256(data).hexdigest()

            backup.assemble_parts(manifest, result, reader)
            self.assertEqual(result.read_bytes(), source.read_bytes())
            with self.assertRaises(FileExistsError):
                backup.assemble_parts(manifest, result, reader)
            self.assertEqual(result.read_bytes(), source.read_bytes())
            result.unlink()
            with self.assertRaises(backup.BackupError):
                backup.assemble_parts(manifest | {'parts': manifest['parts'][::-1]}, result, reader)
            first = directory / manifest['parts'][0]['name']
            first.write_bytes(b'wrong')
            with self.assertRaises(backup.BackupError):
                backup.assemble_parts(manifest, result, reader)
            self.assertFalse(result.exists())
            first.unlink()
            with self.assertRaises(FileNotFoundError):
                backup.assemble_parts(manifest, result, reader)
            self.assertFalse(result.exists())

    def test_database_only_requires_unchanged_versioned_inventory(self):
        from contextlib import nullcontext
        from io import BytesIO
        from unittest.mock import Mock
        import json

        entries = {'example.part': {'size': 100, 'etag': 'version', 'updated_at': 'date'}}
        expected = backup.inventory_fingerprint(entries)
        self.assertIsNone(backup.inventory_fingerprint({'example.part': {'size': 100}}))
        data = json.dumps({'version': 1, 'run': '123', 'mode': 'full',
                           'source_inventory_sha256': expected}).encode()
        target = Mock(bucket='private')
        target.request.side_effect = lambda *_: nullcontext(BytesIO(data))
        digest = sha256(data).hexdigest()
        self.assertEqual(backup.checked_photo_base(target, '123', digest, expected)['sha256'], digest)
        with self.assertRaises(backup.BackupError):
            backup.checked_photo_base(target, '123', digest, '0' * 64)
        self.assertTrue(all(call.args[0] == 'GET' and call.args[1].endswith('.manifest.json')
                            for call in target.request.call_args_list))
