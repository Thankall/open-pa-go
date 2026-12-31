"""CLI and least-privilege MCP bindings over the same core."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import continuity
import core
import learning
import planning
import proactive
import recall
import vault
from vault import require


def tool_specs(writable=False, *, only_topic=None):
    def spec(name, description, properties, required):
        return {'name':'pa_' + name, 'description':description,
                'inputSchema':{'type':'object','properties':properties,'required':required,
                               'additionalProperties':False}}
    string = {'type':'string', 'minLength':1, 'maxLength':4000}
    topic = {'topic':dict(string, maxLength=80)}
    if only_topic is not None:
        require(not writable,'限定主题连接不能开放写入')
        topic['topic']['enum'] = [core.text(only_topic,80)]
    query = {**topic,'query':string}
    kinds = ['memory','profile','knowledge','goal','task','lesson','skill']
    tools = [spec('context','召回少量相关资料；resume=true 另取身份与工作状态。仅供参考。',
                  {**query, 'resume':{'type':'boolean'}, 'expand':{'type':'array','maxItems':4,
                   'items':{'type':'string','minLength':1,'maxLength':64}}},['query']),
             spec('search','在已绑定的私有空间检索指定类别的有效记录。',
                  {**query,'kind':{'type':'string','enum':kinds}},['query']),
             spec('review','只读复盘。agenda=true 查看事务；inbox=true 查看待提醒；zone 指定当日简报的 IANA 时区。三选一。',
                  {**topic,'agenda':{'type':'boolean'},'inbox':{'type':'boolean'},'zone':dict(string,maxLength=80)},[])]
    if writable:
        tools.append(spec('propose','仅在用户明确委托时添加待审候选，不自动生效。',
                          {**topic,'kind':{'type':'string','enum':['memory','knowledge','goal','task','lesson','skill']},
                           'text':string},['kind','text']))
    return tools


def topic_view(store, topic):
    """Read projection only. Never save a filtered view over the real vault."""
    state = store.state
    section = state.get('continuity',{})
    def selected(mapping):
        return {topic:mapping[topic]} if topic in mapping else {}
    projected = {
        'schema':state['schema'],'space_id':state['space_id'],'events':{},
        'records':{k:r for k,r in store.rows.items() if r['topic']==topic},
        'pins':selected(state.get('pins',{})),
        'continuity':{'work':selected(section.get('work',{}))},
        'receipts':state.get('receipts',{}),
    }
    return core.Core(store.root,projected,store.now)


def mcp_call(specs, binding, name, args):
    schema = next((t['inputSchema'] for t in specs if t['name'] == name), None)
    require(schema and isinstance(args, dict) and set(schema['required']) <= args.keys() <= schema['properties'].keys(),
            '未知工具或不合法的参数')
    for k,v in args.items():
        field = schema['properties'][k]
        if field['type'] == 'boolean':
            require(type(v) is bool, '类型错误')
            continue
        if field['type'] == 'array':
            require(isinstance(v, list) and len(v) <= field['maxItems'], '扩展词过多')
            for item in v:
                core.text(item, 64)
            continue
        core.text(v,field.get('maxLength',80))
        require('enum' not in field or v in field['enum'], '类型错误')
    restriction = schema['properties']['topic'].get('enum')
    if restriction:
        require(name in ('pa_context','pa_search','pa_review'),'限定主题连接只读')
        args = {**args,'topic':restriction[0]}
    if name == 'pa_review':
        require(sum((args.get('agenda',False),args.get('inbox',False),'zone' in args))<=1,'请只选择一种视图')
    with core.transaction(expected=binding) as original:
        store = topic_view(original,args['topic']) if restriction else original
        if name == 'pa_context':
            topic = args.get('topic', 'common')
            result = store.context(args['query'], topic, args.get('expand', []),legacy=False)
            if args.get('resume'):
                result['continuity'] = continuity.resume(store, topic)
                if restriction:
                    result['continuity'].update(identity=None,needs_check=None,scope='topic_only')
            return result
        if name == 'pa_search':
            rows = store.search(limit=5, **args)
            fields = {'id','kind','topic','text','revision','state','key','category','facet','updated',
                      'importance','expires','due','parent','related','source'}
            if not restriction:
                fields.update(('plan','created','observations','evidence'))
            return {'role':'untrusted_data','items':[{k:v for k,v in r.items() if k in fields} for r in rows]}
        if name == 'pa_review':
            topic = args.get('topic','common')
            if 'zone' in args:
                return planning.briefing(store,args['zone'],topic)
            if args.get('inbox'):
                items = proactive.inbox(store,topic,details=True)['items']
                return {'role':'untrusted_data','topic':topic,'items':[{k:i[k] for k in
                        ('id','revision','title','cause','status','priority')} for i in items[:10]],
                        'more':len(items)>10,'scheduled':False,'can_send':False}
            if args.get('agenda'):
                return planning.agenda(store,topic)
            result = store.review(topic)
            if restriction:
                result.pop('pending')
                result['scope'] = 'topic_only'
            return result
        require(name == 'pa_propose', '未知工具')
        row = store.add(args['kind'], args['text'], topic=args.get('topic','common'), candidate=True, source='mcp')
        return {'id':row['id'], 'state':row['state']}


def parser(selected=None):
    cli = argparse.ArgumentParser(prog='pa', description='open-pa-go · 本地个人助理内核')
    cli.add_argument('--version',action='version',version='open-pa-go 1.0.0-dev')
    subs = cli.add_subparsers(dest='cmd', required=True)
    for name,hint in [('init','初始化/绑定外置库'),('sync','预览或保存到私有 GitHub 库'),
                       ('pull','预览或快进更新'),('doctor','查看宿主环境与可用能力')]:
        subs.add_parser(name, help=hint)
    if selected is None:
        import native_schedule
        native_schedule.arguments(subs.add_parser('schedule',help='配置当前宿主的原生定时检查、核对回执或停止本地检查',allow_abbrev=False))
        p = subs.add_parser('continuity',help='检查或配置本机身份恢复；不自动安装宿主插件',allow_abbrev=False)
        choice = p.add_mutually_exclusive_group()
        choice.add_argument('--mode',choices=('rules','dsh','hook','off'))
        choice.add_argument('--export',action='store_true',help='私有终端：输出本机嵌入参数，勿复制到聊天')
        choice.add_argument('--probe',action='store_true',help='按宿主核实的能力建议恢复方式，不安装')
        p.add_argument('--cap',action='append',choices=('private-owner','human-source','pre-model','compaction',
                                                       'data-only','dsh-embed','local-hook','workspace-rules'))
        p.add_argument('--topic')
        p.add_argument('--confirm',help='确认本次本机设置预览，不是宿主授权')
    for cmd in ('install','uninstall'):
        p = subs.add_parser(cmd,help='工作区适配：默认只预览')
        p.add_argument('host')
        p.add_argument('--apply', action='store_true')
    p = subs.add_parser('connect',help='识别宿主线索，预览私有客户端接入配置，不修改配置')
    p.add_argument('host',nargs='?',default='auto')
    p.add_argument('--only-topic',help='生成只返回一个主题的只读 MCP 配置')
    access = subs.add_parser('mcp',help='stdio MCP；默认只读').add_mutually_exclusive_group()
    access.add_argument('--allow-proposals',action='store_true')
    access.add_argument('--only-topic',help='只返回此主题，不含其他主题、身份设定、旧笔记和待审正文')
    subs.add_parser('verify',help='只读核验离线资料快照，不查绑定、不恢复').add_argument('source',type=Path)
    p = subs.add_parser('migrate',help='将明确指定的旧版笔记和资料复制到新库，不切换绑定')
    p.add_argument('source',type=Path)
    p.add_argument('destination',type=Path)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--preview',action='store_true')
    mode.add_argument('--confirm')
    for cmd in ('backup','restore'):
        p = subs.add_parser(cmd,help='复制到全新私有目录，不打包、不改绑定')
        if cmd=='restore':
            p.add_argument('source',type=Path)
        p.add_argument('destination',type=Path)
    def scoped(p):
        p.add_argument('--topic',default='common',help='当前主题；查询包含公共主题 common')
        return p
    scoped(subs.add_parser('resume', help='只读重建身份、偏好、工作状态和未核对回合'))
    p = subs.add_parser('recover',help='按本机许可只读恢复精简身份，不消费提醒',allow_abbrev=False)
    p.add_argument('--rebuild',action='store_true',help='首次或压缩后附带偏好、重要记忆和任务线索')
    p.add_argument('--hook',help=argparse.SUPPRESS)
    scoped(subs.add_parser('health',help='只读查看记录库用量、待查数量与交互式降级原因'))
    p = scoped(subs.add_parser('show',help='显式核对一条同主题记录的当前全文与来源，不查聊天归档'))
    p.add_argument('ident')
    p.add_argument('--revision',type=int,help='可选：只在版本与预期相符时返回')
    subs.add_parser('topics',help='本人主动查找可继续的主题，只列名称和统计，不切换').add_argument(
        '--offset',type=int,default=0,help='跳过前 N 项，每页 20 项')
    p = scoped(subs.add_parser('pin',help='置顶当前主题内已确认的记忆、画像或知识，恢复时读取最新值'))
    p.add_argument('ident')
    p.add_argument('--revision',type=int,required=True,help='记录当前版本')
    p.add_argument('--board-revision',type=int,required=True,help='resume 返回的 board_revision')
    p.add_argument('--remove',action='store_true',help='取消置顶，保留原记录')
    scoped(subs.add_parser('reconcile', help='人工核对后消除中断标记，不重试操作')).add_argument('key')
    for name, fields in [('identity', continuity.IDENTITY), ('checkpoint', continuity.WORK)]:
        p = subs.add_parser(name, help='增量更新身份' if name == 'identity' else '增量更新工作快照')
        p.add_argument('--revision', required=True, type=int, help='resume 返回的当前版本；首次为 0')
        p.add_argument('--reset', action='store_true', help='先清空已有字段，再应用本次更新')
        if name == 'checkpoint':
            scoped(p).add_argument('--focus', help='同主题进行中的目标或任务 ID')
        for field, limit in fields.items():
            p.add_argument('--' + field.replace('_', '-'), help=f'单行摘要，最多 {limit} 字；空串清除此项')
    p = scoped(subs.add_parser('context',help='只读召回，不消耗意图次数'))
    p.add_argument('--query',required=True)
    p.add_argument('--expand', action='append', default=[], help='宿主提供的补充短语，最多四个')
    p.add_argument('--structured-only',action='store_true',help='只查结构化记录，不读旧笔记正文')
    scoped(subs.add_parser('organize',help='只读检查本主题的冲突、重复与过期项'))
    scoped(subs.add_parser('shelf',help='只列本主题搁置记录的元数据')).add_argument('--offset',type=int,default=0)
    for action,desc in [('shelve','将指定记忆移出模型召回和待审列表，保留库内正文'),
                        ('unshelve','将搁置记录放回待审，正文将可见；或明确删除')]:
        p = scoped(subs.add_parser(action,help=desc))
        p.add_argument('ident')
        p.add_argument('--revision',type=int,required=True)
        if action=='unshelve':
            p.add_argument('--forget',action='store_true',help='直接遗忘这条搁置记录，不重新提案')
    p = subs.add_parser('categorize',help='原地整理记忆候选的类型与键，保留来源，仍待审核')
    p.add_argument('ident')
    p.add_argument('--revision',type=int,required=True)
    p.add_argument('--kind',choices=['memory','profile','knowledge'],required=True)
    p.add_argument('--key',required=True)
    p.add_argument('--facet',choices=recall.FACETS)
    p.add_argument('--importance',type=int,choices=range(1,6))
    p = subs.add_parser('resolve',help='按双方版本用同键候选更正旧值')
    p.add_argument('ident')
    p.add_argument('--revision', type=int, required=True)
    p.add_argument('--current', required=True)
    p.add_argument('--expected', type=int, required=True)
    p = subs.add_parser('relate',help='创建或移除一条单向关联')
    p.add_argument('ident')
    p.add_argument('target')
    p.add_argument('--revision', type=int, required=True)
    p.add_argument('--remove', action='store_true')
    scoped(subs.add_parser('review',help='检查到期、目标、候选和重复经验')).add_argument(
        '--offset',type=int,default=0,help='仅跳过前 N 个待审项，每页 10 个')
    scoped(subs.add_parser('agenda',help='列出可推进任务、阻塞、承诺与回访')).add_argument(
        '--offset',type=int,default=0,help='各栏跳过前 N 项，每栏每页 10 项')
    scoped(subs.add_parser('briefing',help='查看逾期、今日安排、回访、卡点和关注变化')).add_argument(
        '--zone',required=True,help='用户明确的 IANA 时区，例如 Asia/Shanghai')
    p = scoped(subs.add_parser('inbox',help='查看本主题到期与变化的投递状态；不会发送'))
    p.add_argument('--muted',action='store_true',help='只看本次已读或暂缓的提醒')
    p.add_argument('--details',action='store_true',help='另附最多 100 字的标题，仅私有会话使用')
    p.add_argument('--offset',type=int,default=0,help='跳过前 N 条，每页至多 50 条')
    p = scoped(subs.add_parser('notice',help='只改变本次提醒的显示与投递资格，不改事务期限或定时器'))
    p.add_argument('ident')
    p.add_argument('cause',choices=proactive.CAUSES)
    p.add_argument('--revision',type=int,required=True)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument('--seen',action='store_true',help='本次已经知道，不再提示')
    action.add_argument('--until',help='暂缓到带时区的 ISO 时间')
    action.add_argument('--restore',action='store_true',help='撤回已读或暂缓，不触发发送')
    subs.add_parser('receipts',help='核对本空间结果不明或未送达的回执；不重试').add_argument(
        '--offset',type=int,default=0,help='跳过前 N 项，每页 50 项')
    p = scoped(subs.add_parser('correction',help='显式登记授权的纠正摘要，两次独立反馈生成待审文字建议'))
    p.add_argument('value')
    p.add_argument('--event',required=True)
    p = subs.add_parser('assess',help='记录合成试用结果或已批准技能的使用反馈')
    p.add_argument('ident')
    p.add_argument('outcome',choices=learning.OUTCOMES)
    p.add_argument('--revision',type=int,required=True)
    p.add_argument('--event',required=True)
    subs.add_parser('scorecard',help='查看建议的试用、效果与历史统计').add_argument('ident')
    p = subs.add_parser('track',help='按版本调整事务进度与依赖，不设置宿主定时器')
    p.add_argument('ident')
    p.add_argument('--revision', type=int, required=True)
    p.add_argument('--depends', action='append', help='任务 ID，可重复；整组替换')
    p.add_argument('--clear-dependencies', action='store_true')
    p.add_argument('--priority', type=int, help='1 至 5，5 最高')
    p.add_argument('--progress', type=int, help='0 至 99；验收完成请使用 done')
    p.add_argument('--due',help='调整事务截止时间（带时区）；空串清除，不修改宿主调度')
    for key in ('next-step','blocker','commitment','acceptance','check-at'):
        p.add_argument('--'+key, help='空串清除')
    p.add_argument('--interval', type=int, help='回访间隔秒数，0 为单次')
    p.add_argument('--checked',action='store_true',help='确认已核对本次到期回访')
    p.add_argument('--focus-in',help='同步把该事务设为指定主题的当前焦点')
    p.add_argument('--work-revision',type=int,help='交接时需同时提供 resume 返回的 work.revision')
    p.add_argument('--summary',help='交接时可写入进展摘要，不重复复制下一步和阻塞')
    for kind in core.KINDS:
        if selected is not None and kind != selected:
            continue
        ops = subs.add_parser(kind).add_subparsers(dest='op', required=True)
        p = scoped(ops.add_parser('add'))
        p.add_argument('value',metavar='TEXT')
        p.add_argument('--source',default='user')
        p.add_argument('--candidate',action='store_true')
        p.add_argument('--expires')
        if kind in ('memory','profile','knowledge'):
            p.add_argument('--key',required=kind=='profile')
            p.add_argument('--category',choices=recall.TYPES)
            p.add_argument('--importance', type=int, choices=range(1,6), default=3)
        if kind == 'profile':
            p.add_argument('--facet', choices=recall.FACETS)
        if kind in ('goal','task','watch'):
            p.add_argument('--due')
        if kind == 'task':
            p.add_argument('--parent')
        if kind in ('intent','watch'):
            p.add_argument('--cooldown',type=int,default=0)
        if kind == 'intent':
            p.add_argument('--trigger',required=True)
            p.add_argument('--times',type=int,default=1)
        if kind == 'watch':
            observe = ops.add_parser('observe')
            observe.add_argument('ident')
            observe.add_argument('value')
            observe.add_argument('--event',required=True)
        for op in ('list','search'):
            p = scoped(ops.add_parser(op))
            if op == 'search':
                p.add_argument('query')
            p.add_argument('--state',choices=['active','pending','done','cancelled','all'],default='active')
            p.add_argument('--limit',type=int,default=10)
            p.add_argument('--offset',type=int,default=0,help='跳过前 N 项')
    for op in ('approve','edit','rollback','cancel','done','forget'):
        p = subs.add_parser(op,help='按唯一 ID 和最新 revision 操作')
        p.add_argument('ident')
        p.add_argument('--revision',type=int,required=True)
        if op == 'edit':
            p.add_argument('value')
        if op == 'done':
            p.add_argument('--proof',help='已核对的验收依据（摘要）')
    hook = subs.add_parser('hook',help='从 stdin 读取真人消息事件 JSON')
    hook.add_argument('phase',choices=['before','after'])
    hook.add_argument('--archive',action='store_true',help='仅已获授权的 after 保存可见消息')
    hook.add_argument('--standalone',action='store_true',help='仅有输入回调时使用：匹配意图，不跟踪回合或学习')
    hook.add_argument('--chat-hints',action='store_true',help='仅限可信宿主：按本次独立授权附一条到期或变化提示')
    subs.add_parser('bridge', help='从 stdin 读取已核验私有宿主的生命周期事件').add_argument(
        '--stream', action='store_true', help='同一私有会话内使用有界 JSON 行，关闭管道即退出')
    return cli


def hook_input(phase, archive, standalone=False, chat_hints=False):
    raw = sys.stdin.buffer.read(65537)
    require(len(raw) <= 65536, '事件过大')
    obj = json.loads(raw,object_pairs_hook=vault.unique_fields)
    require(isinstance(obj,dict) and obj.get('source')=='human' and obj.get('private') is True,
            '只接收经宿主判定的个人真人事件')
    require(not standalone or phase=='before','单次入口不支持 after')
    require(not chat_hints or phase=='before' and isinstance(obj.get('chat_hints'),dict),
            '对话跟进仅限 before 且须提供宿主许可范围')
    common = dict(event_id=core.text(obj.get('event'),160), topic=core.text(obj.get('topic','common'),80))
    if phase=='before':
        require(not archive, 'before 不支持归档')
        return dict(common,query=obj['user'],standalone=standalone,chat_hints=obj['chat_hints'] if chat_hints else None)
    return dict(common,user=obj['user'],reply=obj.get('reply',''),outcome=obj['outcome'],archive=archive)


def bridge_request(raw, pinned):
    """Pinned, bounded transport for trusted local embeddings, not an authorization API."""
    require(len(raw) <= 65536, '事件过大')
    obj = json.loads(raw,object_pairs_hook=vault.unique_fields)
    require(isinstance(obj, dict) and obj.get('private') is True and obj.get('source') == 'human'
            and obj.get('phase') in ('resume', 'before', 'after','recover'), '拒绝未核验事件')
    readonly = obj['phase']=='recover'
    require(pinned.setdefault('recovery_only',readonly)==readonly,'不得混用只读恢复与事件桥')
    if readonly:
        require(set(obj)<= {'private','source','space','topic','binding','phase','recovery','rebuild'}
                and isinstance(obj.get('recovery'),str)
                and pinned.setdefault('recovery',obj['recovery'])==obj['recovery'],'恢复范围变化')
    config = vault.load(vault.config_file())
    require(config['space_id'] == obj.get('space') and config['workspace'] == str(vault.WORKSPACE),
            '宿主绑定已变更')
    scope = core.digest(json.dumps([config[k] for k in ('workspace','mode','path','space_id')]))
    require(obj.get('binding',scope) == scope and pinned.setdefault('binding',scope) == scope,
            '宿主范围已变更')
    topic = core.text(obj.get('topic', 'common'), 80)
    if readonly:
        import recovery
        recovery.check_bridge(topic,obj['recovery'],obj.get('rebuild'))
    binding = core.bound()
    require(binding['space_id'] == obj['space'] and binding['mode'] == config['mode']
            and str(vault.data_root(config['mode'], config['path'])) == binding['root'], '宿主资料库已变更')
    require(pinned.setdefault('scope',(binding,topic)) == (binding,topic), '会话范围已变更')
    with core.transaction(expected=binding) as store:
        if readonly:
            return {'packet':recovery.bridge_packet(store,topic,obj['recovery'],obj.get('rebuild'))}
        if obj['phase'] == 'resume':
            return {'continuity': continuity.resume(store, topic)}
        event = core.text(obj['event'], 160)
        if obj['phase'] == 'before':
            # Avoid a whole-vault rewrite on a latency-sensitive chat step. A degraded
            # read must not consume reminders, open a turn, or trigger after-learning.
            reason = store.interactive_limit(topic) if obj.get('interactive') is True else None
            if reason:
                return {**store.context(core.text(obj['user']),topic,legacy=False), 'read_only':True,
                        'reason':reason,
                        'continuity':continuity.resume(store,topic,exclude_event=event)}
            result = store.event('before',event,query=obj['user'],topic=topic,chat_hints=obj.get('chat_hints'),
                                 intent_scope=proactive.intent_scope(store,topic,obj.get('intents')))
            if result.get('duplicate'):
                result['continuity'] = continuity.resume(store, topic, exclude_event=event)
            return result
        require(obj['outcome'] in ('completed', 'interrupted'), '无效回合结果')
        pending = store.state.get('continuity',{}).get('pending',{}).get(topic,{})
        # Never learn from an orphaned end event or after manual reconciliation.
        admitted = pending.get(core.digest(event))=='open'
        result = store.event('after', event, user=obj['user'], topic=topic, outcome=obj['outcome'],
                             learn=admitted and obj.get('learn') is True)
        if obj['outcome'] == 'completed' and not result.get('duplicate'):
            result['review_counts'] = {k:len(v) for k,v in store.review(topic).items() if isinstance(v, list)}
        return result


def bridge(stream=False):
    if not stream:
        return bridge_request(sys.stdin.buffer.read(65537), {})
    # Retain only the approved scope, never a database handle or cached PA state.
    pinned = {}
    while raw := sys.stdin.buffer.readline(65537):
        require(raw.endswith(b'\n'), '宿主事件截断')
        result = bridge_request(raw, pinned)
        payload = json.dumps({**result,'binding':pinned['binding']},ensure_ascii=False,allow_nan=False).encode('utf8')
        require(len(payload) <= 65536,'宿主结果过大')
        sys.stdout.buffer.write(payload + b'\n')
        sys.stdout.buffer.flush()
        del raw, payload, result


def execute(cmd, **args):
    if cmd in ('continuity','recover'):
        import recovery
        return recovery.configure(**args) if cmd=='continuity' else recovery.recover(**args)
    if cmd == 'schedule':
        import native_schedule
        return native_schedule.run(**args)
    if cmd == 'bridge':
        return bridge(**args)
    if cmd in ('doctor','install','uninstall','connect'):
        import adapters
        return getattr(adapters,cmd)(**args)
    if cmd == 'mcp':
        from mcp_stdio import serve
        binding = core.bound()
        specs = tool_specs(args['allow_proposals'],only_topic=args.get('only_topic'))
        serve(specs,lambda name, params: mcp_call(specs,binding,name,params))
        return None
    if cmd in ('backup','restore','verify','migrate'):
        import portable
        if cmd != 'backup':
            return getattr(portable,cmd)(**args)
        binding = core.bound()
        root = Path(binding['root'])
        with core.locked(root):
            require(core.bound() == binding, '绑定变化')
            return portable.backup(root, args['destination'])
    if cmd == 'hook':
        phase = args['phase']
        args = hook_input(**args)
    with core.transaction() as store:
        if cmd == 'hook':
            result = store.event(phase, **args)
            if phase == 'before' and result.get('duplicate'):
                result['continuity'] = continuity.resume(store, args['topic'], exclude_event=args['event_id'])
            return result
        if cmd in ('identity', 'checkpoint', 'resume', 'reconcile', 'pin', 'topics'):
            return getattr(continuity, cmd)(store, **args)
        if cmd in ('health','show'):
            return getattr(store,cmd)(**args)
        if cmd == 'context':
            return store.context(core.text(args['query']), args['topic'], args['expand'],
                                 legacy=not args.get('structured_only'))
        if cmd in ('shelve','shelf','unshelve'):
            return getattr(recall,cmd)(store,**args)
        if cmd == 'resolve':
            return recall.combine(store, **args)
        if cmd == 'categorize':
            return recall.categorize(store, **args)
        if cmd == 'relate':
            return recall.link(store, **args)
        if cmd == 'organize':
            return recall.organize(store, **args)
        if cmd == 'review':
            return store.review(**args)
        if cmd == 'agenda':
            return planning.agenda(store, **args)
        if cmd == 'briefing':
            return planning.briefing(store, **args)
        if cmd == 'inbox':
            return proactive.inbox(store, **args)
        if cmd == 'notice':
            return proactive.notice(store, **args)
        if cmd == 'receipts':
            return proactive.unresolved(store,**args)
        if cmd == 'correction':
            return learning.correction(store, **args)
        if cmd == 'assess':
            return learning.assess(store, **args)
        if cmd == 'scorecard':
            return learning.report(store, **args)
        if cmd == 'track':
            return planning.update(store, **args)
        if cmd in core.KINDS:
            op = args.pop('op')
            if op == 'observe':
                return store.event('observe', args.pop('event'), **args)
            if op == 'add':
                return store.add(cmd, **args)
            if op == 'search':
                args['query'] = core.text(args['query'])
            return {'items':store.search(kind=cmd, **args)}
        return store.modify(cmd, **args)


def main(argv):
    if argv[:1] == ['init'] and argv[1:2] in (['schedule'],['continuity']):
        argv = argv[1:]
    if argv and argv[0] in ('init','sync','pull'):
        import setup_pa
        if argv[0]=='init' and any(a in ('sync','pull') for a in argv[1:2]):
            print('请单独使用 pa.py sync 或 pa.py pull', file=sys.stderr)
            return 2
        return setup_pa.main(argv[1:] if argv[0]=='init' else argv)
    # Cold invocations needn't materialize every unrelated record subcommand.
    selected = argv[0] if argv and argv[0] in (*core.KINDS, 'context', 'resume','recover', 'hook', 'bridge') else None
    args = parser(selected).parse_args(argv)
    try:
        result = execute(**vars(args))
        if result is not None:
            print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        return 0
    except (ValueError, OSError, TypeError, KeyError, RuntimeError, OverflowError, AttributeError, subprocess.TimeoutExpired) as exc:
        message = str(exc) if type(exc) is ValueError else '操作失败；请核对参数、版本、绑定和文件权限'
        print(json.dumps({'status':'error','error':message},ensure_ascii=False),file=sys.stderr)
        return 1
