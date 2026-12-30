"""Offline disaster recovery. Historical executable fixture is explicitly opt-in."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_commands.CliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.home = self.cli.home
        self.pa = self.cli.invoke

    def test_explicit_legacy_cli_and_empty_binding(self):
        source = self.home/'synthetic legacy'
        source.mkdir()
        for folder in ('记录','资料'):
            (source/folder).mkdir()
        (source/'记忆.md').write_text('合成编号123456')
        (source/'事务.md').write_text('核对合成件')
        self.cli.app = shutil.copytree(self.cli.app,self.home/'unbound')
        dest = self.home/'independent'
        plan = self.pa('migrate',source,dest,'--preview')
        self.assertFalse(dest.exists())
        self.pa('migrate',source,dest,'--confirm','stale',ok=False)
        self.assertFalse(self.pa('migrate',source,dest,'--confirm',plan['confirm'])['binding_changed'])
        self.assertEqual(self.pa('init')['status'],'unbound')
        self.cli.bind(dest)
        legacy, = self.pa('context','--query','编号123456')['items']
        self.assertEqual(legacy['kind'],'legacy')
        self.assertEqual(legacy['text'],'合成编号123456')
        self.assertFalse((dest/'records.json').exists())

    def test_recover_without_implicit_grants_or_resurrection(self):
        forgotten = self.pa('memory','add','我喜欢合成灰')
        self.pa('forget',forgotten['id'],'--revision','1')
        self.pa('identity','--revision','0','--name','合成蓝')
        self.pa('task','add','合成待办','--due','2020-01-01T12:00:00Z')
        event = dict(event='demo-turn',source='human',private=True,user='查看待办')
        self.pa('hook','before',stdin=json.dumps(event))
        # Model a crash after a durable reservation and before the sender returned.
        path = self.cli.data/'records.json'
        state = json.loads(path.read_bytes())
        key = self.pa('inbox')['items'][0]['key']
        state['receipts'] = {key:dict(status='reserved',at=100,updated=100)}
        path.write_text(json.dumps(state))
        original = path.read_bytes()
        snapshot, dest = self.home/'snapshot', self.home/'recovered'
        saved = self.pa('backup',snapshot)
        self.cli.app = shutil.copytree(self.cli.app,self.home/'fresh program')
        checked = self.pa('verify',snapshot)
        self.assertEqual((checked['records'],checked['events'],checked['unresolved']),(1,1,1))
        self.assertNotIn('合成',str(checked))
        self.assertEqual(checked['manifest_sha256'],saved['manifest_sha256'])
        self.assertEqual(self.pa('restore',snapshot,dest)['manifest_sha256'],saved['manifest_sha256'])
        self.assertEqual(self.pa('init')['status'],'unbound')
        self.assertEqual((dest/'records.json').read_bytes(),original)
        self.cli.bind(dest)
        self.assertEqual(self.pa('resume')['identity']['name'],'合成蓝')
        self.assertTrue(self.pa('resume')['needs_check'])
        self.assertEqual(self.pa('receipts')['items'][0]['key'],key)
        self.assertFalse(self.pa('inbox')['can_send'])
        self.assertFalse(self.pa('review')['background_running'])
        event.update(user='我喜欢合成灰',event='a-new-event',outcome='completed')
        self.assertFalse(self.pa('hook','after',stdin=json.dumps(event))['record_ids'])
        self.assertEqual(path.read_bytes(),original)

    @unittest.skipUnless(os.environ.get('PA_TEST_UPGRADE')=='1' and shutil.which('git'),
                         'needs trusted full repository and explicit PA_TEST_UPGRADE=1')
    def test_from_preserved_android_050(self):
        # Never import executable code from a personal backup. Export the reviewed
        # program paths from this specific historical Git object, not a moving tag.
        commit = 'bae472de311f82ffcf45e0cb19670665ab48ef17'
        repo = Path(__file__).resolve().parents[2]
        files = {'pa.py',*(f'engine/{m}.py' for m in ('core','adapters','commands','portable',
                'vault','private_github','setup_pa','mcp_stdio'))}
        archive = self.home/'program.tar'
        env = dict(self.cli.env,GIT_NO_REPLACE_OBJECTS='1',GIT_CONFIG_NOSYSTEM='1',GIT_ALLOW_PROTOCOL='file')
        subprocess.run(['git','archive','--format=tar','-o',archive,commit,'--',*sorted(files)],
                       cwd=repo,env=env,timeout=15,check=True)
        current = self.cli.app
        old = self.home/'program-050'
        old.mkdir()
        (old/'engine').mkdir()
        with tarfile.open(archive) as src:
            for name in files:
                member = src.getmember(name)
                self.assertTrue(member.isfile())
                with src.extractfile(member) as reader:
                    (old/name).write_bytes(reader.read())
        self.cli.app = old
        original = self.home/'v050-vault'
        self.cli.bind(original)
        self.pa('memory','add','合成载荷050')
        self.pa('task','add','校对版本')
        (original/'资料'/'附件.bin').write_bytes(bytes(range(256)))
        before = (original/'records.json').read_bytes()
        snap = self.home/'v050-snapshot'
        self.pa('backup',snap)
        self.cli.app = shutil.copytree(current,self.home/'current')
        self.assertEqual(self.pa('verify',snap)['records'],2)
        dest = self.home/'restored-from-050'
        self.pa('restore',snap,dest)
        self.cli.bind(dest)
        self.assertEqual((dest/'资料'/'附件.bin').read_bytes(),bytes(range(256)))
        self.assertEqual((dest/'records.json').read_bytes(),before)
        self.assertEqual(self.pa('context','--query','载荷')['items'][0]['text'],'合成载荷050')
        self.assertEqual(self.pa('agenda')['ready'][0]['text'],'校对版本')
        self.pa('identity','--revision','0','--name','新程序合成设定')
        self.cli.app = old
        self.assertEqual(self.pa('memory','list')['items'][0]['text'],'合成载荷050')
        self.assertEqual((original/'records.json').read_bytes(),before)


if __name__=='__main__':
    unittest.main(verbosity=2)
