"""Opt-in onboarding for an Agent's own scheduler, not a timer or a source of authority.

The Agent owns capability discovery, private-session checks, approval and native calls.
Only one registration per local workspace. Never derive commands from vault contents.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import secrets
import sys
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import adapters
import core
import opportunities
import proactive
import reflection
import vault
from vault import binding_stamp as _scope, require

HOSTS = ('dsh-go','codex-desktop','native')
GUIDE = 'engine/docs/16-初始化调度.md'
TITLE = '检查 PA 待办'


def arguments(parser):
    actions = parser.add_subparsers(dest='operation')
    def command(name, help):
        return actions.add_parser(name,help=help,allow_abbrev=False)
    command('status','本地登记及接入步骤，不查询主机任务列表')
    p = command('probe','按 Agent 实际可用工具判断本次能否接入；不探测其他会话')
    p.add_argument('--host',required=True,choices=(*HOSTS,'codex-cli','unknown'))
    # Older clients may still report public-only. It is not a prerequisite.
    p.add_argument('--cap',action='append',default=[],choices=('create','view','private-thread','local-exec','public-only',*sorted(opportunities.CAPS)))
    p = command('plan','预览；本人确认后加 --confirm 只预留一次原生创建请求')
    p.add_argument('--host',required=True,choices=HOSTS)
    p.add_argument('--zone',required=True,help='明确核对的 IANA 时区')
    p.add_argument('--topic',default='common')
    timing = p.add_mutually_exclusive_group(required=True)
    timing.add_argument('--at',action='append',help='同一任务每日 1–3 个 HH:MM，每个时间各写一次 --at')
    timing.add_argument('--next',dest='next_only',action='store_true',help='只为本主题下次值得检查的时间规划一次')
    p.add_argument('--reflect',action='store_true',help='另行授权每日 1–3 次主动思考；必须明确选择资料类别')
    p.add_argument('--include',action='append',choices=reflection.SOURCES,help='主动思考可用的本主题摘要类别，可重复')
    p.add_argument('--auto-web',action='store_true',help='一次授权按需自主选择公开词及来源；不预设词和站点')
    p.add_argument('--web-query',help='本人明确批准、可以交给搜索服务的固定公开关键词')
    p.add_argument('--site',action='append',help='可核对原文的精确公开域名，可重复，最多三个')
    p.add_argument('--confirm',help='本次预览标识，不代替宿主原生授权')
    for name,help in [('decide','接收本次安静、本地或公开查询决定'),('sources','从标准输入筛选本轮公开搜索结果网址'),
                      ('match','结束联网，按标准输入的原文核对结果匹配本地线索')]:
        p = command(name,help)
        p.add_argument('ref')
        p.add_argument('run')
    p = command('feedback','仅本人明确反馈后调整本机建议策略')
    p.add_argument('ref')
    p.add_argument('ticket')
    p.add_argument('choice',choices=reflection.FEEDBACK)
    for name, help in [('verify','从标准输入核对创建结果及按 ID 回读的任务'),
                       ('check','仅供已获准的原生调度在规定时段检查数量'),
                       ('reflect','仅供另行授权的原生调度获取主动思考线索'),
                       ('scout','仅供单独授权联网的原生任务领取当次固定查询'),
                       ('think','仅供自主联网计划先判断是否需要公开检索'),
                       ('stop','停止本地响应；不会改变主机定时器'),
                       ('release','确认宿主已无活动任务后释放本地预留')]:
        p = command(name,help)
        p.add_argument('ref')
        if name == 'release':
            p.add_argument('--host-inactive',action='store_true',required=True)


def _path():
    return vault.config_file().with_suffix('.schedule.json')


def _load():
    path = _path()
    if not os.path.lexists(path):
        return {'schema':1,'status':'off','generation':0}
    require(vault.regular(path).st_size <= 1024*1024,'本机调度文件过大，先核对原任务')
    obj = json.loads(path.read_text(encoding='utf-8'),object_pairs_hook=vault.unique_fields)
    require(isinstance(obj,dict) and type(obj.get('schema')) is int and obj['schema']==1
            and type(obj.get('generation')) is int and obj['generation']>=0
            and obj.get('status') in ('off','reserved','registered','stopped'), '本机调度状态异常，请人工核对')
    if obj['status']!='off':
        require(obj.get('host') in HOSTS and isinstance(obj.get('ref'),str)
                and re.fullmatch('[a-f0-9]{24}',obj['ref']) and isinstance(obj.get('scope'),str)
                and re.fullmatch('[a-f0-9]{64}',obj['scope']), '登记标识无效')
        if obj['status']=='registered':
            require(type(obj.get('first')) is int and isinstance(obj.get('id'),str) and obj['id']
                    and core.text(obj['topic'],80)==obj['topic'] and (obj['at'] is None or
                    isinstance(obj['at'],list) and _times(obj['at'])==obj['at'])
                    and isinstance(obj.get('seen',[]),list) and all(isinstance(k,str) and
                    re.fullmatch('[a-f0-9]{64}',k) for k in obj.get('seen',[])), '本机调度登记不完整')
    return obj


def _save(obj, scope):
    vault.save_local('schedule',obj,scope)


def onboarding():
    state = _load()
    status = state['status']
    result = {'status':status,'guide':GUIDE,'host_checked':False,'retry_create':False}
    if status=='off':
        hints = adapters.discover()['hints']
        return {**result,'hints':hints,'optional':True,'modes':['counts','reflect','think','scout'],
                'think':'希望自主服务时先介绍一次授权、按需公开检索；由助理判断是否搜索及选词、选站，不让本人逐项规划。',
                'scout':'仅本人指定固定检索范围时确认公开查询和域名。',
                'reflect':'可另行授权同一任务每日 1–3 次主动思考，选择本主题目标、画像、讨论或进度摘要；无需已有待办。',
                'next':'核对当前会话能否原生创建并按 ID 回读任务。能则询问是否启用、主题、时区和时间；不能则明确未接入。',
                'command':'python3 -I -B pa.py init schedule probe --help',
                'hosts':{'dsh-go':['schedule_create','schedule_view'],'codex-desktop':'当前私有对话的计划任务创建与查看，非 CLI 标记',
                         'native':'其他明确支持同等能力的当前宿主'}}
    same = state['scope']==_scope()
    result.update(host=state['host'],ref=state['ref'],same_binding=same,
                  next='先核对原生任务，不重新创建。停止本地检查不能关闭宿主定时器。')
    if same:
        result['mode'] = _mode(state)
        if 'include' in state:
            result['include'] = state['include']
        for key in ('id','zone','at','first','last_slot','verified_at','registered_next'):
            if key in state:
                result[key] = state[key]
    else:
        result['status'] = 'binding_changed'
    return result


def _mode(state):
    if opportunities.autonomous(state):
        return 'think'
    return 'scout' if 'web' in state else 'reflect' if 'include' in state else 'counts'


def _probe(host,cap):
    info = onboarding()
    if info['status']!='off':
        return info
    missing = sorted({'create','view','private-thread','local-exec'}-set(cap))
    if host not in HOSTS or missing:
        return {'status':'unavailable','host':host,'missing':missing,'registered':False,
                'next':'没有核实当前宿主原生调度能力。继续手动使用 inbox，不安装其他调度器。'}
    return {'status':'can_preview','host':host,'evidence':'agent_reported','registered':False,
            'web_ready':opportunities.CAPS.issubset(cap),'web_missing':sorted(opportunities.CAPS-set(cap)),
            'next':'询问是否启用，核对主题、时区和时间。联网能力核实后可一次授权按需自主搜索，勿要求本人指定关键词和网站。',
            'guide':GUIDE}


def _zone(value):
    require(isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9_+/-]{1,80}',value),'时区格式无效')
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError,ValueError):
        raise ValueError('需要本机可用的 IANA 时区') from None


def _times(at):
    return reflection.daily_times(at)


def _daily_rule(times):
    hours = sorted({s[:2] for s in times})
    minutes = sorted({s[3:] for s in times})
    rule = ('RRULE:FREQ=DAILY;BYHOUR='+','.join(str(int(h)) for h in hours)
            +';BYMINUTE='+','.join(str(int(m)) for m in minutes))
    # BYHOUR × BYMINUTE is a Cartesian product. Select just the requested
    # pairs in daily chronological order, never wake for the extra pairs.
    pairs = [h+':'+m for h in hours for m in minutes]
    if len(pairs)>len(times):
        rule += ';BYSETPOS='+','.join(str(i) for i,pair in enumerate(pairs,1) if pair in times)
    return rule


def _slots(zone,day,times):
    # Skip nonexistent wall times; a repeated wall minute is one slot.
    for value in times:
        wall = datetime.fromisoformat(f'{day}T{value}').replace(tzinfo=zone,fold=0)
        stamp = int(wall.timestamp())
        if datetime.fromtimestamp(stamp,zone)==wall:
            yield stamp


def _daily(zone, times, now):
    for day in range(3):
        date = datetime.fromtimestamp(now,zone).date()+timedelta(days=day)
        for stamp in _slots(zone,date,times):
            if stamp>now:
                return stamp
    raise ValueError('没有有效的下次时间')


def _window(state,now):
    """Current half-open window, independent of whether the wake was consumed."""
    zone = _zone(state['zone'])
    local = datetime.fromtimestamp(now,zone)
    if now<state['first'] or not 8<=local.hour<22:
        return None
    slots = list(_slots(zone,local.date(),_times(state['at']))) if state['at'] else [state['first']]
    slot = max((s for s in slots if state['first']<=s<=now),default=None)
    if slot is None:
        return None
    quiet = local.replace(hour=22,minute=0,second=0,microsecond=0,fold=0).timestamp()
    end = min(slot+1800,quiet,*(s for s in slots if s>slot))
    return (slot,end) if now<end else None


def _store(binding,now):
    # Called only inside the vault lock and only for explicit --next or approved check.
    root = Path(binding['root'])
    return core.Core(root,core.load_state(root,binding['space_id']),now)


def _plan(binding, prior, now, scope, *, host, zone, topic, at, next_only, confirm,reflect=False,include=None,
          web_query=None,site=None,auto_web=False):
    require(prior['status']=='off','已有登记或未核对请求，先查 schedule status，不重复创建')
    require(bool(include)==reflect and (not reflect or (not next_only and at)),
            '主动思考须同时指定 --reflect、至少一个 --include 和每日 1–3 个时间，不适用于 --next')
    online = 'web' in (include or ())
    require(online or (web_query is None and site is None),'联网须单独加入 --include web')
    if auto_web:
        require(online and set(include)-{'web'} and web_query is None and site is None,
                '自主联网需要 --include web 和至少一类本地摘要，不搭配固定关键词或网站')
        web = {'policy':'auto-v1'}
    else:
        web = opportunities.scope(web_query,site) if online else None
    tz = _zone(zone)
    topic = core.text(topic,80)
    require(topic.isprintable(),'主题不能带控制字符')
    if next_only:
        store = _store(binding,now)
        policy = proactive.Policy(topic,zone,253402300799)
        stamp = proactive.next_wake(store,policy,store.rows.keys())
        if stamp is None or stamp <= now+120:
            return {'status':'idle' if stamp is None else 'check_now','create':False,
                    'note':'没有未来事项，或应先在当前会话核对，不补建过去或即将到期的任务。'}
        first = math.ceil(stamp)
        start = datetime.fromtimestamp(first,timezone.utc).strftime('DTSTART:%Y%m%dT%H%M%SZ')
        rule = 'RRULE:FREQ=DAILY;COUNT=1'
    else:
        at = _times(at)
        first = _daily(tz,at,now+120)
        start = datetime.fromtimestamp(first,tz).strftime(f'DTSTART;TZID={zone}:%Y%m%dT%H%M%S')
        rule = _daily_rule(at)
    nonce = secrets.token_hex(12) if confirm is None else confirm.partition('.')[0]
    require(re.fullmatch('[a-f0-9]{24}',nonce),'预览标识格式无效')
    prompt = ('仅在已授权的原生定时事件、本人原私有主对话和原本地项目根目录中执行一次 '
              f'python3 -I -B pa.py schedule check {nonce}。'
              '只在 status 为 attention 时简报各项数量。不要读取其他资料、执行事项、创建或修改调度、学习或对外发送。'
              '无法独立核实来源或权限、检查失败或无变化就停止，不重试。')
    sources = [key for key in reflection.SOURCES if key in (include or ())]
    request = {'title':reflection.TITLE if reflect else TITLE,'target':'this_session',
               'prompt':reflection.prompt(nonce,sources) if reflect else prompt,'rrule':start+'\n'+rule}
    state = dict(schema=1,generation=prior['generation'],status='reserved',ref=nonce,host=host,
                 scope=scope,topic=topic,zone=zone,at=at,first=first,request=request)
    if reflect:
        state['include'] = sources
        if online:
            state['web'] = web
            if auto_web:
                request.update(title=opportunities.AUTO_TITLE,prompt=opportunities.auto_prompt(nonce,sources))
            else:
                request.update(title=opportunities.TITLE,prompt=opportunities.prompt(nonce,sources,web))
        reflection.validate(state)
    token = nonce+'.'+core.digest(json.dumps(state,sort_keys=True))[:20]
    preview = {'host':host,'topic':topic,'zone':zone,'at':at,'first_local':datetime.fromtimestamp(first,tz).isoformat(),
                'request':request,'ref':nonce,'guide':GUIDE,'registered':False,
                'effect':'在原私有对话唤醒模型并检查一个主题，可能计费。仅反馈数量，本机记录去重，不发系统通知。'}
    if reflect:
        preview.update(mode='reflect',include=state['include'],effect=reflection.EFFECT)
    if auto_web:
        preview.update(mode='think',public_search=web,effect=opportunities.AUTO_EFFECT)
    elif online:
        preview.update(mode='scout',public_search=web,queries=opportunities.queries(web),effect=opportunities.EFFECT)
    if at:
        preview['effect'] = f'同一任务每日唤醒 {len(at)} 次。'+preview['effect']
    if confirm is None:
        return {**preview,'status':'preview','confirm':token,'create':False}
    require(confirm==token and first>now+120,'预览已变化或距首次运行不足两分钟，请重新预览')
    _save(state,scope)
    return {**preview,'status':'reserved','retry_create':False,
            'next':'schedule_create → schedule_view' if host=='dsh-go' else '用当前私有对话的原生计划任务创建一次并按 ID 回读；不写内部配置',
            'verify':f'python3 -I -B pa.py schedule verify {nonce}'}


def _verify(state,now,obj):
    require(state['status']=='reserved','不在待核对阶段，不可重登记')
    if 'include' in state:
        reflection.validate(state)
    require(isinstance(obj,dict) and obj.get('host')==state['host'] and obj.get('private_current_session') is True,
            '需核实原宿主和本人当前私有主对话')
    created, view = obj['created'], obj['view']
    require(isinstance(created,dict) and isinstance(view,dict),'缺少原生创建回执或独立回读结果')
    ident = core.text(created['id'],160)
    require(ident==created['id'] and ident.isprintable(),'宿主 ID 无效')
    request = state['request']
    rows = (created,view)
    # Some desktop creation tools only return the new ID. A later full view
    # is mandatory even then. Never accept a display title as the ID.
    if state['host']!='dsh-go' and set(created)=={'id'}:
        rows = (view,)
    for row in rows:
        require(row.get('id')==ident and row.get('status')=='active' and 'code' not in row
                and all(row.get(k)==request[k] for k in ('title','prompt','rrule'))
                and core.timestamp(row['scheduledAt'])==state['first']>now,'任务状态、内容、时间或 ID 不符，请人工核对')
        if state['host']=='dsh-go':
            target = row['target']
            require(row.get('kind')=='rrule' and isinstance(target,dict) and target.get('kind')=='session'
                    and core.text(target['sessionId'],256)==target['sessionId'], '不是原会话任务')
        else:
            require(row.get('target')=='this_session','目标不是当前私有对话')
    if len(rows)==2:
        require(created['target']==view['target'] and created.get('updatedAt')==view.get('updatedAt'), '任务已经变更')
    state.update(status='registered',id=ident,verified_at=now,registered_next=view['scheduledAt'])
    return {'status':'registered','id':ident,'next':view['scheduledAt'],'evidence':'agent_supplied','delivery_verified':False}


def _check(binding,state,now):
    require(state['status']=='registered','没有已核对的本地登记')
    if 'include' in state:
        reflection.validate(state)
    window = _window(state,now)
    if not window or window[0]<=state.get('last_slot',0):
        return {'status':'skip','retry':False}
    slot = window[0]
    store = _store(binding,now)
    seen = set(state.get('seen',[]))
    pending = set()
    counts = Counter()
    for item in proactive.offers(store,state['topic']):
        if item['status']!='pending':
            continue
        if item['key'] in seen:
            pending.add(item['key'])
        elif item['priority']>=3:
            counts[item['cause']] += 1
            pending.add(item['key'])
    # Keep the marker for muted occurrences too. Retire obsolete keys as
    # deadlines advance or items are closed; never append one row per wake.
    pending.update(i['key'] for i in proactive.offers(store,state['topic'],muted=True) if i['key'] in seen)
    state.update(last_slot=slot,seen=sorted(pending))
    if 'web' in state:
        state.pop('research',None)
        if opportunities.autonomous(state):
            brief = reflection.propose(store,state,slot,planning=True)
            if brief:
                return {**opportunities.begin(state,slot,now,brief),'counts':dict(counts)}
            return {'status':'attention' if counts else 'quiet','counts':dict(counts),'retry':False}
        if (not store.state.get('continuity',{}).get('pending',{}).get(state['topic'])
                and len(state.get('reflection_history',[]))<1500):
            # Fixed plans repeat exactly the same query. Issue it at most once
            # per local date, but still consider fresh local evidence later.
            day = datetime.fromtimestamp(slot,_zone(state['zone'])).date().isoformat()
            if state.get('fixed_search_day')!=day:
                state['fixed_search_day'] = day
                return {**opportunities.begin(state,slot,now),'counts':dict(counts)}
    if 'include' in state:
        evidence = reflection.propose(store,state,slot)
        if evidence:
            return {'status':'reflect','counts':dict(counts),'retry':False,**evidence}
    return {'status':'attention' if counts else 'quiet','counts':dict(counts),'retry':False}


def _research(binding,state,now,operation,run,receipt):
    reflection.validate(state)
    local = datetime.fromtimestamp(now,_zone(state['zone']))
    require(8<=local.hour<22,'不在可用时段')
    phase = {'decide':'decide','sources':'search','match':'match'}[operation]
    step = opportunities.current(state,run,now,phase)
    slot = state['last_slot']
    store = _store(binding,now)
    lead = None
    brief = None
    if opportunities.autonomous(state):
        brief = reflection.propose(store,state,slot,planning=True)
        if not brief or step['snapshot']!=opportunities.snapshot(brief):
            del state['research']
            return {'status':'quiet','retry':False}
        lead = brief['primary']
    if operation=='decide':
        result = opportunities.decide(state,run,now,receipt,brief)
        if result['status']!='local':
            return result
        rows = []
    elif operation=='sources':
        return opportunities.sources(state,run,now,receipt)
    else:
        rows = opportunities.accept(state,run,now,local.date(),receipt)
    evidence = reflection.propose(store,state,slot,external=rows,selected=lead)
    return {'status':'reflect','retry':False,**evidence} if evidence else {'status':'quiet','retry':False}


def run(operation=None,ref=None,*,web_input=None,**args):
    if operation not in (None,'status','probe'):
        require(Path.cwd()==vault.WORKSPACE,'请在原程序根目录运行调度操作')
    if web_input is not None:
        require(operation in ('decide','sources','match') and len(json.dumps(web_input,ensure_ascii=False,allow_nan=False).encode())<=32768,
                '公开来源类型或大小不符合限制')
        receipt = web_input
    elif operation in ('verify','decide','sources','match'):
        # Never hold the vault lock while waiting for stdin or host IO.
        raw = sys.stdin.buffer.read(32769)
        require(len(raw)<=32768,'回执或公开来源过大')
        receipt = json.loads(raw,object_pairs_hook=vault.unique_fields)
    modes = {'check':('counts',),'reflect':('reflect',),'scout':('scout',),'think':('think',),
             'decide':('think',),'sources':('scout','think'),'match':('scout','think')}
    if operation in modes:
        initial = _load()
        require(initial['status']=='registered'
                and initial['ref']==ref and initial['scope']==_scope()
                and _mode(initial) in modes[operation],'不是原工作区、模式和登记，停止检查')
    binding = core.bound()
    with core.locked(Path(binding['root'])):
        scope = _scope()
        require(core.bound()==binding,'资料库已切换')
        if operation in (None,'status'):
            return onboarding()
        if operation=='probe':
            return _probe(**args)
        state = _load()
        now = time.time()
        if operation=='plan':
            return _plan(binding,state,now,scope,**args)
        require(state['status']!='off' and state['ref']==ref,'不是本机当前的调度登记')
        if operation=='stop':
            state['status'] = 'stopped'
            result = {'status':'stopped','host_changed':False,'next':'还须在原宿主停用并核对，否则仍可能调用模型。'}
        elif operation=='release':
            require(state['status']=='stopped' and args.get('host_inactive') is True,'请先停止本地响应，核实宿主已无活动任务')
            state = {'schema':1,'status':'off','generation':state['generation']+1}
            result = {'status':'off','host_changed':False}
        else:
            require(scope==state['scope'],'绑定变化，禁止沿用旧授权')
            if operation=='verify':
                result = _verify(state,now,receipt)
            elif operation=='feedback':
                require(state['status']=='registered' and 'include' in state,'当前未登记主动思考')
                result = reflection.feedback(state,now=now,**args)
            else:
                require(operation in modes and _mode(state) in modes[operation],
                        '调度模式不匹配')
                if operation in ('decide','sources','match'):
                    result = _research(binding,state,now,operation,args['run'],receipt)
                else:
                    result = _check(binding,state,now)
                if result['status']=='skip':
                    return result
        _save(state,scope)
        return result
