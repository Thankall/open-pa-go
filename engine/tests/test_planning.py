"""Synthetic task graphs, recovery, follow-up and verification gates."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_commands
import test_core
import commands
import continuity
import core
import planning


class PlanningTests(unittest.TestCase):
    def setUp(self):
        case = test_core.CoreTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.path = case.path

    def test_graph_blocks_completion_and_cycles(self):
        with core.transaction() as db:
            goal = db.add('goal', '排版验收')['id']
            a, b, c = [db.add('task', name, parent=goal)['id'] for name in ['底稿','排版','校样']]
            planning.update(db,b,1,depends=[a])
            planning.update(db,c,1,depends=[b],acceptance='核对页码')
            for deps in ([a],[c],[b],[a,a],[goal],['missing']):
                with self.assertRaises(ValueError):
                    planning.update(db,a,1,depends=deps)
            self.assertNotIn('plan',db.row(a,1))
            self.assertEqual(planning.agenda(db)['goals'][0]['actionable'],[a])
            for action in ['done','forget']:
                with self.assertRaises(ValueError):
                    db.modify(action,b,2)
            with self.assertRaises(ValueError):
                planning.update(db,c,2,progress=50)
            db.modify('done',a,1)
            self.assertEqual(planning.agenda(db)['ready'][0]['id'],b)
            db.modify('done',b,2)
            with self.assertRaises(ValueError):
                db.modify('done',c,2)
            with self.assertRaises(ValueError):
                db.modify('done',goal,1)
            db.modify('done',c,2,proof='样稿页码连续')
            with self.assertRaises(ValueError):
                db.modify('edit',c,3,value='改变任务')
            self.assertEqual(planning.agenda(db)['goals'][0]['children']['done'],3)
            db.modify('done',goal,1)
        with core.transaction() as db:
            self.assertEqual(db.row(c)['plan']['proof'],'样稿页码连续')
            self.assertFalse(planning.agenda(db)['ready'])

    def test_expiry_cancellation_scope_and_replanning(self):
        with core.transaction(now=50) as db:
            a = db.add('task','先决',expires='1970-01-01T00:01:00Z')['id']
            b = db.add('task','依赖者')['id']
            other = db.add('task','隔离',topic='private')['id']
            with self.assertRaises(ValueError):
                planning.update(db,b,1,depends=[other])
            planning.update(db,b,1,depends=[a])
            db.now = 61
            self.assertEqual(db.review()['blocked'][0]['blocked'],[a+':expired'])
            db.modify('cancel',a,1)
            self.assertEqual(planning.agenda(db)['blocked'][0]['blocked'],[a+':cancelled'])
            self.assertNotIn(other,str(planning.agenda(db)))
            planning.update(db,b,2,clear_dependencies=True,blocker='等待复核')
            with self.assertRaises(ValueError):
                db.modify('done',b,3,proof='不能绕过')
            planning.update(db,b,3,blocker='',progress=80)
            db.modify('forget',a,2)
            self.assertEqual(planning.agenda(db)['ready'][0]['progress'],80)

    def test_review_offline_intervals_do_not_schedule_or_repeat(self):
        with core.transaction(now=100) as db:
            key = db.add('task','看样')['id']
            planning.update(db,key,1,interval=60,check_at='1970-01-01T08:02:00+08:00',commitment='回复意见')
            self.assertFalse(db.review()['follow_up'])
            with self.assertRaises(ValueError):
                planning.update(db,key,2,checked=True)
        with core.transaction(now=301) as db:
            self.assertEqual(db.review()['follow_up'][0]['commitment'],'回复意见')
            self.assertFalse(planning.agenda(db)['scheduled'])
            self.assertFalse(db.dirty)
            self.assertEqual(planning.update(db,key,2,checked=True)['plan']['check_at'],360)
            with self.assertRaises(ValueError):
                planning.update(db,key,2,checked=True)
            self.assertFalse(db.review()['follow_up'])
            planning.update(db,key,3,check_at='')
            self.assertNotIn('interval',db.row(key)['plan'])

    def test_priorities_recovery_and_mcp(self):
        with core.transaction() as db:
            low = db.add('task','备用')['id']
            urgent = db.add('task','紧急')['id']
            due = db.add('task','逾期',due='1970-01-01T00:00:00Z')['id']
            continuity.checkpoint(db,0,focus=urgent,next_step='旧的步骤',progress='旧的进度')
            planning.update(db,urgent,1,progress=45,priority=5,next_step='请校对')
            self.assertNotIn('旧的',str(continuity.resume(db)))
            self.assertEqual(continuity.resume(db)['focus']['progress'],45)
            for bad in [dict(progress=100),dict(priority=6),dict(interval=-1),dict(check_at='no-zone'),
                        dict(next_step='password=example'),dict(depends=[low],clear_dependencies=True)]:
                with self.assertRaises(ValueError):
                    planning.update(db,urgent,2,**bad)
        answer = commands.mcp_call(commands.tool_specs(),core.bound(),'pa_review',dict(agenda=True))
        self.assertEqual([r['id'] for r in answer['ready']],[due,urgent,low])
        self.assertEqual(answer['ready'][1]['next'],'请校对')

    def test_corrupt_graph_rejected_before_commit(self):
        with core.transaction() as db:
            a = db.add('task','初稿')['id']
        before = (self.path/'records.json').read_bytes()
        with self.assertRaises(ValueError),core.transaction() as db:
            db.mark(db.row(a),plan={'depends':[a]})
        self.assertEqual((self.path/'records.json').read_bytes(),before)


class CliPlanningTests(unittest.TestCase):
    def test_cross_process_track_and_verify(self):
        cli = test_commands.CliTests()
        self.addCleanup(cli.doCleanups)
        cli.setUp()
        pa = cli.invoke
        a = pa('task','add','确认样式')['id']
        b = pa('task','add','完成排版')['id']
        pa('track',b,'--revision','1','--depends',a,'--acceptance','人工看样','--priority','4')
        self.assertEqual(pa('agenda')['blocked'][0]['id'],b)
        pa('done',a,'--revision','1')
        pa('track',b,'--revision','2','--progress','90','--next-step','核验')
        pa('done',b,'--revision','3',ok=False)
        result = pa('done',b,'--revision','3','--proof','样式符合')
        self.assertEqual(result['plan']['progress'],100)
        self.assertFalse(pa('agenda')['ready'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
