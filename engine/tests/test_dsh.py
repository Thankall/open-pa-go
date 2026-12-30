"""Optional real DSH components; no live profile, network, credentials or private vault."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands


class HostTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_commands.CliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.pa = self.cli.invoke
        self.sid = json.loads((self.cli.data/'space.json').read_text())['space_id']

    def test_bridge_rejects_stale_or_untrusted_events(self):
        valid = dict(phase='before', source='human', private=True, space=self.sid,
                     event='e1', user='我喜欢合成茶')
        for change in [dict(space='stale'), dict(private=False), dict(source='tool'), dict(phase='write')]:
            self.pa('bridge', stdin=json.dumps({**valid, **change}), ok=False)
        self.assertFalse((self.cli.data/'records.json').exists())
        self.pa('bridge', stdin=json.dumps(valid))
        self.pa('bridge', stdin=json.dumps({**valid, 'phase':'after', 'outcome':'interrupted'}))
        self.assertFalse(self.pa('review')['pending'])
        self.assertEqual(list(self.pa('resume')['needs_check'].values()), ['interrupted'])

    def stream(self, payload):
        return subprocess.run([sys.executable,'-I','-B','-S',self.cli.app/'pa.py','bridge','--stream'],
                              input=payload,capture_output=True,env=self.cli.env,cwd=self.cli.home,timeout=10)

    def test_pipe_rejects_scope_change_and_malformed_frames(self):
        event = dict(phase='resume',space=self.sid,topic='demo',source='human',private=True)
        def frame(**args):
            return json.dumps({**event,**args}).encode()+b'\n'
        for bad in [frame(topic='other'),frame(private=False),frame(space='other'),frame(binding='stale'),
                    frame()[:-1],b'x'*65537]:
            proc = self.stream(frame()+bad+frame(phase='before',event='bad',user='not admitted'))
            self.assertNotEqual(proc.returncode,0)
            self.assertEqual(len(proc.stdout.splitlines()),1)
            self.assertFalse((self.cli.data/'records.json').exists())

    def test_read_only_fallback_keeps_intents_and_never_opens_turn(self):
        self.pa('intent','add','记得检查','--trigger','备份')
        path = self.cli.data/'records.json'
        before = path.read_bytes()+b' '*(1024*1024)
        path.write_bytes(before)
        event = dict(phase='before',space=self.sid,source='human',private=True,event='big',user='备份',interactive=True)
        proc = self.stream(json.dumps(event).encode()+b'\n')
        self.assertEqual(proc.returncode,0,proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data['read_only'])
        self.assertNotIn('reminders',data)
        self.assertEqual(before,path.read_bytes())
        self.assertEqual(self.pa('intent','list')['items'][0]['remaining'],1)

    @unittest.skipUnless(os.environ.get('DSH_INSTALL_DIR') and shutil.which('node'),
                         'requires installed DSH and Node')
    def test_real_agent_and_ten_compactions(self):
        self.pa('identity', '--revision', '0', '--name', '北星')
        self.pa('profile', 'add', '采用公制', '--key', '单位')
        self.pa('memory', 'add', '纸张规格')
        task = self.pa('task', 'add', '合成样稿')
        self.pa('checkpoint', '--revision', '0', '--focus', task['id'], '--next-step', '复查封面')
        env = dict(self.cli.env, DSH_INSTALL_DIR=os.environ['DSH_INSTALL_DIR'])
        script = Path(__file__).resolve().parents[1]/'lab'/'dsh.mjs'
        proc = subprocess.run(['node', script, self.cli.app, Path(sys.executable).resolve(),
                               self.cli.home/'.config', self.sid, task['id']], env=env, cwd=self.cli.home,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('10 real DSH compactions', proc.stdout)
        self.assertEqual(self.pa('agenda')['ready'][0]['progress'], 90)
        self.assertFalse(self.pa('resume')['needs_check'])
        self.assertEqual([r['text'] for r in self.pa('review')['pending']], ['我喜欢合成茶'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
