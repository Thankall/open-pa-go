"""Synthetic private event source and in-memory sender; no real scheduling or device APIs."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands
import test_core
import core
import planning
import proactive
import vault


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        case = test_core.CoreTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root = case.path
        self.binding = core.bound()
        self.now = core.timestamp('2030-02-05T12:00:00+00:00')
        self.policy = proactive.Policy('demo','UTC',self.now+86400*10)
        self.sent = []

    def send(self, payload):
        self.sent.append(payload)
        return 'accepted'

    def attempt(self, item, authorize=lambda _:True, sender=None, **changes):
        return proactive.dispatch(self.binding,item,replace(self.policy,**changes),authorize,
                                  sender or self.send,now=self.now)

    def changed(self):
        with core.transaction(now=self.now) as db:
            key = db.add('watch','合成私有版本名称',topic='demo',cooldown=30)['id']
            for n in range(10):
                seen = db.event('observe',str(n),ident=key,value='v1')
                self.assertFalse(seen['notify'])
            self.assertFalse(proactive.inbox(db,'demo')['items'])
            self.assertTrue(db.event('observe','new',ident=key,value='v2')['notify'])
            self.assertTrue(db.event('observe','new',ident=key,value='v2')['duplicate'])
            item, = proactive.inbox(db,'demo')['items']
            return item

    def test_one_shot_not_consumed_by_quotes_or_cancellation(self):
        with core.transaction(now=self.now) as db:
            intent = db.add('intent','核对附件',trigger='备份')
            for msg in ['他说“备份”', '引用：备份', '下次聊备份提醒我', '取消备份提醒', '不要再提醒我备份',
                        '示例\n备份', '`备份`', '「备份」', '《备份》']:
                self.assertFalse(db.event('before',msg,query=msg)['reminders'])
            self.assertEqual(intent['remaining'],1)
            self.assertTrue(db.event('before','real',query='准备备份手机')['reminders'])
            self.assertTrue(db.event('before','real',query='准备备份手机')['duplicate'])
            self.assertFalse(db.event('before','second',query='准备备份手机')['reminders'])
            self.assertFalse(proactive.intent_match('art','start work'))
            self.assertTrue(proactive.intent_match('art','study ART'))

    def test_cancelled_expired_and_notes_never_consume_an_intent(self):
        with core.transaction(now=self.now) as db:
            expired = db.add('intent','到期提醒',trigger='备份',expires='2030-02-05T12:00:01Z')
            cancelled = db.add('intent','核对附件',trigger='备份')
            db.add('memory','备份资料')
            self.assertEqual(db.context('备份')['items'][0]['text'],'备份资料')
            self.assertIsNone(proactive.next_wake(db,self.policy,{expired['id'],cancelled['id']}))
            db.modify('cancel',cancelled['id'],1)
            db.now += 2
            self.assertFalse(db.event('before','new',query='备份')['reminders'])
            self.assertEqual((expired['remaining'],cancelled['remaining']),(1,1))

    def test_no_duplicate_under_concurrent_ticks_then_confirm(self):
        item = self.changed()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.attempt,[item]*6))
        self.assertEqual(sum(bool(r.get('duplicate')) for r in results),5)
        self.assertEqual(len(self.sent),1)
        self.assertNotIn('私有版本',str(self.sent))
        with core.transaction(now=self.now) as db:
            self.assertEqual(proactive.unresolved(db)['items'][0]['status'],'accepted')
            proactive.settle(db,item['key'],'delivered')
            self.assertFalse(proactive.unresolved(db)['items'])
            with self.assertRaises(ValueError):
                proactive.settle(db,item['key'],'failed')
        self.assertEqual(self.attempt(item)['status'],'delivered')
        self.assertEqual(len(self.sent),1)

    def test_lost_reply_crash_and_reconciliation(self):
        item = self.changed()
        def lost(payload):
            self.sent.append(payload)
            raise TimeoutError('synthetic offline')
        self.assertEqual(self.attempt(item,sender=lost)['status'],'unknown')
        self.assertTrue(self.attempt(item)['duplicate'])
        self.assertEqual(len(self.sent),1)
        with core.transaction(now=self.now) as db:
            db.modify('forget',item['id'],item['revision'])
        with core.transaction(now=self.now) as db:
            self.assertEqual(proactive.unresolved(db)['items'][0]['key'],item['key'])
            proactive.settle(db,item['key'],'failed')
        self.assertTrue(self.attempt(item)['duplicate'])
        with core.transaction(now=self.now) as db:
            db.add('task','另一条',topic='demo',due='2029-01-01T00:00:00Z')
            other, = proactive.inbox(db,'demo')['items']
        with self.assertRaises(SystemExit):
            self.attempt(other,sender=lambda _:sys.exit(1),cooldown=0)
        self.assertEqual(self.attempt(other)['status'],'reserved')
        self.assertEqual(len(self.sent),1)

    def test_quiet_hours_expiry_threshold_and_revocation(self):
        item = self.changed()
        self.assertEqual(self.attempt(item,zone='Pacific/Auckland')['status'],'quiet')
        self.assertEqual(self.attempt(item,minimum=5)['status'],'ineligible')
        self.assertEqual(self.attempt(item,expires=self.now)['status'],'ineligible')
        self.assertEqual(self.attempt(item,topic='other')['status'],'stale')
        with patch.object(core,'bound',side_effect=AssertionError('must not open vault')):
            self.assertEqual(self.attempt(item,authorize=lambda _:False)['status'],'denied')
        grants = iter([True,True,False])
        self.assertEqual(self.attempt(item,authorize=lambda _:next(grants))['status'],'revoked')
        self.assertFalse(self.sent)

    def test_due_budget_followup_and_cancellation(self):
        with core.transaction(now=self.now) as db:
            key = db.add('task','合成回访',topic='demo',due='2030-01-01T12:00:00Z')['id']
            planning.update(db,key,1,check_at='2030-02-05T12:00:00Z',interval=86400)
            due,check = list(proactive.offers(db,'demo'))
        self.assertEqual(self.attempt(due)['status'],'accepted')
        self.assertEqual(self.attempt(check)['status'],'cooldown')
        self.now += 1800
        self.assertEqual(self.attempt(check,daily_limit=1)['status'],'budget')
        self.assertEqual(self.attempt(check)['status'],'accepted')
        with core.transaction(now=self.now) as db:
            planning.update(db,key,2,checked=True)
            db.now += 86400
            again, next_check = list(proactive.offers(db,'demo'))
            self.assertEqual(again['key'],due['key'])
            self.assertNotEqual(next_check['key'],check['key'])
            db.modify('cancel',key,3)
        self.now += 86400
        self.assertEqual(self.attempt(next_check)['status'],'stale')
        self.assertEqual(len(self.sent),2)

    def test_stale_watch_and_rebinding(self):
        item = self.changed()
        with core.transaction(now=self.now) as db:
            self.assertFalse(db.observe(item['id'],'v3')['notify'])
            self.assertFalse(proactive.inbox(db,'demo')['items'])
        self.assertEqual(self.attempt(item)['status'],'stale')
        self.now += 30
        with core.transaction(now=self.now) as db:
            self.assertTrue(db.observe(item['id'],'v3')['notify'])
            new, = proactive.inbox(db,'demo')['items']
        self.assertNotEqual(item['key'],new['key'])
        destination = self.root.parent/'alternate'
        vault.initialize('local',destination)
        vault.config_file().unlink()
        vault.bind('local',destination)
        with self.assertRaises(ValueError):
            self.attempt(new)
        self.assertFalse(self.sent)

    def test_advisory_wake_across_dst_and_missing_grant(self):
        # New York skips local 02:00 on this synthetic Sunday.
        start = core.timestamp('2030-03-10T06:00:00Z')
        policy = proactive.Policy('demo','America/New_York',start+86400,quiet_end=2)
        with core.transaction(now=start) as db:
            w = db.add('watch','无事件不轮询',topic='demo')['id']
            self.assertIsNone(proactive.next_wake(db,policy,{w}))
            a = db.add('task','稍后核验',topic='demo',due='2030-03-10T01:15:00-05:00')['id']
            self.assertIsNone(proactive.next_wake(db,policy,set()))
            self.assertEqual(proactive.next_wake(db,policy,{a}),start+3600)
            self.assertIsNone(proactive.next_wake(db,replace(policy,expires=start+1800),{a}))
            self.assertFalse(proactive.inbox(db,'demo')['items'])
            self.assertFalse(self.sent)


class ProactiveCliTests(unittest.TestCase):
    def test_cli_is_read_only_and_rejects_scheduler_as_human(self):
        cli = test_commands.CliTests()
        self.addCleanup(cli.doCleanups)
        cli.setUp()
        pa = cli.invoke
        pa('intent','add','核对附件','--trigger','备份')
        pa('hook','before',stdin=json.dumps(dict(private=True,source='scheduler',user='备份',event='k')),ok=False)
        self.assertEqual(pa('intent','list')['items'][0]['remaining'],1)
        pa('task','add','个人标题','--due','2020-01-01T00:00:00Z')
        before = (cli.data/'records.json').read_bytes()
        item = pa('inbox')
        self.assertFalse(item['can_send'])
        self.assertNotIn('个人标题',str(item))
        self.assertFalse(pa('receipts')['items'])
        self.assertEqual(before,(cli.data/'records.json').read_bytes())


if __name__ == '__main__':
    unittest.main(verbosity=2)
