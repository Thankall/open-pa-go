"""Offline synthetic data only: python3 -I -B engine/tests/test_portable.py."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import portable
import vault


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        workspace = patch.object(vault, 'WORKSPACE', base / 'program')
        workspace.start()
        self.addCleanup(workspace.stop)
        vault.WORKSPACE.mkdir()
        settings = patch.dict(os.environ, HOME=str(base), XDG_CONFIG_HOME=str(base / 'config'))
        settings.start()
        self.addCleanup(settings.stop)
        self.root = base / '测试资料'
        self.snapshot = base / 'backup'
        self.new = base / '另一目录'
        self.sid = vault.initialize('local', self.root)
        (self.root / 'records.json').write_text('{"records":[]}', encoding='utf-8')
        (self.root / '资料' / '空文件夹').mkdir()
        (self.root / '资料' / 'a.bin').write_bytes(bytes(range(256)) * 800)

    def test_roundtrip_without_binding(self):
        vault.bind('local', self.root)
        saved = json.loads(json.dumps(portable.backup(self.root, self.snapshot)))
        self.assertEqual(saved['status'], 'backed_up')
        self.assertEqual(saved['files'], 7)
        (self.root / 'records.json').write_text('newer')
        restored = portable.restore(self.snapshot, self.new)
        self.assertEqual(restored['status'], 'restored')
        self.assertFalse(restored['binding_changed'])
        self.assertEqual(restored['bytes'], saved['bytes'])
        self.assertEqual(vault.locate()['root'], str(self.root))
        self.assertEqual(vault.validate(self.new), self.sid)
        self.assertTrue((self.new / '资料' / '空文件夹').is_dir())
        self.assertEqual((self.new / 'records.json').read_text(), '{"records":[]}')
        self.assertEqual((self.new / '资料' / 'a.bin').read_bytes(), bytes(range(256)) * 800)
        self.assertFalse((self.new / 'records.json').stat().st_mode & 0o177)

    def test_unsafe_destination(self):
        repo = self.root.parent / 'fake-repo'
        (repo / '.git').mkdir(parents=True)
        self.new.mkdir()
        for path in [self.new, self.root / 'inside', repo / 'out', vault.WORKSPACE / 'no-write',
                     Path('relative'), self.root / '..' / 'escape']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                portable.backup(self.root, path)
        self.assertFalse(list(self.new.iterdir()))
        portable.backup(self.root, self.snapshot)
        for path in [self.root, self.new, self.snapshot / 'inside', repo / 'out', self.root / 'child']:
            with self.assertRaises(ValueError):
                portable.restore(self.snapshot, path)
        self.assertEqual(vault.locate()['status'], 'unbound')

    def test_tampered_snapshot(self):
        portable.backup(self.root, self.snapshot)
        root = self.snapshot / 'data'
        file = root / 'records.json'
        original = file.read_bytes()
        file.write_bytes(b'{"records":{}}')
        with self.assertRaises(ValueError):
            portable.restore(self.snapshot, self.new)
        file.write_bytes(original)
        (root / 'extra').mkdir()
        with self.assertRaises(ValueError):
            portable.restore(self.snapshot, self.new)
        self.assertFalse(self.new.exists())

    def test_manifest_is_never_used_for_paths(self):
        portable.backup(self.root, self.snapshot)
        manifest = self.snapshot / 'manifest.json'
        data = json.loads(manifest.read_bytes())
        data['entries']['../escape'] = data['entries'].pop('records.json')
        manifest.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + '\n')
        with self.assertRaises(ValueError):
            portable.restore(self.snapshot, self.new)
        self.assertFalse((self.root.parent / 'escape').exists())
        self.assertFalse(self.new.exists())

    def test_reject_links(self):
        portable.backup(self.root, self.snapshot)
        linked = self.root / '资料' / 'link'
        linked.symlink_to(self.snapshot)
        with self.assertRaises(ValueError):
            portable.backup(self.root, self.new)
        (self.root.parent / 'link').hardlink_to(self.snapshot / 'manifest.json')
        with self.assertRaises(ValueError):
            portable.restore(self.snapshot, self.new)
        self.assertFalse(self.new.exists())

    def test_manifest_symlink(self):
        portable.backup(self.root, self.snapshot)
        alias = self.root.parent / 'altered'
        alias.mkdir()
        shutil.copytree(self.snapshot / 'data', alias / 'data')
        (alias / 'manifest.json').symlink_to(self.snapshot / 'manifest.json')
        with self.assertRaises(ValueError):
            portable.restore(alias, self.new)

    def test_reject_sensitive_or_active_content(self):
        for name in ('.env','id_rsa','settings.pem','credentials.json','hook.py','AGENTS.md',
                     'SKILL.md','C:device','..\\outside','temp.tmp'):
            with self.subTest(name=name):
                path = self.root / name
                path.touch()
                with self.assertRaises(ValueError):
                    portable.backup(self.root, self.snapshot)
                path.unlink()
        (self.root / 'note.md').write_bytes(b'-' * (128 * 1024 - 6) + b' api_key=example-only')
        with self.assertRaises(ValueError):
            portable.backup(self.root, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_interrupted_copy_rolls_back_new_directory(self):
        with patch.object(portable.shutil, 'copyfileobj', side_effect=OSError('fixture')):
            with self.assertRaises(OSError):
                portable.backup(self.root, self.snapshot)
        self.assertFalse(self.snapshot.exists())
        self.assertEqual(vault.validate(self.root), self.sid)

    def test_detect_changes_during_copy(self):
        copy = shutil.copyfileobj

        def mutate(src, dst):
            copy(src, dst)
            (self.root / 'records.json').write_text('{"updated":true}')

        with patch.object(portable.shutil, 'copyfileobj', side_effect=mutate):
            with self.assertRaises(ValueError):
                portable.backup(self.root, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_does_not_copy_git_metadata(self):
        repo = self.root.parent / 'synthetic-git'
        (repo / '.git').mkdir(parents=True)
        data = repo / 'pa-data'
        shutil.copytree(self.root, data)
        portable.backup(data, self.snapshot)
        self.assertFalse((self.snapshot / 'data' / '.git').exists())
        self.assertEqual(portable.restore(self.snapshot, self.new)['space_id'], self.sid)


if __name__ == '__main__':
    unittest.main(verbosity=2)
