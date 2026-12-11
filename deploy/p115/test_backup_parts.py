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
