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

    def test_delta_selects_only_new_changed_or_unversioned_objects(self):
        stable = {'size': 20, 'etag': 'v1', 'updated_at': 'before'}
        old = {'untouched': stable, 'changed': stable, 'removed': stable, 'unknown': {'size': 1}}
        new = {'untouched': stable, 'changed': stable | {'etag': 'v2'},
               'added': stable, 'unknown': {'size': 1}}
        self.assertEqual(set(backup.changed_objects(new, old)), {'changed', 'added', 'unknown'})

    def test_local_delta_overlay_reuses_parent_and_omits_deleted_object(self):
        import json
        from unittest.mock import patch

        previous, changed, removed = ('a' * 32 + '-' + suffix for suffix in ('draft.json', 'final.json', '00-0.part'))
        old = {'size': 1, 'etag': 'old', 'updated_at': 'date'}
        newer = old | {'etag': 'new'}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            base, delta = root / 'base', root / 'delta'
            indexes = root / 'indexes'
            indexes.mkdir()
            for folder, names in ((base, {previous: b'x', changed: b'x', removed: b'y'}), (delta, {changed: b'z'})):
                (folder / 'objects').mkdir(parents=True)
                manifest = {}
                for name, contents in names.items():
                    (folder / 'objects' / name).write_bytes(contents)
                    manifest[name] = {'sha256': sha256(contents).hexdigest()}
                (folder / 'storage.json').write_text(json.dumps(manifest))
            base_index = {'run': '1', 'mode': 'full', 'source_versions': {name: old for name in (previous, changed, removed)}}
            raw = json.dumps(base_index).encode()
            base_path = indexes / 'p116-1.manifest.json'
            base_path.write_bytes(raw)
            link = {'manifest': base_path.name, 'sha256': sha256(raw).hexdigest()}
            (delta / 'photo-base.json').write_text(json.dumps(link))
            versions = {previous: old, changed: newer}
            index = {'run': '2', 'mode': 'incremental', 'base': link, 'source_versions': versions,
                     'source_inventory_sha256': backup.inventory_fingerprint(versions)}
            with patch.object(backup, 'assemble_local'), patch.object(backup, 'unpack_ciphertext', return_value=base):
                result = backup.restore_chain(index, delta, root, b'fixture', indexes)
            self.assertEqual({name: path.read_bytes() for name, path in result.items()}, {previous: b'x', changed: b'z'})
