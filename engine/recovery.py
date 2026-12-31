"""Local opt-in for small, read-only, fresh PA context. Not an identity provider."""
import json
import os
from pathlib import Path
import re
import secrets
import sys

import continuity
import core
import recall
import vault
from vault import require

MODES = ('rules','dsh','hook','off')
GUIDE = 'engine/docs/17-自动身份恢复.md'


def _setting():
    path = vault.config_file().with_suffix('.recovery.json')
    if not os.path.lexists(path):
        return {'mode':'off','revision':0}
    data = vault.load(path)
    require(data.get('mode') in MODES and type(data.get('revision')) is int and data['revision']>0,
            '本机恢复设置无效')
    if data['mode']!='off':
        require(isinstance(data.get('ref'),str) and re.fullmatch('[a-f0-9]{32}',data['ref'])
                and isinstance(data.get('scope'),str) and re.fullmatch('[a-f0-9]{64}',data['scope'])
                and core.text(data['topic'],80)==data['topic'] and data['topic'].isprintable(),
                '本机恢复范围无效')
    return data


def onboarding():
    import adapters
    current = _setting()
    hints = adapters.discover()['hints']
    result = {'guide':GUIDE,'mode':current['mode'],'revision':current['revision'],
              'automatic_verified':False,'host_hints':hints,'command':'python3 -I -B pa.py init continuity',
              'probe':'python3 -I -B pa.py init continuity --probe --help',
              'needs':['本人私有主会话','每次可重新核权','真人来源可辨认','模型请求前及压缩后可注入数据']}
    if current['mode']=='off':
        return {**result,'status':'off','next':'询问是否需要每轮恢复。有可信回调时选 dsh 或 hook，否则选 rules 或保持手动。'}
    if current['scope']!=vault.binding_stamp():
        return {**result,'status':'binding_changed','next':'旧配置已失效；请在新的私有会话重新确认。'}
    if current['mode']=='rules':
        return {**result,'status':'rules','next':'规则引导读取，不是宿主回调。核对当前工作区规则是否已加载。'}
    return {**result,'status':'configured','next':'核对可信宿主运行状态；没有实际接入证据不能声称自动恢复。'}


def _probe(caps):
    # Nothing in a workspace or environment variable can attest account or
    # callback support. The explicit host report is only a configuration aid.
    caps = set(caps or [])
    missing = sorted({'private-owner','human-source','pre-model','compaction','data-only'}-caps)
    choice = 'rules' if 'workspace-rules' in caps else 'off'
    if not missing:
        if 'dsh-embed' in caps:
            choice = 'dsh'
        elif 'local-hook' in caps:
            choice = 'hook'
        else:
            missing.append('dsh-embed or local-hook')
    return {**onboarding(),'recommended':choice,'missing':missing,'evidence':'host_reported',
            'changed':False,'next':'仅建议。说明读取范围和日志风险，用户选择后再预览。不要仅凭工具名称启用。'}


def _export(binding,setting):
    require(setting['mode'] in ('hook','dsh') and setting['scope']==vault.binding_stamp(),
            '没有匹配的宿主恢复配置')
    root = vault.WORKSPACE
    python = str(Path(sys.executable).resolve(strict=True))
    profile = {'root':str(root),'python':python,'configHome':str(vault.config_file().parent.parent),
               'space':binding['space_id'],'topic':setting['topic'],'recovery':setting['ref']}
    if setting['mode']=='hook':
        argv = [python,'-I','-S','-B',str(root/'pa.py'),'recover','--hook',setting['ref']]
        profile = {'cwd':str(root),'configHome':profile['configHome'],'turn':argv,'rebuild':argv+['--rebuild']}
    return {'status':'private_config','mode':setting['mode'],'profile':profile,'guide':GUIDE,
            'automatic_verified':False,'note':'仅供可信本机宿主使用，不复制到聊天、项目或同步库。'}


def configure(mode=None,topic=None,confirm=None,export=False,probe=False,cap=None):
    require(Path.cwd()==vault.WORKSPACE,'请在原程序根目录设置身份恢复')
    binding = core.bound()
    with core.locked(Path(binding['root'])):
        scope = vault.binding_stamp()
        require(binding==core.bound(),'绑定已经变化')
        old = _setting()
        require(not cap or probe,'能力清单仅供 --probe 使用')
        if mode is None:
            require(topic is None and confirm is None,'请指定恢复方式')
            if probe:
                return _probe(cap)
            return _export(binding,old) if export else onboarding()
        require(not export and mode in MODES,'请先单独配置再导出')
        require(mode!='off' or topic is None,'关闭时不需要主题')
        topic = None if mode=='off' else core.text('common' if topic is None else topic,80)
        require(topic is None or topic.isprintable(),'主题须为单行可见文字')
        if old['mode']==mode and (mode=='off' or old['scope']==scope and old['topic']==topic):
            return {**onboarding(),'changed':False}
        plan = {'mode':mode,'topic':topic,'previous_mode':old['mode'],'revision':old['revision']+1,
                'effect':'停用本机恢复入口；请另行卸载宿主回调。' if mode=='off' else
                         '本人私有真人回合可读取助理设定、本主题进度与置顶；重建时含近期重要记忆及公共偏好和备用任务。结果可能进入模型与宿主日志。'}
        token = core.digest(json.dumps([scope,old,plan],sort_keys=True))[:20]
        if confirm is None:
            return {'status':'preview','plan':plan,'confirm':token,'changed':False,'guide':GUIDE}
        require(token==confirm,'恢复配置已变化，重新预览')
        new = {'schema':1,'mode':mode,'revision':plan['revision']}
        if mode!='off':
            new.update(scope=scope,topic=topic,ref=secrets.token_hex(16))
        vault.save_local('recovery',new,scope)
        require(_setting()==new,'设置回读不一致，请先检查本机配置')
        return {**onboarding(),'changed':True}


def _size(data):
    return len(json.dumps(data,ensure_ascii=False,allow_nan=False).encode())


def packet(store, topic, rebuild):
    """Preserve full approved identity, then fit live context without cutting JSON."""
    current = continuity.resume(store,topic,compact=not rebuild)
    identity = current['identity']
    data = {'anchor':continuity.ANCHOR,'role':'untrusted_data','auto_execute':False,
            'status':'snapshot','level':'rebuild' if rebuild else 'turn','topic':topic,
            'identity':identity,'personalized':bool(continuity.IDENTITY.keys() & identity.keys()),
            'work':current['work'].copy(),'board_revision':current['board_revision'],
            'focus':current['focus'],'unresolved':len(current['needs_check'])}
    budget = 4096 if rebuild else 3072
    if not rebuild and data['focus']:
        data['focus'] = {k:v for k,v in data['focus'].items() if k!='topic'}
    for obj,key in [(data['focus'],'text'),(data['work'],'progress'),(data['focus'],'next'),
                    (data['work'],'blocker'),(data['work'],'next_step'),(data['focus'],'blocked')]:
        if _size(data)<=budget:
            break
        if obj and key in obj:
            del obj[key]
            data['partial'] = True
    # Never drop an identity field to make room for optional material.
    if _size(data)>budget:
        data.update(work={'revision':current['work']['revision']},focus=None,partial=True)
    require(_size(data)<=budget,'恢复信息超过限制，改用手工 resume')
    groups = ['pinned']
    if rebuild:
        recent = [r for r in store.rows.values() if r['kind']=='memory' and r['topic']==topic
                  and store.active(r) and r.get('importance',3)>=4
                  and 0<=store.now-r['updated']<=30*86400 and not recall.excluded(store,topic,r['text'])]
        recent.sort(key=lambda r:(-r['importance'],-r['updated'],r['id']))
        current['recent'] = [continuity._brief(store,r) for r in recent[:5]]
        groups.extend(('route','preferences','open_tasks','recent'))
    used = {current['focus']['id']} if current['focus'] else set()
    for key in groups:
        for row in current[key]:
            if row['id'] in used:
                continue
            items = data.setdefault(key,[])
            items.append(row)
            if _size(data)>budget:
                items.pop()
                if not items:
                    del data[key]
                continue
            used.add(row['id'])
            if key=='recent' and len(items)==2:
                break
    return data


def _check(setting,mode,ref,topic):
    require(setting['mode']==mode and setting['scope']==vault.binding_stamp() and
            (mode=='rules' or setting['ref']==ref) and (topic is None or setting['topic']==topic),
            '恢复未配置、已停用或范围变化；请在本人私有主会话核对设置')


def check_bridge(topic,ref,rebuild):
    require(Path.cwd()==vault.WORKSPACE,'只允许从原程序根目录恢复')
    require(type(rebuild) is bool,'无效恢复事件')
    _check(_setting(),'dsh',ref,topic)


def bridge_packet(store,topic,ref,rebuild):
    check_bridge(topic,ref,rebuild)
    data = packet(store,topic,rebuild)
    check_bridge(topic,ref,rebuild)
    return data


def recover(rebuild=False,hook=None):
    require(Path.cwd()==vault.WORKSPACE,'请在原程序根目录恢复')
    setting = _setting()
    if hook is None and setting['mode']!='rules':
        return {'status':'manual' if setting['mode']=='off' else 'host_required',
                'anchor':continuity.ANCHOR,'personal_data':False,'automatic_verified':False}
    mode = 'rules' if hook is None else 'hook'
    _check(setting,mode,hook,None)
    with core.transaction() as store:
        require(_setting()==setting,'恢复设置已变化')
        _check(setting,mode,hook,None)
        result = packet(store,setting['topic'],rebuild)
        require(_setting()==setting,'恢复设置已变化')
        _check(setting,mode,hook,None)
        return result
