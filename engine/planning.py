"""Goal and task graph: advisory ordering, never authority to execute."""
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
import math
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from vault import require


def validate(state):
    rows = state['records']
    graph = {}
    for ident, row in rows.items():
        if row['kind'] not in ('goal', 'task'):
            require('plan' not in row and 'parent' not in row, '非事务不能带有计划')
            continue
        if 'parent' in row:
            parent = rows.get(row['parent'])
            require(row['kind'] == 'task' and parent and parent['kind'] == 'goal'
                    and row['topic'] == parent['topic'], '无效父目标')
        plan = row.get('plan')
        if 'plan' not in row:
            continue
        require(isinstance(plan, dict) and set(plan) <= {'depends', 'priority', 'progress', 'blocker',
                'next', 'commitment', 'acceptance', 'check_at', 'interval', 'proof', 'verified_at'}, '事务字段无效')
        for k, lo, hi in [('priority',1,5), ('progress',0,100), ('interval',0,31536000)]:
            if k in plan:
                require(type(plan[k]) is int and lo <= plan[k] <= hi, '事务参数越界')
        for k in ('check_at', 'verified_at'):
            if k in plan:
                require(type(plan[k]) in (int,float) and math.isfinite(plan[k]), '时间无效')
        for k in ('blocker','next','commitment','acceptance','proof'):
            if k in plan:
                require(isinstance(plan[k], str) and 0 < len(plan[k]) <= 240, '事务摘要无效')
        deps = plan.get('depends', [])
        require(isinstance(deps, list) and len(deps) <= 32 and all(isinstance(k, str) for k in deps)
                and len(set(deps)) == len(deps), '依赖列表无效')
        for dep in deps:
            target = rows.get(dep)
            require(row['kind'] == 'task' and target and target['kind'] == 'task'
                    and target['topic'] == row['topic'], '仅可依赖同主题任务')
        graph[ident] = deps
        require(plan.get('progress', 0) < 100 or row['state'] == 'done', '未验收不能标记完成')
        if row['state'] == 'done' and plan.get('acceptance'):
            require(plan.get('proof') and 'verified_at' in plan, '缺少验收记录')
        if row['state'] == 'done':
            require(all(rows[k]['state'] == 'done' for k in deps) and not plan.get('blocker'),
                    '完成记录存在未解除的阻塞')
        require(not plan.get('interval') or 'check_at' in plan, '缺少回访时间')
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise ValueError('任务依赖不能成环') from None


def reasons(store, row):
    plan = row.get('plan', {})
    result = []
    if plan.get('blocker'):
        result.append(plan['blocker'])
    if row.get('parent') and not store.active(store.row(row['parent'])):
        result.append('父目标已失效')
    for dep in plan.get('depends', []):
        target = store.row(dep)
        if target['state'] != 'done':
            status = target['state'] if store.active(target) or target['state'] != 'active' else 'expired'
            result.append(f'{dep}:{status}')
    return result


def update(store, ident, revision, *, depends=None, clear_dependencies=False, priority=None,
           progress=None, blocker=None, next_step=None, commitment=None, acceptance=None,
           check_at=None, interval=None, checked=False, focus_in=None, work_revision=None, summary=None, due=None):
    from core import text, timestamp
    import continuity
    row = store.row(ident, revision)
    require(row['kind'] in ('task','goal') and store.active(row), '仅可跟踪有效事务')
    handing_off = work_revision is not None
    require(handing_off == (focus_in is not None) and (summary is None or handing_off),
            '交接须同时指定 --focus-in 和 --work-revision')
    require(not handing_off or focus_in == row['topic'], '交接主题须与事项完全一致')
    plan = row.get('plan', {}).copy()
    require(not (clear_dependencies and depends is not None), '不能同时设置和清除依赖')
    if depends is not None or clear_dependencies:
        require(row['kind'] == 'task', '只有任务能设置前置条件')
        plan['depends'] = [] if clear_dependencies else depends
    for name, value in [('blocker',blocker), ('next',next_step), ('commitment',commitment),
                        ('acceptance',acceptance)]:
        if value == '':
            plan.pop(name, None)
        elif value is not None:
            plan[name] = text(value, 240)
    for name, value in [('priority',priority), ('progress',progress), ('interval',interval)]:
        if value is not None:
            plan[name] = value
    if check_at == '':
        plan.pop('check_at', None)
        plan.pop('interval', None)
    elif check_at is not None:
        plan['check_at'] = timestamp(check_at)
        require(plan['check_at'] < row.get('expires',math.inf),'回访时间必须早于事项失效时间')
    require(not plan.get('interval') or 'check_at' in plan, '请指定首次回访时间')
    if checked:
        require(check_at is None and interval is None and plan.get('check_at', math.inf) <= store.now,
                '只能确认已到期回访，不能同时改期')
        previous = plan.pop('check_at')
        every = plan.get('interval', 0)
        if every:
            future = previous + ((store.now - previous) // every + 1) * every
            if future < row.get('expires',math.inf):
                plan['check_at'] = future
            else:
                plan.pop('interval',None)
    new_due = row.get('due') if due is None else (timestamp(due) if due != '' else None)
    if due is not None and new_due is not None:
        require(new_due < row.get('expires',math.inf), '截止时间必须早于事项失效时间')
    changed = plan != row.get('plan', {}) or new_due != row.get('due')
    require(changed or handing_off, '没有变更')
    # Validate the proposed graph before touching the live row, even for in-process callers.
    trial = dict(row, plan=plan)
    validate({'records': {**store.rows, ident:trial}})
    if progress is not None and progress > row.get('plan', {}).get('progress', 0):
        require(not reasons(store, trial), '受阻任务不能上调进度')
    # A stale checkpoint must not override the updated task after compaction.
    snap = store.state.get('continuity', {}).get('work', {}).get(row['topic'], {})
    clear = {k:'' for k,v in [('progress',progress), ('next_step',next_step), ('blocker',blocker)]
             if v is not None and k in snap}
    def save():
        if new_due is None:
            row.pop('due',None)
        else:
            row['due'] = new_due
        return store.mark(row,plan=plan)

    if handing_off:
        if summary is not None:
            clear['progress'] = summary
        # Check both versions before mutating the row. If focus changes,
        # checkpoint discards the previous task's text rather than carrying it over.
        work = continuity.checkpoint(store,work_revision,topic=focus_in,focus=ident,**clear)
        if changed:
            save()
        return {'item':brief(store,row),'work':work,'scheduled':False,'auto_execute':False}
    if snap.get('focus') == ident and clear:
        continuity.checkpoint(store, snap['revision'], topic=row['topic'], **clear)
    return save()


def complete(store, row, proof):
    from core import text
    require(not reasons(store, row), '任务仍受阻，先核对依赖与阻塞')
    plan = row.get('plan', {}).copy()
    require(not plan.get('acceptance') or proof, '有验收标准的任务须提供核对依据')
    if proof is not None:
        plan.update(proof=text(proof, 240), verified_at=store.now)
    plan['progress'] = 100
    return store.mark(row, state='done', plan=plan)


def brief(store, row):
    plan = row.get('plan', {})
    blocked = reasons(store, row)
    return {'id':row['id'], 'revision':row['revision'], 'text':row['text'][:100],
            'topic':row['topic'],'due':row.get('due'),'check_at':plan.get('check_at'),
            'priority':plan.get('priority', 3), 'progress':plan.get('progress', 0),
            'next':plan.get('next', '')[:120], 'blocked':blocked[:3],
            'check_due':plan.get('check_at', math.inf) <= store.now,
            'overdue':row.get('due', math.inf) <= store.now,
            'commitment':plan.get('commitment', '')[:120]}


def agenda(store, topic='common', *, offset=0):
    require(type(offset) is int and offset>=0,'列表起点不能为负数')
    items = [r for r in store.rows.values() if r['kind'] in ('goal','task')
             and r['topic'] in ('common', topic)]
    children = {}
    for row in items:
        if 'parent' in row:
            children.setdefault(row['parent'], []).append(row)
    active = [r for r in items if store.active(r)]
    active.sort(key=lambda r: (r.get('due',math.inf) > store.now, -r.get('plan',{}).get('priority',3),
                               r.get('due',math.inf), r['id']))
    views = {r['id']:brief(store, r) for r in active}
    ready, blocked, goals = [], [], []
    for row in active:
        summary = views[row['id']]
        if row['kind'] == 'goal':
            parts = children.get(row['id'], [])
            counts = {s:sum(p['state'] == s for p in parts) for s in ('done','pending','cancelled','active')}
            actionable = [p['id'] for p in parts if p['id'] in views and not views[p['id']]['blocked']]
            goals.append({**summary, 'children':counts, 'actionable':actionable[:5],
                          'stalled':not actionable and bool(counts['active'] or counts['pending'])})
        elif summary['blocked']:
            blocked.append(summary)
        else:
            ready.append(summary)
    groups = {'ready':ready,'blocked':blocked,'goals':goals,
              'follow_up':[v for v in views.values() if v['check_due']],
              'commitments':[v for v in views.values() if v['commitment']]}
    return {**{k:items[offset:offset+10] for k,items in groups.items()},
            'counts':{k:len(items) for k,items in groups.items()},'scheduled':False}


def briefing(store, zone, topic='common'):
    """Private day view. No delivery, reminder consumption or implicit progress."""
    from core import text
    import proactive
    topic = text(topic,80)
    try:
        tz = ZoneInfo(text(zone,80))
    except (ValueError,ZoneInfoNotFoundError):
        raise ValueError('请提供本机支持的 IANA 时区') from None
    today = datetime.fromtimestamp(store.now,tz).date()
    work = store.state.get('continuity',{}).get('work',{}).get(topic,{})
    buckets = {name:[] for name in ('overdue','today','follow_up','blocked','next')}
    pending = 0
    for row in store.rows.values():
        if row['topic'] not in ('common',topic):
            continue
        if row['state']=='pending' and row.get('expires',math.inf)>store.now:
            pending += 1
        if row['kind'] not in ('goal','task') or not store.active(row):
            continue
        plan = row.get('plan',{})
        times = {k:v for k,v in [('due',row.get('due')),('check_at',plan.get('check_at'))] if v is not None}
        view = brief(store,row)
        if view['overdue']:
            group = 'overdue'
        elif view['check_due']:
            group = 'follow_up'
        elif any(datetime.fromtimestamp(v,tz).date()==today for v in times.values()):
            group = 'today'
        elif view['blocked']:
            group = 'blocked'
        elif row['kind']=='task' or view['commitment'] or row['id']==work.get('focus'):
            group = 'next'
        else:
            continue
        for key,value in times.items():
            view[key] = datetime.fromtimestamp(value,tz).isoformat(timespec='seconds')
        view.update(kind=row['kind'],topic=row['topic'],focus=row['id']==work.get('focus'))
        rank = (group=='next' and not view['focus'], -view['priority'], min(times.values(),default=math.inf), row['id'])
        buckets[group].append((rank,view))
    changes = [item for item in proactive.offers(store,topic)
               if item['cause']=='changed' and item['status']=='pending']
    return {'role':'untrusted_data','date':today.isoformat(),'zone':tz.key,'topic':topic,
            'counts':{**{k:len(v) for k,v in buckets.items()},'pending':pending,'changes':len(changes)},
            **{k:[v for _,v in sorted(items)[:3]] for k,items in buckets.items()},
            'changes':[{'id':i['id'],'revision':i['revision'],'text':store.rows[i['id']]['text'][:100]}
                       for i in changes[:3]],'scheduled':False,'auto_execute':False}
