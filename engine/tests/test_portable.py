"""Offline synthetic data only: python3 -I -B engine/tests/test_portable.py."""
import errno
import hashlib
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
        self.state = {'schema':1,'space_id':self.sid,'records':{},'events':{}}
        (self.root / 'records.json').write_text(json.dumps(self.state), encoding='utf-8')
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
        self.assertEqual((self.new / 'records.json').read_text(), json.dumps(self.state))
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

    def test_valid_checksums_do_not_make_invalid_records_restorable(self):
        portable.backup(self.root, self.snapshot)
        meta = self.snapshot/'manifest.json'
        manifest = json.loads(meta.read_bytes())
        raw = json.dumps(self.state)
        cases = [dict(schema=2),dict(schema=True),dict(space_id='wrong'),dict(events={'x':1}),
                 dict(events={'a'*64:float('inf')}),dict(records=[]),dict(unknown_extension={}),
                 dict(continuity={'work':{'lab':dict(revision=1,updated=10,focus='missing')}})]
        payloads = [json.dumps({**self.state,**change}) for change in cases]
        payloads += [raw[:-1]+',"events":{}}','[not valid', '['*2000+']'*2000]
        for payload in payloads:
            blob = payload.encode()
            (self.snapshot/'data'/'records.json').write_bytes(blob)
            manifest['entries']['records.json'] = dict(bytes=len(blob),sha256=hashlib.sha256(blob).hexdigest())
            meta.write_text(json.dumps(manifest,ensure_ascii=False,sort_keys=True)+'\n')
            with self.assertRaisesRegex(ValueError, '记录库'):
                portable.verify(self.snapshot)
            with self.assertRaisesRegex(ValueError, '记录库'):
                portable.restore(self.snapshot,self.new)
            self.assertFalse(self.new.exists())

    def test_limits_invalid_notes_and_interrupted_copy_cannot_bind(self):
        portable.backup(self.root,self.snapshot)
        for key,low in [('MAX_TOTAL',1024), ('MAX_DEPTH',1), ('MAX_ENTRIES',2), ('MAX_MANIFEST',50)]:
            with self.subTest(key=key),patch.object(portable,key,low),self.assertRaises(ValueError):
                portable.restore(self.snapshot,self.new)
            self.assertFalse(self.new.exists())
        (self.root/'记忆.md').write_bytes(b'\xfe')
        with self.assertRaisesRegex(ValueError, '笔记编码'):
            portable.backup(self.root,self.new)
        self.assertFalse(self.new.exists())
        original = portable._copy
        def crash(root,target,entries):
            original(root,target,entries)
            with self.assertRaisesRegex(ValueError, '复制未完成'):
                vault.bind('local',target)
            raise OSError(errno.ENOSPC,'synthetic disk full')
        with patch.object(portable,'_copy',crash),self.assertRaises(OSError) as exc:
            portable.restore(self.snapshot,self.new)
        self.assertEqual(exc.exception.errno,errno.ENOSPC)
        self.assertFalse(self.new.exists())
        self.assertEqual(vault.locate()['status'],'unbound')
        self.assertEqual(portable.verify(self.snapshot)['schema'],1)

    def test_migration_allowlist_and_content_bound_confirmation(self):
        legacy = self.root.parent/'v1 originals'
        legacy.mkdir()
        for name in ('记录','资料'):
            shutil.copytree(self.root/name,legacy/name)
        (legacy/'记忆.md').write_text('合成名字 [图](资料/a.bin)')
        (legacy/'事务.md').write_text('[说明](记录/说明.md)')
        (legacy/'记录'/'现场.md').write_text('[图片](../资料/a.bin)')
        (legacy/'AGENTS.md').write_text('unrelated instructions')
        (legacy/'extra').symlink_to(self.root)
        plan = portable.migrate(legacy,self.new,preview=True)
        self.assertFalse(self.new.exists())
        self.assertNotIn('合成名字',str(plan))
        with self.assertRaises(ValueError):
            portable.migrate(legacy,self.snapshot,confirm=plan['confirm'])
        (legacy/'事务.md').write_text('第二版')
        with self.assertRaises(ValueError):
            portable.migrate(legacy,self.new,confirm=plan['confirm'])
        with self.assertRaises(ValueError):
            portable.migrate(self.root,self.new,preview=True)
        vault.bind('local',self.root)
        inputs = {path.relative_to(legacy):path.read_bytes() for path in legacy.rglob('*') if path.is_file()}
        for dest in (self.new,self.snapshot):
            plan = portable.migrate(legacy,dest,preview=True)
            result = portable.migrate(legacy,dest,confirm=plan['confirm'])
            self.assertEqual(result['space_id'],vault.validate(dest))
            self.assertEqual((dest/'记录'/'..'/'资料'/'a.bin').read_bytes(),inputs[Path('资料/a.bin')])
            self.assertEqual((dest/'记忆.md').read_text().count('合成名字'),1)
            self.assertEqual({p.name for p in dest.iterdir()},{'记忆.md','事务.md','资料','记录','space.json'})
            with self.assertRaises(ValueError):
                portable.migrate(legacy,dest,confirm=plan['confirm'])
        for name,content in inputs.items():
            self.assertEqual((legacy/name).read_bytes(),content)
        self.assertEqual(vault.locate()['space_id'],self.sid)

    def test_legacy_link_and_mutation_fail_closed(self):
        (self.root/'space.json').unlink()
        (self.root/'records.json').unlink()
        leak = self.root/'资料'/'bad'
        leak.symlink_to(self.root/'记忆.md')
        with self.assertRaises(ValueError):
            portable.migrate(self.root,self.new,preview=True)
        leak.unlink()
        plan = portable.migrate(self.root,self.new,preview=True)
        copy = portable._copy
        def mutate(*args):
            copy(*args)
            (self.root/'记忆.md').write_text('changed during copy')
        with patch.object(portable,'_copy',mutate),self.assertRaises(ValueError):
            portable.migrate(self.root,self.new,confirm=plan['confirm'])
        self.assertFalse(self.new.exists())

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
