import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
import vault


class CoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        env = patch.dict(os.environ, {'XDG_CONFIG_HOME':str(home/'cfg')})
        env.start()
        self.addCleanup(env.stop)
        self.path = home/'data'
        vault.initialize('local',self.path)
        vault.bind('local',self.path)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux file locks')
    def test_ofd_fallback_holds_across_binding_checks(self):
        import fcntl
        if (not hasattr(fcntl, 'F_OFD_SETLKW') or sys.maxsize <= 2**32
                or os.uname().machine not in ('aarch64', 'x86_64')):
            self.skipTest('unsupported struct flock ABI')
        with patch.object(fcntl, 'flock', side_effect=OSError(errno.ENOSYS, 'unsupported')):
            with (self.path/'space.json').open('r+b') as other:
                with core.transaction() as c:
                    core.bound()
                    with self.assertRaises(BlockingIOError):
                        fcntl.lockf(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    c.add('memory', '互斥测试')
                fcntl.lockf(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with core.transaction() as c:
                self.assertEqual(len(c.context('互斥测试')['items']), 1)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux file locks')
    def test_lock_permission_error_is_not_bypassed(self):
        with patch('fcntl.flock', side_effect=PermissionError(errno.EACCES, 'denied')):
            with self.assertRaises(PermissionError), core.transaction():
                self.fail('entered transaction without a lock')

    def test_recall_and_topics(self):
        with core.transaction() as c:
            c.add('memory','注意手机耗电',topic='phone')
            c.add('memory','耗电：未确认',candidate=True)
            c.add('archive','耗电：对话记录')
            c.add('profile','简单回答',key='语气')
        with core.transaction() as c:
            self.assertEqual(len(c.search('耗电',topic='phone')),1)
            self.assertEqual(c.search('耗电'),[])
            self.assertEqual(len(c.context('手机的耗电问题','phone')['items']),2)
            self.assertEqual(len(c.context('其他')['items']),1)

    def test_legacy_limit(self):
        (self.path/'记忆.md').write_text('# 旧笔记\n旧偏好：不要香菜\n')
        with core.transaction() as c:
            self.assertEqual(c.context('香菜')['items'][0]['kind'],'legacy')
            for i in range(8):
                c.add('knowledge','香菜' * 200 + str(i))
            items = c.context('香菜')['items']
            self.assertEqual(len(items),4)
            self.assertLessEqual(sum(len(i['text']) for i in items),1200)

    def test_revision_and_forget(self):
        with core.transaction() as c:
            row = c.add('profile','简短',key='style')
            self.assertIs(row,c.add('profile','简短',key='style'))
            with self.assertRaises(ValueError):
                c.add('profile','详细',key='style')
            c.modify('edit',row['id'],1,'详细')
            with self.assertRaises(ValueError):
                c.modify('edit',row['id'],1,'旧值')
            c.modify('forget',row['id'],2)
        self.assertNotIn('详细',(self.path/'records.json').read_text())

    def test_event_idempotency_and_opt_in(self):
        with core.transaction() as c:
            result = c.event('after','t1',user='记住：只喝温水',reply='ok')
            self.assertFalse(c.search('温水'))
            self.assertFalse(c.search(kind='archive'))
            key, = result['record_ids']
            c.modify('approve',key,1)
            self.assertEqual(len(c.search('温水')),1)
            c.modify('forget',key,2)
        with core.transaction() as c:
            self.assertTrue(c.event('after','t1',user='记住：只喝温水')['duplicate'])
            self.assertFalse(c.rows)
            c.event('after','cancel',user='记住：未完成',outcome='aborted',archive=True)
            self.assertFalse(c.rows)
            c.event('after','t2',user='hello',reply='ok',archive=True)
            self.assertEqual(len(c.search(kind='archive')),1)

    def test_time_goal_and_task(self):
        with core.transaction(now=100) as c:
            goal = c.add('goal','迁移设备')['id']
            self.assertEqual(len(c.review()['goals_without_next_step']),1)
            task = c.add('task','备份数据',parent=goal,due='1970-01-01T08:01:40+08:00')
            self.assertEqual(c.review()['due'][0]['id'],task['id'])
            with self.assertRaises(ValueError):
                c.modify('done',goal,1)
            with self.assertRaises(ValueError):
                c.add('task','未提供时区',due='2030-01-01')
            c.modify('done',task['id'],1)
            c.modify('done',goal,1)
            self.assertEqual(c.review()['due'],[])

    def test_expiry_and_intents(self):
        with core.transaction(now=100) as c:
            row = c.add('intent','提醒查附件',trigger='迁移',cooldown=10,times=2)
            c.add('memory','短时笔记',expires='1970-01-01T00:01:50Z')
            for i,now in enumerate([100,101,110,120]):
                c.now = now
                result = c.event('before',str(i),query='准备迁移')
                self.assertEqual(bool(result['reminders']),i in (0,2))
            self.assertEqual(row['state'],'done')
            self.assertFalse(c.search('短时'))

    def test_watch_and_cancel(self):
        with core.transaction(now=100) as c:
            w = c.add('watch','版本',cooldown=30)
            for i,(now,version) in enumerate([(100,'v1'),(110,'v2'),(115,'v3'),(141,'v3'),(200,'v3')]):
                c.now = now
                result = c.event('observe',str(i),ident=w['id'],value=version)
                self.assertEqual(result['notify'],i in (1,3))
                self.assertFalse(result['delivered'])
            c.modify('cancel',w['id'],w['revision'])
            with self.assertRaises(ValueError):
                c.observe(w['id'],'v4')

    def test_repeated_lesson(self):
        with core.transaction() as c:
            for i in range(2):
                c.add('lesson','发布前核对隐私')
            self.assertEqual(len(c.review()['skill_suggestions']),1)
            s=c.add('skill','操作建议')
            self.assertEqual(s['state'],'pending')
            self.assertFalse(c.search('操作建议'))
            c.modify('approve',s['id'],1)
            c.modify('edit',s['id'],2,'改进版本')
            self.assertFalse(c.search('改进版本'))
            c.modify('rollback',s['id'],3)
            self.assertEqual(s['text'],'操作建议')
            self.assertEqual(s['state'],'pending')

    def test_rollback_and_invalid_state(self):
        with self.assertRaises(ValueError),core.transaction() as c:
            c.add('memory','never kept')
            c.add('memory','password=credential')
        self.assertFalse((self.path/'records.json').exists())
        bad = self.path/'records.json'
        bad.write_text(json.dumps({'schema':1,'space_id':'other'}))
        with self.assertRaises(ValueError),core.transaction():
            self.fail('wrong space')

    def test_switch(self):
        binding = core.bound()
        other = self.path.parent / 'other'
        vault.initialize('local',other)
        with self.assertRaises(ValueError),core.transaction() as c:
            c.add('memory','must not transfer')
            cfg=vault.config_file()
            cfg.unlink()
            vault.bind('local',other)
        with self.assertRaises(ValueError),core.transaction(expected=binding):
            self.fail('changed binding')
        self.assertFalse((other/'records.json').exists())


if __name__=='__main__':
    unittest.main(verbosity=2)
