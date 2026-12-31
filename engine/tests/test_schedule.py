"""Synthetic authorized wakes only. No running profile, model API or system notification."""
from dataclasses import replace
from datetime import date
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_commands
import core
import native_schedule
import opportunities
import planning
import proactive
import reflection
import vault


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        cli = self.cli = test_commands.CliTests()
        self.addCleanup(cli.doCleanups)
        cli.setUp()
        for setting in (patch.object(vault,'WORKSPACE',cli.app),
                        patch.dict(os.environ,XDG_CONFIG_HOME=str(cli.home/'.config'))):
            setting.start()
            self.addCleanup(setting.stop)
        self.binding = core.bound()
        self.now = core.timestamp('2030-02-05T21:00:00Z')
        self.policy = proactive.Policy('common','UTC',self.now+86400)
        self.sent = []
        with core.transaction(now=self.now) as db:
            task = db.add('task','合成私密个人待办',due='2030-02-05T23:00:00Z')
            db.add('intent','合成私密提醒',trigger='唤醒')
            planning.update(db,task['id'],1,check_at='2030-02-05T21:30:00Z')
            self.plan = proactive.plan_wake(db,self.policy,task['id'],'due')
            self.assertEqual(self.plan.at_ms,core.timestamp('2030-02-06T08:00:00Z')*1000)
            self.assertIsNone(proactive.plan_wake(db,self.policy,task['id'],'changed'))

    def attempt(self,now,allow=True):
        def send(item):
            self.sent.append(item)
            return 'accepted'
        return proactive.dispatch_wake(self.binding,self.plan,self.policy,
                                        lambda plan:allow and plan == self.plan,send,now=now)

    def test_reflect_without_todos_and_respect_feedback(self):
        at = int(self.plan.at_ms/1000)
        ref = 'f'*24
        sources = ['profile','discussion']
        state = dict(status='registered',topic='demo',zone='UTC',first=at,at=['08:00'],ref=ref,
                     include=sources,request={'title':reflection.TITLE,'prompt':reflection.prompt(ref,sources)})
        with core.transaction(now=self.now) as db:
            db.add('memory','合成试印想法',topic='demo',category='idea')
            db.add('memory','未审核',topic='demo',category='decision',candidate=True)
            db.add('profile','小批量试印',key='方式',topic='demo')
            db.add('goal','未授权类别',topic='demo')
            db.add('profile','公共偏好',key='单位')
        path = self.cli.data/'records.json'
        original = path.read_bytes()
        first = native_schedule._check(self.binding,state,at)
        self.assertEqual(first['status'],'reflect')
        self.assertFalse(first['counts'])
        self.assertEqual(first['primary']['summary'],'合成试印想法')
        self.assertEqual([r['summary'] for r in first['context']],['小批量试印'])
        self.assertNotIn('试印',str(state))
        self.assertEqual(native_schedule._check(self.binding,state,at)['status'],'skip')
        reflection.feedback(state,first['ticket'],'later',at)
        self.assertEqual(native_schedule._check(self.binding,state,at+86400)['status'],'quiet')
        again = native_schedule._check(self.binding,state,at+7*86400)
        self.assertNotEqual(again['ticket'],first['ticket'])
        reflection.feedback(state,again['ticket'],'dismiss',at+7*86400)
        self.assertEqual(native_schedule._check(self.binding,state,at+15*86400)['status'],'quiet')
        self.assertEqual(path.read_bytes(),original)

    def test_counts_plan_does_not_grant_reflection(self):
        cli = self.cli
        plan = ('init','schedule','plan','--host','dsh-go','--zone','UTC','--at','09:00')
        preview = cli.invoke(*plan,workspace=True)
        cli.invoke(*plan,'--reflect',workspace=True,ok=False)
        extended = (*plan,'--reflect','--include','goal')
        cli.invoke(*extended,'--confirm',preview['confirm'],workspace=True,ok=False)
        proposal = cli.invoke(*extended,workspace=True)
        self.assertIn('schedule reflect',proposal['request']['prompt'])
        self.assertNotIn('合成私密',str(proposal))
        self.assertEqual(cli.invoke('schedule','status')['status'],'off')

    def test_public_only_scope_and_offline_host_callbacks(self):
        cli = self.cli
        plan = ('init','schedule','plan','--host','dsh-go','--zone','UTC','--at','09:00',
                '--reflect','--include','web','--include','goal','--web-query','paper grants')
        cli.invoke(*plan,workspace=True,ok=False)
        cli.invoke(*plan,'--site','127.0.0.1',workspace=True,ok=False)
        args = (*plan,'--site','example.org')
        preview = cli.invoke(*args,workspace=True)
        self.assertEqual(preview['queries'],['site:example.org paper grants'])
        self.assertNotIn('paper grants',preview['request']['prompt'])
        cli.invoke(*plan,'--site','other.org','--confirm',preview['confirm'],workspace=True,ok=False)
        cli.invoke(*args,'--confirm',preview['confirm'],workspace=True)
        state = native_schedule._load()
        at,ref = state['first'],state['ref']
        state.update(status='registered',id='offline')
        native_schedule._save(state,state['scope'])
        with core.transaction(now=at-1) as db:
            db.add('goal','private paper goal')
        url = 'https://example.org/award'
        calls = []
        async def search(*,queries):
            calls.append(queries)
            return [url,url+'/',url+'?key=secret','https://other.org/item','https://example.org.evil.org/page',
                    'http://example.org/redirect','https://example.org/a.zip','https://example.org/../private']
        async def fetch(*,url):
            calls.append(url)
            return 'synthetic'
        async def extract(*,url,page):
            return dict(title='Public award',summary='paper grants',deadline=date.fromtimestamp(at+3*86400).isoformat())
        async def invoke():
            return await opportunities.discover(ref,authorized=lambda r:r==ref,web_search=search,
                                                web_fetch=fetch,extract=extract)
        with patch.object(Path,'cwd',return_value=cli.app),patch('time.time',return_value=at):
            with self.assertRaises(ValueError):
                native_schedule.run('reflect',ref)
            result = asyncio.run(invoke())
            self.assertEqual(result['primary']['url'],url)
            self.assertEqual(result['context'][0]['summary'],'private paper goal')
            self.assertEqual(asyncio.run(invoke())['status'],'skip')
        self.assertEqual(calls,[preview['queries'],url])
        saved = native_schedule._load()
        self.assertNotIn('research',saved)
        self.assertNotIn('Public award',str(saved))
        self.assertNotIn('private paper goal',str(saved))

    def _auto_plan(self):
        cli = self.cli
        plan = ('init','schedule','plan','--host','dsh-go','--zone','UTC','--at','09:00',
                '--topic','demo','--reflect','--include','web','--auto-web')
        cli.invoke(*plan,workspace=True,ok=False)
        args = (*plan,'--include','goal')
        cli.invoke(*args,'--web-query','open projects','--site','example.org',workspace=True,ok=False)
        preview = cli.invoke(*args,workspace=True)
        self.assertEqual(preview['mode'],'think')
        self.assertNotIn('queries',preview)
        self.assertIn('schedule think',preview['request']['prompt'])
        cli.invoke(*args,'--confirm',preview['confirm'],workspace=True)
        state = native_schedule._load()
        state.update(status='registered',id='offline')
        native_schedule._save(state,state['scope'])
        return state['first'],state['ref']

    def test_autonomous_research_is_optional_and_scoped(self):
        at,ref = self._auto_plan()
        with core.transaction(now=at-1) as db:
            db.add('goal','合成私有试印项目',topic='demo')
            db.add('goal','不在本主题内')
        calls = []
        url = 'https://foundation.org/grant'
        decision = {'action':'quiet'}
        async def plan(*,brief):
            self.assertEqual(brief['primary']['summary'],'合成私有试印项目')
            self.assertNotIn('不在本主题内',str(brief))
            self.assertNotIn('ticket',brief)
            return decision
        async def search(*,queries):
            calls.append(queries)
            return ['https://127.0.0.1/private','https://test.local/page',url]
        async def fetch(*,url):
            calls.append(url)
            return 'synthetic'
        async def extract(*,url,page):
            return dict(title='Printing support',summary='Printing grants',deadline=date.fromtimestamp(at+6*86400).isoformat())
        def wake(day):
            with patch('time.time',return_value=at+day*86400):
                return asyncio.run(opportunities.discover(ref,authorized=lambda r:r==ref,planner=plan,
                                    web_search=search,web_fetch=fetch,extract=extract))
        with patch.object(Path,'cwd',return_value=self.cli.app):
            with self.assertRaises(ValueError):
                native_schedule.run('scout',ref)
            self.assertEqual(wake(0)['status'],'quiet')
            decision.update(action='search',query='合成私有试印项目',public_only=True)
            self.assertEqual(wake(1)['status'],'quiet')
            decision.update(query='printing grants',public_only=False)
            self.assertEqual(wake(2)['status'],'quiet')
            self.assertEqual(calls,[])
            decision['public_only'] = True
            result = wake(3)
            self.assertEqual(result['primary']['url'],url)
            self.assertEqual(wake(4)['status'],'quiet')
            self.assertEqual(calls,[['printing grants'],url])
            decision = {'action':'local'}
            self.assertEqual(wake(5)['primary']['source'],'goal')
            self.assertEqual(len(calls),2)
        saved = native_schedule._load()
        self.assertEqual(len(saved['reflection_history']),2)
        self.assertNotIn('合成私有试印项目',str(saved))
        self.assertNotIn('printing grants',str(saved))

    def test_no_autonomous_search_without_live_evidence(self):
        at,ref = self._auto_plan()
        with patch.object(Path,'cwd',return_value=self.cli.app),patch('time.time',return_value=at):
            self.assertEqual(native_schedule.run('think',ref)['status'],'quiet')
        with core.transaction(now=at+1) as db:
            db.add('goal','合成资料',topic='demo')
        with patch.object(Path,'cwd',return_value=self.cli.app),patch('time.time',return_value=at+86400):
            key = native_schedule.run('think',ref)['run']
            with self.assertRaises(ValueError):
                native_schedule.run('sources',ref,run=key,web_input=[])
            with core.transaction(now=at+86400) as db:
                db.add('goal','更新后的主线索',topic='demo')
            result = native_schedule.run('decide',ref,run=key,web_input=dict(action='search',query='printing grants',public_only=True))
            self.assertEqual(result['status'],'quiet')
            self.assertNotIn('research',native_schedule._load())

    def test_public_sources_are_single_use_and_dated(self):
        ref = 'a'*24
        web = opportunities.scope('paper grants',['example.org'])
        state = dict(status='registered',ref=ref,web=web,include=['web'],last_slot=100,at=['08:00'],
                     request=dict(title=opportunities.TITLE,prompt=opportunities.prompt(ref,['web'],web)))
        key = opportunities.begin(state,100,100)['run']
        url = 'https://example.org/award'
        opportunities.sources(state,key,101,[url])
        with self.assertRaises(ValueError):
            opportunities.sources(state,key,101,[url])
        today = date(2030,2,6)
        item = dict(url=url,title='Public',summary='Synthetic',deadline='2030-02-05')
        with self.assertRaises(ValueError):
            opportunities.accept(state,key,102,today,[{**item,'url':url+'-other'}])
        with self.assertRaises(ValueError):
            opportunities.accept(state,key,701,today,[item])
        self.assertEqual(opportunities.accept(state,key,103,today,[item]),[])
        with self.assertRaises(ValueError):
            opportunities.accept(state,key,104,today,[])

    def test_recheck_before_dispatch(self):
        at = self.plan.at_ms / 1000
        with patch.object(core,'bound',side_effect=AssertionError('must not read')):
            self.assertEqual(self.attempt(at,False)['status'],'denied')
            self.assertEqual(self.attempt(at-1)['status'],'ineligible')
            self.assertEqual(self.attempt(self.policy.expires)['status'],'ineligible')
        self.policy = replace(self.policy,zone='Asia/Tokyo',quiet_start=16,quiet_end=19)
        self.assertEqual(self.attempt(at)['status'],'quiet')
        with core.transaction(now=at) as db:
            planning.update(db,self.plan.ident,self.plan.revision,priority=5)
        self.assertEqual(self.attempt(at+10800)['status'],'stale')
        self.assertFalse(self.sent)

    def test_cancel_and_revoke_after_offline_interval(self):
        at = self.plan.at_ms / 1000
        self.assertEqual(self.attempt(at,False)['status'],'denied')
        with core.transaction(now=at) as db:
            db.modify('cancel',self.plan.ident,self.plan.revision)
            self.assertIsNone(proactive.plan_wake(db,self.policy,self.plan.ident,'due'))
        self.assertEqual(self.attempt(at)['status'],'stale')
        self.assertFalse(self.sent)

    def test_inbox_is_not_delivery_and_retries_are_suppressed(self):
        def offline(payload):
            self.sent.append(payload)
            raise TimeoutError()
        at = self.plan.at_ms / 1000
        result = proactive.dispatch_wake(self.binding,self.plan,self.policy,lambda p:True,offline,now=at)
        self.assertEqual(result['status'],'unknown')
        self.assertTrue(self.attempt(at+60)['duplicate'])
        self.assertEqual(len(self.sent),1)
        with core.transaction(now=at+60) as db:
            self.assertIsNone(proactive.plan_wake(db,self.policy,self.plan.ident,'due'))
            self.assertEqual(proactive.unresolved(db)['items'][0]['status'],'unknown')
            proactive.settle(db,self.plan.key,'delivered')
        self.assertEqual(self.attempt(at+120)['status'],'delivered')
        self.assertEqual(len(self.sent),1)

    @unittest.skipUnless(os.environ.get('DSH_INSTALL_DIR') and shutil.which('node'),'needs DSH and Node')
    def test_real_scheduler_restart_and_durable_inbox(self):
        cli = self.cli
        script = Path(__file__).resolve().parents[1]/'lab'/'schedule.mjs'
        env = dict(cli.env,PA_SYNTHETIC='1',DSH_INSTALL_DIR=os.environ['DSH_INSTALL_DIR'])
        def stage(mode,data):
            proc = subprocess.run(['node',script,mode,Path(sys.executable).resolve(),
                                   self.binding['space_id'],json.dumps(data)],cwd=cli.home,
                                  env=env,capture_output=True,text=True,timeout=30)
            self.assertEqual(proc.returncode,0,proc.stderr)
            return json.loads(proc.stdout)
        path = cli.data/'records.json'
        original = path.read_bytes()
        fixture = stage('register',self.plan.at_ms)
        ticket = fixture['ticket']
        if os.environ.get('PA_TEST_GO_GATE') == '1':
            self.assertTrue(fixture['goGate'])
        self.assertEqual(ticket['atMs'],self.plan.at_ms)
        receipt = stage('recover',fixture)
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual(receipt['status'],'inbox')
        self.assertEqual(receipt['id'],ticket['id'])
        self.assertEqual(receipt['deliveredMs'],self.plan.at_ms+900000)
        self.assertEqual(self.attempt(receipt['deliveredMs']/1000)['status'],'accepted')
        self.assertEqual(stage('replay',fixture),receipt)
        self.assertTrue(self.attempt(receipt['deliveredMs']/1000)['duplicate'])
        self.assertEqual(len(self.sent),1)
        self.assertNotIn('合成私密',str(self.sent))
        self.assertEqual(cli.invoke('intent','list')['items'][0]['remaining'],1)


if __name__=='__main__':
    unittest.main(verbosity=2)
