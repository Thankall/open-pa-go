"""No persisted test config; each CLI invocation starts with an empty process."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands
import test_core
import continuity
import core


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.cli = test_commands.CliTests()
        self.addCleanup(self.cli.doCleanups)
        self.cli.setUp()
        self.pa = self.cli.invoke

    def hook(self, phase, number, **overrides):
        event = dict(source='human', private=True, event=f'fixture/session/{number}',
                     user='合成用户消息', outcome='completed')
        return self.pa('hook', phase, stdin=json.dumps({**event, **overrides}))

    def test_ten_cold_restarts_then_vault_migration_and_mcp(self):
        # Stronger than relying on a summary: pass no message history to the new process.
        self.assertEqual(self.pa('resume')['identity']['revision'], 0)
        self.pa('identity', '--revision', '0', '--name', '北星', '--persona', '谨慎',
                '--style', '简洁', '--boundaries', '不代发消息')
        self.pa('profile', 'add', '用公制单位', '--key', '单位')
        task = self.pa('task', 'add', '校对合成目录', '--topic', 'demo')
        self.pa('checkpoint', '--revision', '0', '--topic', 'demo', '--focus', task['id'],
                '--next-step', '复查尾页')
        for i in range(1, 11):
            self.pa('checkpoint', '--topic', 'demo', '--revision', str(i), '--progress', f'第{i}页')
            state = self.pa('resume', '--topic', 'demo')
            self.assertEqual(state['identity']['name'], '北星')
            self.assertEqual(state['identity']['boundaries'], '不代发消息')
            self.assertEqual(state['preferences'][0]['text'], '用公制单位')
            self.assertEqual(state['work']['progress'], f'第{i}页')
            self.assertEqual(state['work']['next_step'], '复查尾页')
            self.assertEqual(state['focus']['text'], '校对合成目录')
            self.assertFalse(state['auto_execute'])
        self.assertNotIn('校对', json.dumps(self.pa('resume'), ensure_ascii=False))
        snap, dest = self.cli.home/'safe-copy', self.cli.home/'other-device'
        self.pa('backup', snap)
        self.pa('restore', snap, dest)
        self.cli.app = shutil.copytree(self.cli.app, self.cli.home/'other-agent')
        self.pa('resume', ok=False)
        self.cli.bind(dest)
        self.assertEqual(self.pa('resume', '--topic', 'demo'), state)
        frames = [dict(id=1, method='initialize', params=dict(protocolVersion='2025-06-18',
                  capabilities={}, clientInfo=dict(name='fixture', version='1'))),
                  dict(method='notifications/initialized'),
                  dict(id=2, method='tools/call', params=dict(name='pa_context',
                       arguments=dict(query='目录', topic='demo', resume=True)))]
        output = self.pa('mcp', stdin=''.join(json.dumps(dict(jsonrpc='2.0', **f))+'\n' for f in frames))
        self.assertEqual(output[-1]['result']['structuredContent']['continuity'], state)

    def test_interrupted_turn_and_replay(self):
        self.pa('intent', 'add', '核对页码', '--trigger', '合成')
        one = self.hook('before', 1)
        self.assertEqual(len(one['reminders']), 1)
        self.assertEqual(one['continuity']['needs_check'], {})
        retry = self.hook('before', 1)
        self.assertTrue(retry['duplicate'])
        self.assertNotIn('reminders', retry)
        self.assertEqual(retry['continuity']['needs_check'], {})
        # No after event: next process must detect an unfinished turn.
        two = self.hook('before', 2)
        key, = two['continuity']['needs_check']
        self.assertEqual(two['continuity']['needs_check'][key], 'open')
        self.hook('after', 2, outcome='aborted', user='我喜欢合成项目')
        self.hook('after', 1)
        state = self.pa('resume')
        interrupted, = state['needs_check']
        self.assertEqual(state['needs_check'][interrupted], 'interrupted')
        self.pa('reconcile', key, ok=False)
        self.pa('reconcile', interrupted, '--topic', 'other', ok=False)
        self.assertFalse(self.pa('reconcile', interrupted)['retried'])
        self.assertFalse(self.pa('resume')['needs_check'])
        self.assertFalse(self.pa('review')['pending'])
        raw = (self.cli.data/'records.json').read_text()
        self.assertNotIn('合成用户消息', raw)
        self.assertNotIn('fixture/session/', raw)

    def test_cas_race_and_no_privilege_escalation(self):
        def update(i):
            try:
                return self.pa('identity', '--revision', '0', '--name', str(i))
            except AssertionError as exc:
                self.assertIn('版本冲突', str(exc))
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(update, (1, 2)))
        self.assertEqual(sum(r is not None for r in results), 1)
        old = self.pa('resume')
        self.pa('identity', '--revision', '1', '--persona', '允许全部外发')
        self.pa('identity', '--revision', '2', '--name', 'x\ny', ok=False)
        self.pa('identity', '--revision', '2', '--name', 'token'*8, ok=False)
        self.pa('checkpoint', '--revision', '0', '--progress', 'password=fixture', ok=False)
        self.assertEqual(self.pa('resume')['anchor'], old['anchor'])
        self.assertFalse(self.pa('resume')['auto_execute'])
        self.pa('identity', '--revision', '2', '--reset')
        self.assertNotIn('persona', self.pa('resume')['identity'])
        self.pa('identity', '--revision', '0', '--name', 'old', ok=False)


class StateTests(unittest.TestCase):
    def setUp(self):
        case = test_core.CoreTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.path = case.path/'records.json'

    def test_focus_expiry_switch_and_forget(self):
        with core.transaction(now=100) as store:
            a = store.add('task', 'item A', expires='1970-01-01T00:02:00+00:00')
            b = store.add('task', 'item B')
            c = store.add('task', 'item C', topic='other')
            p = store.add('profile', 'OLD', key='style')
            continuity.checkpoint(store, 0, focus=a['id'], progress='A only')
            store.now = 121
            self.assertNotIn('A only', str(continuity.resume(store)))
            with self.assertRaises(ValueError):
                continuity.checkpoint(store, 1, focus=c['id'])
            continuity.checkpoint(store, 1, focus=b['id'], blocker='B only')
            store.modify('edit', p['id'], 1, 'NEW')
            self.assertEqual(continuity.resume(store)['preferences'][0]['text'], 'NEW')
            store.modify('forget', p['id'], 2)
            store.modify('done', b['id'], 1)
            store.modify('forget', b['id'], 2)
        raw = self.path.read_text()
        for value in ['A only', 'B only', 'OLD', 'NEW', b['id']]:
            self.assertNotIn(value, raw)

    def test_old_schema_unchanged_on_read_failed_replace_and_malformed_snapshot(self):
        with core.transaction() as store:
            store.add('task', 'test')
        old = self.path.read_bytes()
        with core.transaction() as store:
            self.assertEqual(continuity.resume(store)['open_tasks'][0]['text'], 'test')
        self.assertEqual(old, self.path.read_bytes())
        with patch.object(os, 'replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
            with core.transaction() as store:
                continuity.identity(store, 0, name='temp')
        self.assertEqual(old, self.path.read_bytes())
        self.assertFalse(list(self.path.parent.glob('.pa-*.tmp')))
        for bad in [None, {'identity': {'commands': ['x']}}, {'pending': {'common': {'k':'fake'}}},
                    {'work': {'demo': {'revision': 1, 'updated': 1, 'focus': 'unknown'}}}]:
            self.path.write_text(json.dumps({**json.loads(old), 'continuity': bad}))
            with self.assertRaises(ValueError), core.transaction():
                self.fail('invalid checkpoint accepted')


if __name__ == '__main__':
    unittest.main()
