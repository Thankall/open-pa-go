"""Run with python3 -I -B engine/tests/test_vault.py. Only synthetic temp files."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class VaultTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.env = {'HOME': str(self.home), 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8',
                    'XDG_CONFIG_HOME': str(self.home / 'config'), 'GIT_CONFIG_NOSYSTEM': '1'}
        self.pa = self.home / 'program'
        self.script = self.pa / 'engine' / 'vault.py'
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'vault.py', self.script)
        self.data = self.home / '私人 笔记'

    def cli(self, *args, ok=True):
        p = subprocess.run([sys.executable, '-I', '-B', self.script, *args], env=self.env,
                           cwd=self.home, capture_output=True, encoding='utf8', timeout=15)
        self.assertEqual(p.returncode, 0 if ok else 1, p.stderr + p.stdout)
        return json.loads(p.stdout if ok else p.stderr)

    def git(self, *args):
        return subprocess.run(['git', *args], env=self.env, cwd=self.home, capture_output=True,
                              check=True, timeout=15).stdout

    def test_local(self):
        self.assertEqual(self.cli('status'), {'status':'unbound'})
        self.cli('locate', ok=False)
        sid = self.cli('init','local',self.data)['space_id']
        self.assertEqual(self.cli('status')['status'], 'unbound')
        self.cli('bind','local',self.data)
        self.assertEqual(self.cli('locate')['space_id'], sid)
        self.assertEqual(self.cli('status'), {'status':'bound','mode':'local'})
        self.assertEqual(list(self.pa.iterdir()), [self.script.parent])
        cfg, = (self.home / 'config' / 'pa-vault').iterdir()
        self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
        self.cli('bind','local',self.data, ok=False)
        self.cli('unbind')
        self.assertTrue((self.data / 'space.json').exists())

    def test_git_checkout_and_second_copy(self):
        repo = self.home / 'repo'
        self.git('init','-q',repo)
        self.cli('init','local',repo / 'local-mistake',ok=False)
        sid = self.cli('init','git',repo)['space_id']
        self.cli('bind','git',repo)
        self.assertEqual(Path(self.cli('locate')['root']), repo / 'pa-data')
        self.assertEqual(self.git('-C',repo,'ls-files'), b'')
        self.assertEqual(self.git('-C',repo,'remote'), b'')
        self.git('-C',repo,'add','--','pa-data')
        self.git('-C',repo,'-c','user.name=Test','-c','user.email=t@example.invalid','commit','-qm','synthetic fixture')
        copy = self.home / 'copy'
        self.git('clone','-q','--no-local',repo,copy)
        self.cli('unbind')
        self.cli('bind','git',copy)
        self.assertEqual(self.cli('locate')['space_id'], sid)
        self.assertEqual(self.git('-C',copy,'status','--porcelain'), b'')

    def test_no_overwrite(self):
        self.data.mkdir()
        (self.data/'notes').write_text('fixture')
        self.cli('init','local',self.data,ok=False)
        self.cli('bind','local',self.data,ok=False)
        self.assertEqual(list(self.data.iterdir()),[self.data/'notes'])

    def test_boundaries(self):
        for path in (self.pa / 'sub', self.pa, self.home, self.home / 'config' / 'pa-vault',
                     'relative', 'https://example.invalid/repo.git'):
            self.cli('init','local',path,ok=False)
        self.cli('init','git',self.data,ok=False)

    def test_lost_or_swapped(self):
        self.cli('init','local',self.data)
        self.cli('bind','local',self.data)
        moved = self.home / 'elsewhere'
        self.data.rename(moved)
        self.cli('locate',ok=False)
        self.cli('init','local',self.data)
        self.cli('locate',ok=False)
        self.cli('unbind')
        self.cli('bind','local',moved)
        self.assertEqual(Path(self.cli('locate')['root']), moved)

    def test_links(self):
        self.cli('init','local',self.data)
        alias = self.home / 'alias'
        alias.symlink_to(self.data)
        self.cli('bind','local',alias,ok=False)
        self.cli('bind','local',self.data)
        (self.data / '资料' / 'alias').symlink_to(self.pa)
        self.cli('locate',ok=False)

    def test_foreign_instructions(self):
        self.cli('init','local',self.data)
        (self.data / '记录' / 'AGENTS.md').write_text('test')
        self.cli('bind','local',self.data,ok=False)

    def test_new_workspace_is_unbound(self):
        self.cli('init','local',self.data)
        self.cli('bind','local',self.data)
        copy = self.home/'another'
        shutil.copytree(self.pa,copy)
        self.script = copy / 'engine' / 'vault.py'
        self.assertEqual(self.cli('status')['status'], 'unbound')


if __name__ == '__main__':
    unittest.main(verbosity=2)
