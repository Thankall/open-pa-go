"""Explicit feedback only. A skill is advisory text, never installed or executed."""
import json
import re

from recall import norm
from vault import require


OUTCOMES = ('trial-pass', 'trial-fail', 'useful', 'miss')


def _hash(*parts):
    from core import digest
    return digest(json.dumps(parts, ensure_ascii=False, separators=(',',':')))


def _fresh(version):
    return {'version':version, 'counts':dict.fromkeys(OUTCOMES,0), 'streak':0, 'passed':False}


def validate(state):
    groups = state.get('corrections', {})
    require(isinstance(groups,dict), '反馈索引无效')
    for key, evidence in groups.items():
        require(re.fullmatch('[0-9a-f]{64}',key) and isinstance(evidence,list) and 1 <= len(evidence) <= 2
                and all(isinstance(e,str) and e in state['events'] for e in evidence)
                and len(set(evidence)) == len(evidence), '纠正来源缺失或重复')
    for row in state['records'].values():
        if 'practice' not in row:
            continue
        p = row['practice']
        require(row['kind']=='skill' and isinstance(p,dict) and type(p.get('version')) is int
                and p['version'] > 0 and type(p.get('streak')) is int and 0 <= p['streak'] <= 2
                and type(p.get('passed')) is bool and isinstance(p.get('counts'),dict)
                and set(p['counts']) == set(OUTCOMES) and all(type(v) is int and v >= 0 for v in p['counts'].values()),
                '技能评估数据无效')
        if 'group' in p:
            require(len(groups.get(p['group'], [])) == 2, '技能缺少独立反馈')
        if p['passed']:
            require(p['counts']['trial-pass'] and p.get('trial') in state['events']
                    and p.get('tested') == _hash(row['id'],p['version'],row['text']), '缺少当前版本试用依据')
        if row['state']=='active':
            require(p['streak'] < 2, '已暂停的建议不能召回')
            if 'group' in p or p['version'] > 1 or 'trial' in p:
                require(p['passed'], '建议未通过试用')


def correction(store, value, event, topic='common'):
    """Group identical, explicitly authorized corrections. Store no first-occurrence text."""
    from core import text
    topic, value = text(topic,80), text(value,500)
    key = _hash('correction',topic,text(event,160))
    if key in store.state['events']:
        return {'duplicate':True}
    group = _hash('practice',topic,norm(value))
    evidence = store.state.setdefault('corrections',{}).setdefault(group,[])
    store.state['events'][key] = store.now
    store.dirty = True
    if len(evidence) == 2:
        return {'status':'already_considered'}
    evidence.append(key)
    if len(evidence) < 2:
        return {'status':'observed','observations':1}
    if any(r['kind']=='skill' and r['topic']==topic and norm(r['text'])==norm(value)
           for r in store.rows.values()):
        return {'status':'already_considered'}
    row = store.add('skill',value,topic=topic,source='feedback:proposal')
    row['practice'] = {**_fresh(1),'group':group}
    return {'status':'pending', 'id':row['id'], 'revision':row['revision'], 'observations':2}


def revise(store, row, value, versions):
    from core import text
    require(row['state'] != 'cancelled', '已拒绝的技能不再改写')
    changes = dict(text=text(value),versions=versions,state='pending')
    prior = row.get('practice',_fresh(1))
    fresh = _fresh(prior['version']+1)
    if 'group' in prior:
        fresh['group'] = prior['group']
    # A rollback is a new draft too; no previous permission or trial transfers.
    changes.update(practice=fresh, assessments=(row.get('assessments',[]) + [prior])[-20:])
    return store.mark(row,**changes)


def assess(store, ident, revision, outcome, event):
    from core import text
    key = _hash('assessment',ident,text(event,160))
    if key in store.state['events']:
        return {'duplicate':True}
    row = store.row(ident,revision)
    require(row['kind']=='skill' and row.get('expires',float('inf')) > store.now and outcome in OUTCOMES,
            '只能评价有效技能')
    trial = outcome.startswith('trial-')
    require(row['state'] == ('pending' if trial else 'active'), '试用限待审版，使用反馈限已批准版')
    p = row.get('practice',_fresh(1)).copy()
    p['counts'] = p['counts'].copy()
    p['counts'][outcome] += 1
    if trial:
        p.update(passed=outcome=='trial-pass',trial=key,streak=0,tested=_hash(ident,p['version'],row['text']))
    else:
        p['streak'] = p['streak'] + 1 if outcome=='miss' else 0
    pause = p['streak'] >= 2
    if pause:
        p['passed'] = False
    store.state['events'][key] = store.now
    store.mark(row,practice=p,state='pending' if pause else row['state'])
    return {'id':ident,'revision':row['revision'],'state':row['state'],'paused':pause,'counts':p['counts'].copy()}


def approval(row):
    if 'practice' in row:
        require(row['practice']['passed'], '请先用合成案例试用当前草案，再单独批准')


def report(store, ident):
    row = store.row(ident)
    require(row['kind']=='skill','请选择技能记录')
    p = row.get('practice',_fresh(1))
    return {'id':ident,'state':row['state'],'revision':row['revision'],'version':p['version'],
            'counts':p['counts'].copy(),'passed':p['passed'],'executable':False,
            'evidence':list(store.state.get('corrections',{}).get(p.get('group'),[])),
            'previous':[{'version':old['version'],'counts':old['counts']} for old in row.get('assessments',[])]}
