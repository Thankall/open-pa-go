"""Offline integration tests: real Git locally, no GitHub credentials or network."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup_pa as setup
import private_github as gh
import vault


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.target = self.home / '单独 保存'
        self.remote = self.home / 'remote.git'
        self.base = self.home / 'PA'
        self.base.mkdir()
        env = dict(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / 'config'),
                   LANG='C.UTF-8', PATH=os.environ['PATH'], GIT_CONFIG_NOSYSTEM='1')
        self.start(patch.dict(os.environ, env, clear=True))
        self.start(patch.object(vault, 'WORKSPACE', self.base))
        self.repo = dict(full_name='sample/notes', owner={'type':'User'}, private=True,
                         visibility='private', fork=False, archived=False,
                         permissions={'push':True}, id=42, default_branch='main')
        self.calls = []
        self.https = 'https://github.com/sample/notes.git'
        run = gh.command

        def transport(argv, *, env=None, cwd=None):
            if argv[0] == 'gh':
                self.calls.append(argv)
                self.assertEqual(argv[1:4], ['api','--hostname','github.com'])
                if argv[4] == 'user':
                    return '{"login":"sample"}'
                if argv[4] == 'user/repos':
                    self.assertIn('private=true', argv)
                    self.assertIn('auto_init=true', argv)
                    self.assertIn('name=notes', argv)
                else:
                    self.assertEqual(argv[4], 'repos/sample/notes')
                return json.dumps(self.repo)
            self.assertEqual(argv[0], 'git')
            env['GIT_ALLOW_PROTOCOL'] = 'file'
            if '--get-url' not in argv and self.https in argv:
                argv = [str(self.remote) if a == self.https else a for a in argv]
            output = run(argv, env=env, cwd=cwd)
            if 'clone' in argv:
                self.git('-C', argv[-1], 'remote','set-url','origin',self.https)
            return output
        self.start(patch.object(gh,'command',side_effect=transport))

    def start(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.run(['git', *args], capture_output=True, check=True,
                              cwd=self.home, timeout=10, encoding='utf8').stdout.strip()

    def seed(self):
        self.git('init','-b','main','seed')
        self.git('-C','seed','-c','user.name=Test','-c','user.email=sample@example.invalid',
                 'commit','--allow-empty','-m','initial')
        self.git('clone','--bare','seed',self.remote)

    def create(self):
        self.seed()
        plan = setup.preview('create', self.target, 'notes')
        self.assertFalse(self.target.exists())
        self.assertFalse(any(c[4]=='user/repos' for c in self.calls))
        return setup.apply_plan(plan)

    def test_cloned_program_first_run(self):
        script = Path(setup.__file__)
        def cli(*argv):
            p = subprocess.run([sys.executable,'-I','-B',script,*argv],env=os.environ,
                               stdin=subprocess.DEVNULL,capture_output=True,check=True,encoding='utf8')
            return json.loads(p.stdout)
        self.assertEqual(cli()['status'],'unbound')
        args = ['local','--path',str(self.target)]
        plan = cli(*args,'--preview')
        self.assertFalse(self.target.exists())
        self.assertEqual(cli(*args,'--confirm',plan['confirm'])['status'],'bound')
        self.assertEqual(cli()['status'],'bound')

    def test_guide_cancel_and_default_path(self):
        args = argparse.Namespace(action=None,path=None,repo=None,confirm=None,preview=False)
        with patch('builtins.input',side_effect=['1','','no']), patch.object(sys.stdin,'isatty',return_value=True), patch('builtins.print'):
            self.assertEqual(setup.guide(args)['status'],'cancelled')
        self.assertFalse((self.home / 'PA-data').exists())

    def test_git_local_existing(self):
        self.git('init',self.target)
        sid = vault.initialize('git',self.target)
        result = setup.apply_plan(setup.preview('git',self.target))
        self.assertEqual(sid,result['space_id'])
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_no_rebind_or_bad_location(self):
        with self.assertRaises(ValueError):
            setup.preview('create',self.base/'data','notes')
        setup.apply_plan(setup.preview('local',self.target))
        with self.assertRaises(ValueError):
            setup.preview('create',self.home/'new','notes')
        self.assertFalse(self.calls)

    def test_repo_url(self):
        for name in ('sample/notes','notes',self.https,'git@github.com:sample/notes.git'):
            self.assertEqual(gh.repo_name(name,'sample'),'sample/notes')
        for name in ('https://other.invalid/sample/notes','other/notes','sample/open-pa-go',
                     'https://token@github.com/sample/notes','../notes','--private','notes?x=1'):
            with self.assertRaises(ValueError):
                gh.repo_name(name,'sample')

    def test_create_sync_restore(self):
        created = self.create()
        (self.target/'not-vault').write_text('do not send')
        note = self.target/'pa-data'/'记忆.md'
        note.write_text('synthetic note')
        plan = gh.plan_sync()
        self.assertEqual(len(plan['changes']),5)
        self.assertEqual(self.git('-C',self.target,'diff','--cached','--name-only'),'')
        saved = gh.push(plan)
        self.assertEqual(self.git('-C',self.remote,'rev-parse','HEAD'),saved['commit'])
        self.assertFalse(gh.plan_sync()['changes'])
        note.write_text('revised')
        second = gh.plan_sync()
        self.assertEqual(second['changes'],[['M','pa-data/记忆.md']])
        gh.push(second)
        self.start(patch.object(vault,'WORKSPACE',self.home/'second-program'))
        copy = self.home/'second-vault'
        restored = setup.apply_plan(setup.preview('restore',copy,self.https))
        self.assertEqual(restored['space_id'],created['space_id'])
        self.assertEqual((copy/'pa-data'/'记忆.md').read_text(),'revised')
        self.assertFalse((copy/'not-vault').exists())

    def test_restore_does_not_seed_empty_repo(self):
        self.seed()
        with self.assertRaises(ValueError):
            setup.apply_plan(setup.preview('restore',self.target,'notes'))
        self.assertFalse((self.target/'pa-data').exists())
        self.assertEqual(vault.locate()['status'],'unbound')

    def test_structured_records_sync_and_pull(self):
        import core
        self.create()
        with core.transaction() as store:
            store.add('memory','synthetic first device')
        setup.apply_plan(setup.preview('sync',None))
        with patch.object(vault,'WORKSPACE',self.home/'other-app'):
            setup.apply_plan(setup.preview('restore',self.home/'other-data','notes'))
            with core.transaction() as store:
                self.assertEqual(len(store.search('synthetic')),1)
                store.add('memory','synthetic second device')
            setup.apply_plan(setup.preview('sync',None))
        received=setup.apply_plan(setup.preview('pull',None))
        self.assertEqual(received['status'],'pulled')
        with core.transaction() as store:
            self.assertEqual(len(store.search('synthetic')),2)

    def test_public_or_replaced(self):
        self.create()
        plan = gh.plan_sync()
        self.repo['visibility'] = 'public'
        with self.assertRaises(ValueError):
            gh.push(plan)
        self.repo.update(visibility='private',id=99)
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_redirected_push_url(self):
        self.create()
        self.git('-C',self.target,'remote','set-url','--push','origin','https://github.com/sample/other.git')
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_noninteractive_preview_cannot_be_reused_for_another_path(self):
        plan = setup.preview('local', self.target)
        args = argparse.Namespace(action='local',path=self.home/'different',repo=None,
                                  confirm=setup.fingerprint(plan),preview=False)
        with self.assertRaises(ValueError):
            setup.guide(args)
        self.assertFalse((self.home/'different').exists())

    def test_url_rewrite_is_not_allowed(self):
        self.create()
        self.git('-C',self.target,'config','url.https://example.invalid/.pushInsteadOf',self.https)
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_stale_or_staged(self):
        self.create()
        plan = gh.plan_sync()
        (self.target/'pa-data'/'记忆.md').write_text('after preview')
        with self.assertRaises(ValueError):
            gh.push(plan)
        self.git('-C',self.target,'add','pa-data')
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_unexpected_files(self):
        self.create()
        (self.target/'pa-data'/'.env').write_text('test')
        with self.assertRaises(ValueError):
            gh.plan_sync()

    def test_divergence(self):
        self.create()
        self.git('-C',self.target,'-c','user.name=Test','-c','user.email=sample@example.invalid',
                 'commit','--allow-empty','-m','unreviewed')
        with self.assertRaises(ValueError):
            gh.plan_sync()


if __name__ == '__main__':
    unittest.main(verbosity=2)
