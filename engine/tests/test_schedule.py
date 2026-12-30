"""Synthetic authorized wakes only. No running profile, model API or system notification."""
from dataclasses import replace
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
import planning
import proactive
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
