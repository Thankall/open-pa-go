"""Offline private-vault pull tests. Git runs against local disposable repositories."""
import json
from pathlib import Path
import sys
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_setup
import private_github as gh


class PullTests(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated HOME + gh HTTP stub and local-only Git transport.
        fixture = test_setup.SetupTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.git = fixture.git
        self.path = fixture.target
        self.remote = fixture.remote
        self.repo = fixture.repo
        self.sid = fixture.create()['space_id']
        self.initial = gh.push(gh.plan_sync())['commit']
        self.other = fixture.home / 'second device'
        self.git('clone', self.remote, self.other)
        self.git('-C', self.other, 'config', 'user.name', 'Fixture')
        self.git('-C', self.other, 'config', 'user.email', 'fixture@example.invalid')
        self.root = self.other / 'pa-data'
        self.local = self.path / 'pa-data'

    def publish(self):
        self.git('-C', self.other, 'add', '-A')
        self.git('-C', self.other, 'commit', '--allow-empty', '-m', 'second device')
        self.git('-C', self.other, 'push', 'origin', 'main')
        return self.git('-C', self.remote, 'rev-parse', 'HEAD')

    def assert_unchanged(self):
        self.assertEqual(self.git('-C', self.path, 'rev-parse', 'HEAD'), self.initial)
        self.assertEqual(self.git('-C', self.path, 'rev-parse', 'origin/main'), self.initial)

    def test_up_to_date(self):
        plan = gh.plan_pull()
        self.assertEqual(plan['action'], 'pull')
        self.assertEqual(plan['status'], 'up_to_date')
        self.assertEqual(gh.pull(plan)['status'], 'up_to_date')
        self.assert_unchanged()

    def test_preview_then_exact_fast_forward(self):
        (self.root / '记忆.md').write_text('test revision')
        (self.root / '资料' / 'with space.bin').write_bytes(bytes(range(256)))
        (self.root / '资料' / '说明.md').unlink()
        target = self.publish()
        plan = json.loads(json.dumps(gh.plan_pull()))
        self.assertEqual(plan['status'], 'preview')
        self.assertEqual(plan['head'], self.initial)
        self.assertEqual(plan['target'], target)
        self.assertEqual(plan['space_id'], self.sid)
        self.assertCountEqual(plan['changes'], [['M', 'pa-data/记忆.md'], ['A', 'pa-data/资料/with space.bin'],
                                                ['D', 'pa-data/资料/说明.md']])
        self.assert_unchanged()
        self.assertFalse((self.local / '资料' / 'with space.bin').exists())
        self.assertTrue((self.local / '资料' / '说明.md').exists())
        self.assertEqual(self.git('-C', self.path, 'status', '--porcelain'), '')
        self.assertEqual(gh.pull(plan), {'status': 'pulled', 'repo': 'sample/notes', 'files': 3, 'commit': target})
        self.assertEqual((self.local / '资料' / 'with space.bin').read_bytes(), bytes(range(256)))
        self.assertEqual((self.local / '记忆.md').read_text(), 'test revision')
        self.assertFalse((self.local / '资料' / '说明.md').exists())
        self.assertEqual(self.git('-C', self.path, 'rev-parse', 'origin/main'), target)
        self.assertEqual(self.git('-C', self.remote, 'rev-parse', 'HEAD'), target)
        self.assertEqual(gh.plan_pull()['status'], 'up_to_date')
        self.assertFalse(gh.plan_sync()['changes'])

    def test_local_changes_after_preview(self):
        (self.root / '记忆.md').write_text('remote')
        self.publish()
        plan = gh.plan_pull()
        (self.local / '记忆.md').write_text('my unsaved notes')
        with self.assertRaises(ValueError):
            gh.pull(plan)
        self.git('-C', self.path, 'add', 'pa-data')
        with self.assertRaises(ValueError):
            gh.pull(plan)
        self.assertEqual((self.local / '记忆.md').read_text(), 'my unsaved notes')
        self.assertEqual(self.git('-C', self.path, 'show', ':pa-data/记忆.md'), 'my unsaved notes')
        self.assert_unchanged()

    def test_untracked_and_ignored_files(self):
        (self.root / 'collision').write_text('incoming')
        self.publish()
        plan = gh.plan_pull()
        (self.local / 'collision').write_text('local only')
        with self.assertRaises(ValueError):
            gh.pull(plan)
        (self.path / '.git' / 'info' / 'exclude').write_text('/pa-data/collision\n')
        with self.assertRaises(ValueError):
            gh.pull(plan)
        self.assertEqual((self.local / 'collision').read_text(), 'local only')
        self.assert_unchanged()

    def test_hidden_local_changes(self):
        self.git('-C', self.path, 'update-index', '--assume-unchanged', 'pa-data/记忆.md')
        (self.local / '记忆.md').write_text('not in git status')
        with self.assertRaises(ValueError):
            gh.plan_pull()
        self.assert_unchanged()

    def test_divergent_local_commit(self):
        (self.root / '记忆.md').write_text('remote')
        self.publish()
        self.git('-C', self.path, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                 'commit', '--allow-empty', '-m', 'local only')
        local = self.git('-C', self.path, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, '快进'):
            gh.plan_pull()
        self.assertEqual(local, self.git('-C', self.path, 'rev-parse', 'HEAD'))

    def test_stale_preview_or_visibility_change(self):
        (self.root / '记忆.md').write_text('remote one')
        self.publish()
        plan = gh.plan_pull()
        for key, changed in [('visibility', 'public'), ('id', 8), ('default_branch', 'other')]:
            original = self.repo[key]
            self.repo[key] = changed
            with self.assertRaises(ValueError):
                gh.pull(plan)
            self.repo[key] = original
        with self.assertRaises(ValueError):
            gh.pull({**plan, 'changes': []})
        (self.root / '记忆.md').write_text('remote two')
        self.publish()
        with self.assertRaises(ValueError):
            gh.pull(plan)
        self.assert_unchanged()

    def test_outside_change_even_when_reverted(self):
        (self.other / 'README.md').write_text('outside')
        self.publish()
        with self.assertRaises(ValueError):
            gh.plan_pull()
        (self.other / 'README.md').unlink()
        (self.root / '记忆.md').write_text('safe net change')
        self.publish()
        with self.assertRaises(ValueError):
            gh.plan_pull()
        self.assert_unchanged()

    def test_foreign_space_id(self):
        (self.root / 'space.json').write_text(json.dumps({'schema': 1, 'space_id': str(uuid.uuid4())}))
        self.publish()
        with self.assertRaisesRegex(ValueError, '标识'):
            gh.plan_pull()
        self.assert_unchanged()

    def test_missing_required_directory(self):
        (self.root / '资料' / '说明.md').unlink()
        self.publish()
        with self.assertRaisesRegex(ValueError, '目录'):
            gh.plan_pull()
        self.assert_unchanged()

    def test_symlink(self):
        (self.root / 'pointer').symlink_to('../../elsewhere')
        self.publish()
        with self.assertRaisesRegex(ValueError, '符号链接'):
            gh.plan_pull()
        self.assertFalse((self.local / 'pointer').is_symlink())
        self.assert_unchanged()

    def test_executable(self):
        (self.root / 'executable').write_text('fixture')
        (self.root / 'executable').chmod(0o755)
        self.publish()
        with self.assertRaisesRegex(ValueError, '可执行'):
            gh.plan_pull()
        self.assert_unchanged()

    def test_workspace_instructions(self):
        (self.root / '记录' / 'AGENTS.local.md').write_text('fixture')
        self.publish()
        with self.assertRaisesRegex(ValueError, '指令'):
            gh.plan_pull()
        self.assert_unchanged()

    def test_credential_and_hidden_names(self):
        for filename in ('pa-data/.env', 'pa-data/a/.hidden/notes', 'pa-data/private.key',
                         'pa-data/credentials.json', 'pa-data/name.db', 'pa-data/id_ed25519',
                         'pa-data/claude.md', 'pa-data/GEMINI.MD', 'pa-data/../outside'):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                gh._check_filename(filename)
        (self.root / 'private.key').write_text('fixture')
        self.publish()
        with self.assertRaisesRegex(ValueError, '凭据'):
            gh.plan_pull()
        self.assert_unchanged()


if __name__ == '__main__':
    unittest.main(verbosity=2)
