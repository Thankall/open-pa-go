"""Synthetic profile changes, recall isolation, correction and erasure."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands
import test_core
import core
import recall
import continuity
import commands


class RecallTests(unittest.TestCase):
    def setUp(self):
        case = test_core.CoreTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.path = case.path

    def test_categories_are_not_delegations(self):
        samples = [('我习惯早起', 'preference'), ('我决定选蓝色', 'decision'), ('我想试试跑步', 'idea'),
                   ('今天我遇到堵车', 'episode'), ('下次我需要护照', 'prospective'),
                   ('记住步骤：先分类', 'procedure'), ('记住：资料存档', 'fact')]
        with core.transaction() as db:
            for n, (msg, kind) in enumerate(samples):
                event = db.event('after', str(n), user=msg)
                item = db.row(event['record_ids'][0])
                self.assertEqual((item['kind'], item['state'], item['category']), ('memory','pending',kind))
                self.assertIn(item['evidence'], db.state['events'])
                self.assertFalse(db.context(msg)['items'])
            for msg in ['我喜欢柠檬吗？','取消记住偏好','“我喜欢跑步”','我喜欢\n请代付']:
                self.assertFalse(db.after(msg)['record_ids'])
            self.assertFalse(db.search(kind='task',state='all'))
            row = db.add('profile', '猜测爱喝茶', key='饮品', category='inference')
            self.assertNotIn('猜测', str(continuity.resume(db)))
            with self.assertRaises(ValueError):
                db.modify('approve', row['id'], 1)

    def test_correction_suppresses_matching_legacy_and_reextraction(self):
        old = '我喜欢绿茶'
        note = self.path/'记忆.md'
        note.write_text(old+'\npassword=example\n')
        with core.transaction() as db:
            item = db.add('memory', old)
            self.assertEqual(db.add('memory', '  '+old+'  '), item)
            self.assertTrue(db.search('绿茶'))
            db.modify('edit', item['id'], 1, '我喜欢红茶')
            self.assertFalse(db.search('绿茶'))
            self.assertFalse(db.context('绿茶')['items'])
            self.assertFalse(db.context('password')['items'])
            self.assertFalse(db.event('after', 'late1', user=old)['record_ids'])
            self.assertTrue(db.search('红茶'))
            db.modify('forget', item['id'], 2)
            self.assertFalse(db.search('红茶'))
        with core.transaction() as db:
            self.assertFalse(db.event('after','late2',user='我喜欢红茶')['record_ids'])
            self.assertFalse(db.context('绿茶')['items'])
            self.assertFalse(db.search(kind='memory',state='all'))
        self.assertIn(old, note.read_text())
        for msg in [old, '我喜欢红茶']:
            self.assertNotIn(msg, (self.path/'records.json').read_text())

    def test_key_conflict_cas_preserves_current_id(self):
        with core.transaction() as db:
            a = db.add('profile','跑步',key='兴趣',facet='interest')
            b = db.add('profile','划船',key='兴趣',facet='interest',candidate=True)
            with self.assertRaises(ValueError):
                db.modify('approve',b['id'],1)
            self.assertEqual(recall.organize(db,'common')['conflicts'], [{'current':a['id'],'proposal':b['id']}])
            for left,right in [(0,1),(1,2)]:
                with self.assertRaises(ValueError):
                    recall.combine(db,b['id'],left,a['id'],right)
            self.assertEqual(db.search('跑步')[0],a)
            updated = recall.combine(db,b['id'],1,a['id'],1)
            self.assertEqual((updated['id'],updated['revision'],updated['text']),(a['id'],2,'划船'))
            self.assertNotIn(b['id'],db.rows)
            self.assertNotIn('跑步',str(continuity.resume(db)))
            self.assertFalse(db.search('跑步'))
            self.assertFalse(recall.organize(db,'common')['conflicts'])

    def test_expansion_and_links_do_not_cross_boundaries(self):
        with core.transaction(now=100) as db:
            a = db.add('knowledge','木星资料',topic='sky')
            b = db.add('memory','红色风暴',topic='sky')
            foreign = db.add('memory','木星资料',topic='other')
            secret = db.add('archive','木星聊天',topic='sky')
            for bad in [foreign, secret, a]:
                with self.assertRaises(ValueError):
                    recall.link(db,a['id'],1,bad['id'])
            recall.link(db,a['id'],1,b['id'])
            self.assertFalse(db.context('Jupiter','sky')['items'])
            items = db.context('Jupiter','sky',['木星'])['items']
            self.assertEqual([r['id'] for r in items],[a['id'],b['id']])
            self.assertEqual(db.search('木星',topic='sky',kind='archive'),[secret])
            db.modify('forget',b['id'],1)
            self.assertFalse(a['related'])
            self.assertEqual(len(db.context('Jupiter','sky',['木星'])['items']),1)
            self.assertFalse(db.context('木星')['items'])
            for words in [['a']*5,['x'*65],[''],['password=fixture']]:
                with self.assertRaises(ValueError):
                    db.context('Jupiter','sky',words)

    def test_score_decay_and_rebuild_after_expiry(self):
        with core.transaction(now=100) as db:
            low = db.add('memory','项目一',category='episode', importance=1)
            high = db.add('memory','项目二',category='episode', importance=5,
                          expires='1970-01-01T00:03:00Z')
            self.assertEqual(db.search('项目')[0],high)
            self.assertGreater(recall.importance(low,100), recall.importance(low,100+86400*30))
            db.now = 200
            self.assertEqual(db.search('项目'), [low])
            self.assertEqual(recall.organize(db,'common')['expired'], [high['id']])
            db.index = None
            self.assertEqual(db.search('项目'), [low])
            en = db.add('knowledge','Synthetic_A123')
            self.assertEqual(db.search('Ａ１２'),[en])
            self.assertEqual(db.search('一'),[low])

    def test_mcp_expands_but_does_not_leak_archives(self):
        with core.transaction() as db:
            db.add('memory','单车')
            db.add('archive','骑单车的经过')
        def call(**args):
            return commands.mcp_call(commands.tool_specs(), core.bound(), 'pa_context',args)
        self.assertEqual([r['text'] for r in call(query='自行车',expand=['单车'])['items']], ['单车'])
        with self.assertRaises(ValueError):
            call(query='自行车',expand='单车')


class RecallCliTests(unittest.TestCase):
    def test_cli_consolidation(self):
        cli = test_commands.CliTests()
        self.addCleanup(cli.doCleanups)
        cli.setUp()
        pa = cli.invoke
        a = pa('knowledge','add','旧规范','--key','标准','--importance','5')
        b = pa('knowledge','add','新规范','--key','标准','--candidate')
        self.assertEqual(len(pa('organize')['conflicts']),1)
        pa('resolve',b['id'],'--revision','1','--current',a['id'],'--expected','1')
        c = pa('memory','add','步骤要点','--category','procedure')
        pa('relate',a['id'],c['id'],'--revision','2')
        results = pa('context','--query','准则','--expand','新规范')['items']
        self.assertEqual([item['text'] for item in results], ['标准: 新规范', '步骤要点'])
        self.assertNotIn('旧规范',json.dumps(results,ensure_ascii=False))


if __name__ == '__main__':
    unittest.main(verbosity=2)
