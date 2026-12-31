"""Cross-process tests using only disposable workspaces and synthetic records."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class CliTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name).resolve()
        self.env = {'PATH':os.environ['PATH'],'HOME':str(self.home),'LANG':'C.UTF-8'}
        self.app = self.home/'copied app'
        self.app.mkdir()
        src = Path(__file__).resolve().parents[2]
        shutil.copy(src/'pa.py',self.app)
        (self.app/'engine').mkdir()
        for module in ('adapters','commands','continuity','core','learning','mcp_stdio','native_schedule','opportunities','planning','portable','private_github','proactive','recall','recovery','reflection','setup_pa','vault'):
            shutil.copy(src/'engine'/(module+'.py'),self.app/'engine')
        self.data = self.home/'独立目录'
        self.bind(self.data)

    def invoke(self,*args,stdin='',ok=True,workspace=False):
        proc = subprocess.run([sys.executable,'-I','-B',self.app/'pa.py',*args],
                              cwd=self.app if workspace else self.home,input=stdin,env=self.env,capture_output=True,
                              encoding='utf-8',timeout=20)
        self.assertEqual(proc.returncode,0 if ok else 1,proc.stderr)
        if args[0]=='mcp':
            return [json.loads(line) for line in proc.stdout.splitlines()]
        return json.loads(proc.stdout if ok else proc.stderr)

    def bind(self,dest):
        args=('init','local','--path',str(dest))
        preview=self.invoke(*args,'--preview')
        return self.invoke(*args,'--confirm',preview['confirm'])

    def test_parallel_writes(self):
        def write(i):
            return self.invoke('memory','add','synthetic '+str(i))['id']
        with ThreadPoolExecutor(max_workers=3) as pool:
            ids=set(pool.map(write,range(6)))
        self.assertEqual(ids,{row['id'] for row in self.invoke('memory','list')['items']})

    def test_install_and_restore_another_workspace(self):
        self.assertEqual(self.invoke('doctor')['status'],'ok')
        self.assertEqual(self.invoke('install','claude','--apply')['status'],'installed')
        self.assertIn('mcpServers',self.invoke('install','mcp')['config'])
        self.invoke('memory','add','使用蓝色标签')
        snap,copy=self.home/'snapshot',self.home/'new vault'
        self.assertEqual(self.invoke('backup',snap)['status'],'backed_up')
        self.assertFalse(self.invoke('restore',snap,copy)['binding_changed'])
        self.invoke('memory','add','不会出现在旧快照')
        self.app=shutil.copytree(self.app,self.home/'new host')
        self.assertEqual(self.invoke('init')['status'],'unbound')
        self.bind(copy)
        self.assertEqual(len(self.invoke('memory','list')['items']),1)
        self.assertEqual(self.invoke('context','--query','标签')['items'][0]['text'],'使用蓝色标签')

    def test_mcp_pipeline(self):
        self.invoke('memory','add','气泡水')
        def run(*options):
            requests=[('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'test','version':'1'}}),
                      ('notifications/initialized',{}),('tools/list',{}),
                      ('tools/call',{'name':'pa_context','arguments':{'query':'气泡'}}),
                      ('tools/call',{'name':'pa_search','arguments':{'query':'hello','topic':'common','kind':'archive'}}),
                      ('tools/call',{'name':'pa_propose','arguments':{'kind':'memory','text':'待审核'}})]
            frames=[]
            for i,(method,params) in enumerate(requests):
                frame={'jsonrpc':'2.0','method':method,'params':params}
                if i!=1:
                    frame['id']=i
                frames.append(json.dumps(frame)+'\n')
            return self.invoke('mcp',*options,stdin=''.join(frames))
        responses=run()
        self.assertEqual(len(responses[1]['result']['tools']),3)
        self.assertEqual(responses[2]['result']['structuredContent']['items'][0]['text'],'气泡水')
        self.assertTrue(responses[3]['result']['isError'])
        self.assertIn('error',responses[4])
        self.assertEqual(run('--allow-proposals')[4]['result']['structuredContent']['state'],'pending')
        self.assertFalse(self.invoke('memory','search','待审核')['items'])

    def test_hooks(self):
        event=dict(event='synthetic/turn1',source='human',private=True,user='我喜欢清淡',reply='好',outcome='completed')
        payload=json.dumps(event)
        self.invoke('hook','after',stdin=json.dumps({**event,'source':'tool'}),ok=False)
        self.assertEqual(len(self.invoke('hook','after',stdin=payload)['record_ids']),1)
        self.assertTrue(self.invoke('hook','after',stdin=payload)['duplicate'])
        item,=self.invoke('review')['pending']
        self.invoke('approve',item['id'],'--revision','1')
        self.invoke('intent','add','记得提醒','--trigger','清淡')
        # Only a new human turn can consume the newly created intent.
        self.assertTrue(self.invoke('hook','before',stdin=payload)['duplicate'])
        before=self.invoke('hook','before',stdin=json.dumps({**event, 'event':'synthetic/turn2'}))
        self.assertEqual(len(before['reminders']),1)
        self.assertEqual(before['items'][0]['text'],'我喜欢清淡')


if __name__=='__main__':
    unittest.main(verbosity=2)
