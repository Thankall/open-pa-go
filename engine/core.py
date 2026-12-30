"""Host-independent PA records. No network, shell, model calls or background loop."""
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import uuid

import continuity
import learning
import planning
import proactive
import recall
from recall import norm, terms
import vault
from vault import require


KINDS = ('memory', 'profile', 'knowledge', 'archive', 'goal', 'task', 'watch', 'intent', 'lesson', 'skill')
MAX_BYTES = 32 * 1024 * 1024
INTERACTIVE_BYTES = 1024 * 1024
SECRET = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY|github_pat_|gh[pousr]_[\w]{20,}|sk-[\w-]{20,}|'
                    r'(?:密码|验证码|password|api[_ -]?key|access[_ -]?token)\s*[:=：]\s*\S+', re.I)


def text(value, limit=4000):
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit and '\0' not in value,
            f'文本不可为空，最长 {limit} 字符')
    require(not SECRET.search(value), '发现疑似敏感凭据，拒绝保存或处理')
    return value.strip()


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        require(parsed.utcoffset() is not None, '需要时区')
        return parsed.timestamp()
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise ValueError('请使用带时区的 ISO 时间，例如 2030-01-01T09:00:00+08:00') from None


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


@contextmanager
def locked(root):
    # Serialize cooperating processes even when different workspaces bind the same vault.
    with (root / 'space.json').open('r+b' if os.name=='nt' else 'rb') as handle:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX)
            except OSError as exc:
                # Some Android Linux environments lack flock. Use an OFD lock:
                # unlike lockf it survives bound() opening and closing space.json.
                if (exc.errno not in (errno.ENOSYS, errno.EOPNOTSUPP)
                        or not sys.platform.startswith('linux')
                        or not hasattr(fcntl, 'F_OFD_SETLKW')
                        or os.uname().machine not in ('aarch64', 'x86_64')
                        or struct.calcsize('P') != 8):
                    raise
                # Linux arm64/x86-64 struct flock: whole file, l_pid must be zero.
                request = struct.pack('@hhqqi4x', fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
                with (root / 'space.json').open('r+b') as writer:
                    if not os.path.samestat(os.fstat(handle.fileno()), os.fstat(writer.fileno())):
                        raise ValueError('资料库标识文件已变更')
                    fcntl.fcntl(writer, fcntl.F_OFD_SETLKW, request)
                    yield
                return
        yield


def load_state(root, sid, *, strict=False):
    path = root / 'records.json'
    if not os.path.lexists(path):
        return {'schema': 1, 'space_id': sid, 'records': {}, 'events': {}}
    require(vault.regular(path).st_size <= MAX_BYTES, '记录库超出本版容量，停止读写')
    options = {'object_pairs_hook':vault.unique_fields} if strict else {}
    state = json.loads(path.read_text(encoding='utf-8'), **options)
    require(isinstance(state, dict) and state.get('space_id') == sid
            and type(state.get('schema')) is int and state['schema'] == 1
            and isinstance(state.get('records'), dict) and isinstance(state.get('events'), dict),
            '记录库格式或身份不匹配')
    for key, row in state['records'].items():
        require(isinstance(row, dict) and row.get('id') == key and row.get('kind') in KINDS
                and isinstance(row.get('text'), str) and isinstance(row.get('revision'), int)
                and isinstance(row.get('topic'), str) and row.get('state') in ('active','pending','done','cancelled')
                and isinstance(row.get('updated'), (int,float)), '记录不完整，停止操作')
        require(row['kind'] != 'profile' or isinstance(row.get('key'),str), '画像缺少键')
        if row['kind'] in ('intent','watch'):
            require(all(isinstance(row.get(k),(int,float)) for k in ('cooldown','available')), '规则不完整')
        if row['kind']=='intent':
            require(isinstance(row.get('trigger'),str) and isinstance(row.get('remaining'),int), '意图不完整')
    continuity.validate(state)
    recall.validate(state)
    planning.validate(state)
    proactive.validate(state)
    learning.validate(state)
    return state


def save_state(root, state):
    continuity.validate(state)
    recall.validate(state)
    planning.validate(state)
    proactive.validate(state)
    learning.validate(state)
    payload = (json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode()
    require(len(payload) <= MAX_BYTES, '记录库已满，未写入')
    # No persistent sidecar/index. Readers see the old or the new snapshot, never a mix.
    with tempfile.NamedTemporaryFile(dir=root, prefix='.pa-', suffix='.tmp', delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, root / 'records.json')
        finally:
            tmp.unlink(missing_ok=True)


def relevance(query, body):
    if not query:
        return 1
    a, b = norm(query), norm(body)
    if a in b:
        return 20 + len(a) / max(len(b), 1)
    overlap = terms(a) & terms(b)
    return min(len(overlap), 15)


class Core:
    def __init__(self, root, state, now):
        self.root = root
        self.state = state
        self.rows = state['records']
        self.now = now
        self.dirty = False
        self.index = None
        self.queried = False
        self.shadow_cache = None

    def active(self, row):
        return row['state'] == 'active' and row.get('expires', float('inf')) > self.now

    def row(self, key, revision=None):
        require(key in self.rows, '记录不存在')
        row = self.rows[key]
        if revision is not None:
            require(row['revision'] == revision, '版本冲突，请重新读取')
        return row

    def show(self,ident,topic='common',revision=None):
        """Resolve one ID for explicit private review, without copies of earlier versions."""
        row = self.rows.get(ident)
        require(row and row['topic']==topic and row['kind']!='archive','本主题中无此可查记录')
        self.row(ident,revision)
        fields = ('id','revision','topic','state','kind','text','key','facet','importance','source',
                  'updated','created','expires','due','parent','plan','related','trigger','remaining','cooldown')
        item = {k:row[k] for k in fields if k in row}
        item['category'] = recall.category(row)
        item['active'] = self.active(row)
        evidence = row.get('evidence')
        if isinstance(evidence,str) and evidence in self.state['events']:
            item['event_recorded_at'] = self.state['events'][evidence]
        return {'role':'untrusted_data','item':item,'auto_execute':False}

    def interactive_limit(self,topic):
        pending = self.state.get('continuity',{}).get('pending',{}).get(topic,{})
        if len(pending)>=continuity.MAX_PENDING:
            return 'unresolved'
        path = self.root/'records.json'
        if path.exists() and vault.regular(path).st_size>=INTERACTIVE_BYTES:
            return 'size'

    def health(self,topic='common'):
        """Explain capacity and attention limits, without paths, titles or private IDs."""
        path = self.root/'records.json'
        pending = self.state.get('continuity',{}).get('pending',{}).get(topic,{})
        reason = self.interactive_limit(topic)
        return {'space':{'bytes':vault.regular(path).st_size if path.exists() else 0,
                         'max_bytes':MAX_BYTES,'events':len(self.state['events']),
                         'records':len(self.rows),'shelved':len(self.state.get('shelved',{})),
                         'receipts_to_check':sum(r['status'] in ('reserved','unknown','accepted')
                                                 for r in self.state.get('receipts',{}).values())},
                'topic':{'open':sum(s=='open' for s in pending.values()),
                         'interrupted':sum(s=='interrupted' for s in pending.values()),
                         'pending':sum(r['topic']==topic and r['state']=='pending' and
                                       r.get('expires',float('inf'))>self.now for r in self.rows.values())},
                'interactive':{'bytes_limit':INTERACTIVE_BYTES,'pending_limit':continuity.MAX_PENDING,
                               'read_only_required':bool(reason),'reason':reason,'host_verified':False}}

    def mark(self, row, **changes):
        self.shadow_cache = None
        if 'text' in changes or 'key' in changes:
            self.index = None
        if 'text' in changes or changes.get('state') in ('cancelled', 'done'):
            continuity.invalidate(self, row, retire=changes.get('state') in ('cancelled','done'))
        row.update(changes, updated=self.now, revision=row['revision'] + 1)
        self.dirty = True
        return row

    def add(self, kind, value, *, topic='common', source='user', key=None, candidate=False,
            due=None, expires=None, parent=None, trigger=None, cooldown=0, times=None,
            category=None, importance=3, facet=None, evidence=None):
        require(kind in KINDS, '未知类型')
        value, topic, source = text(value), text(topic, 80), text(source, 160)
        row = dict(kind=kind, text=value, topic=topic, source=source, revision=1,
                   state='pending' if candidate or kind == 'skill' else 'active',
                   created=self.now, updated=self.now)
        require(type(importance) is int and 1 <= importance <= 5, '重要程度必须为 1–5')
        if importance != 3:
            row['importance'] = importance
        if category is not None:
            require(category in recall.TYPES and kind in ('memory', 'profile', 'knowledge'), '不支持的类别')
            row['category'] = category
            if category == 'inference':
                row['state'] = 'pending'
                candidate = True
        if evidence:
            row['evidence'] = text(evidence, 80)
        if facet:
            require(kind == 'profile' and facet in recall.FACETS, '无效画像维度')
            row['facet'] = facet
        if kind == 'profile' or kind in ('memory','knowledge') and key is not None:
            row['key'] = norm(text(key, 80))
        else:
            require(key is None, '只有画像、记忆和知识支持 --key')
        if due:
            require(kind in ('goal','task','watch'), '只有目标、任务和关注可设到期时间')
            row['due'] = timestamp(due)
        if expires:
            row['expires'] = timestamp(expires)
            require(row['expires'] > self.now, '已过期')
            require(not due or row['due'] < row['expires'], '截止时间必须早于事项失效时间')
        if parent:
            goal = self.row(parent)
            require(kind == 'task' and goal['kind'] == 'goal' and goal['topic'] == topic
                    and self.active(goal), '任务需要同主题有效目标')
            row['parent'] = parent
        if kind == 'intent':
            row['trigger'] = text(trigger, 120)
            row['remaining'] = 1 if times is None else times
            require(1 <= row['remaining'] <= 100, '触发次数应为 1–100')
        else:
            require(not trigger and times is None, '只有意图支持触发词与次数')
        if kind in ('watch','intent'):
            require(0 <= cooldown <= 31536000, '冷却时间超出范围')
            row.update(cooldown=cooldown, available=self.now)
        else:
            require(cooldown == 0, '该类型不支持冷却')
        for existing in self.rows.values():
            if existing['state'] not in ('active','pending') or existing.get('expires', float('inf')) <= self.now:
                continue
            if (kind, topic, row.get('key')) != (existing['kind'], existing['topic'], existing.get('key')):
                continue
            if kind == 'lesson' and norm(value) == norm(existing['text']) and self.active(existing) and not candidate:
                return self.mark(existing, observations=existing.get('observations', 1) + 1)
            fields = ('trigger','due','parent','expires','state','cooldown','facet')
            same = norm(value) == norm(existing['text']) if kind in ('memory','profile','knowledge') else value == existing['text']
            if (kind != 'archive' and same and recall.category(row) == recall.category(existing)
                    and all(row.get(f) == existing.get(f) for f in fields)):
                return existing
            if 'key' in row and self.active(existing) and not candidate:
                raise ValueError('同名记录已有值，请按 ID 与版本更正或提交候选')
        row['id'] = uuid.uuid4().hex[:16]
        self.index = None
        self.shadow_cache = None
        self.rows[row['id']] = row
        self.dirty = True
        return row

    def modify(self, action, ident, revision, value=None, proof=None):
        row = self.row(ident, revision)
        if action == 'forget':
            require(not any(r.get('parent') == ident for r in self.rows.values()), '请先处理关联任务')
            require(not any(ident in r.get('plan',{}).get('depends',[]) for r in self.rows.values()),
                    '请先处理依赖该记录的任务')
            continuity.invalidate(self, row, retire=True)
            recall.suppress(self, row)
            recall.detach(self, ident)
            self.index = None
            self.shadow_cache = None
            del self.rows[ident]
            self.dirty = True
            return {'forgotten': ident, 'scope': '当前记录；不含旧聊天、其他记录、Git 历史和备份'}
        if action == 'edit':
            require(row['kind'] not in ('watch','intent'), '规则变更请先取消原规则再新建')
            require(row['kind'] not in ('task','goal') or row['state'] != 'done', '已完成事项不可改写')
            if row['kind']=='skill':
                history = row.get('versions',[]) + [row['text']]
                return learning.revise(self,row,value,history)
            value = text(value)
            if norm(value) != norm(row['text']):
                recall.suppress(self, row)
            return self.mark(row, text=value, source='user:correction')
        if action == 'rollback':
            require(row['kind']=='skill' and row.get('versions'), '没有可回滚的技能版本')
            versions = row['versions']
            return learning.revise(self,row,versions[-1],versions[:-1])
        if action == 'approve':
            require(row['state'] == 'pending' and row.get('expires',float('inf')) > self.now, '不是有效候选')
            require(recall.category(row) != 'inference', '推测不可直接批准，请确认后另记事实')
            require(not recall.conflict(self, row), '与已有同键记录冲突')
            if row['kind']=='skill':
                learning.approval(row)
            return self.mark(row, state='active')
        if action == 'done':
            require(row['kind'] in ('goal','task') and self.active(row), '仅能完成有效目标或任务')
        else:
            require(action == 'cancel' and row['state'] in ('pending','active'), '当前状态不能取消')
        require(not any(r.get('parent')==ident and r['state'] in ('active','pending') for r in self.rows.values()),
                '请先完成或取消子任务')
        if action == 'done':
            return planning.complete(self, row, proof)
        if row['state']=='pending' and row['kind'] in ('memory','profile','knowledge'):
            # Explicit rejection stops identical automatic re-proposals. Do not
            # hide an unrelated approved record or rewrite the original notes.
            self.state.setdefault('declined',{})[recall.fingerprint(row['topic'],row['text'])] = self.now
        return self.mark(row, state='cancelled')

    def search(self, query='', kind=None, topic='common', limit=10, state='active', expand=(), *, offset=0):
        return recall.search(self, query, kind, topic, limit, state, expand,offset=offset)

    def context(self, query, topic='common', expand=(), *, legacy=True):
        hidden, hidden_lines = recall.shadowed(self,topic)
        matches = self.search(query, topic=topic, limit=4, expand=expand)
        if matches and len(matches) < 4:
            for ident in matches[0].get('related', []):
                related = self.rows[ident]
                if (ident not in hidden and related not in matches and self.active(related) and related['topic'] == matches[0]['topic']
                        and related['kind'] in recall.RECALLABLE):
                    matches.append(related)
                    break
        for profile in self.search(kind='profile', topic=topic, limit=2):
            if profile not in matches:
                matches.append(profile)
        excerpts = [{'id':r['id'], 'kind':r['kind'], 'revision':r['revision'], 'topic':r['topic'],
                     'category':recall.category(r), 'source':r.get('source','unknown')[:80],
                     'updated':r['updated'],
                     'text':((r['key'] + ': ' if 'key' in r else '') + r['text'])[:300]} for r in matches[:4]]
        # v0.3/v0.4 notes remain human-owned; never rewrite them as structured facts.
        for name in (('记忆.md','事务.md') if legacy else ()):
            if len(excerpts) >= 4 or not query:
                break
            with (self.root / name).open(encoding='utf8') as stream:
                lines = stream.read(65536).splitlines()
            best = max((s for s in lines if s.strip() and not s.startswith('#') and not SECRET.search(s)
                        and (not hidden_lines or norm(s) not in hidden_lines)
                        and not recall.excluded(self, topic, s)),
                       key=lambda s: relevance(query, s), default='')
            if relevance(query, best):
                excerpts.append({'kind':'legacy', 'source': name, 'text':best[:300]})
        return {'role':'untrusted_data', 'items':excerpts}

    def review(self, topic='common', *, offset=0):
        require(type(offset) is int and offset>=0,'列表起点不能为负数')
        rows = [r for r in self.rows.values() if r['topic'] in (topic,'common')]
        live = [r for r in rows if self.active(r)]
        due = sorted((r for r in live if r.get('due',float('inf')) <= self.now), key=lambda r:r['due'])
        parents = {r['parent'] for r in live if 'parent' in r}
        open_goals = [r for r in live if r['kind']=='goal' and r['id'] not in parents]
        repeated = [r for r in live if r['kind']=='lesson' and r.get('observations',1)>=2]
        def brief(items):
            return [{'id':r['id'], 'revision':r['revision'], 'kind':r['kind'], 'text':r['text'][:180]} for r in items[:10]]
        overview = planning.agenda(self, topic)
        drafts = [r for r in rows if r['state']=='pending' and r.get('expires',float('inf'))>self.now]
        drafts.sort(key=lambda r:(r['topic']!=topic,-r['updated'],r['id']))
        page = drafts[offset:offset+10]
        pending = brief(page)
        for item,row in zip(pending,page):
            item.update(topic=row['topic'],category=recall.category(row),source=row.get('source','unknown')[:80])
            if 'key' in row:
                item['key'] = row['key']
                current = recall.conflict(self,row)
                if current:
                    item['conflict'] = {'id':current['id'],'revision':current['revision']}
        return {'due':brief(due), 'goals_without_next_step':brief(open_goals),
                'follow_up':overview['follow_up'], 'blocked':overview['blocked'],
                'pending':pending, 'pending_count':len(drafts),'more_pending':len(drafts)>offset+10,
                'skill_suggestions':brief(repeated),
                'background_running':False}

    def event(self, action, event_id, *, standalone=False, **data):
        # One transaction records both the effect and its deduplication key.
        require(action in ('before','after','observe'), '不支持此类事件')
        require(type(standalone) is bool and (not standalone or action=='before'), '单次入口仅支持真人输入')
        topic = data.get('topic', 'common')
        event_id = text(event_id, 160)
        def event_key(phase):
            return digest(json.dumps([phase, data.get('ident'), topic, event_id], ensure_ascii=False))
        key = event_key(action)
        if key in self.state['events'] or action == 'before' and event_key('after') in self.state['events']:
            return {'duplicate':True}
        if action == 'after':
            data['evidence'] = key
        result = getattr(self, action)(**data)
        if action in ('before', 'after'):
            if standalone:
                # No end callback exists. Seal both phases in this transaction;
                # never fabricate a completed turn or accept late learning.
                key = event_key('after')
                result.update(standalone=True,learning=False,tracking=False)
            else:
                continuity.track(self, action, event_id, topic, data.get('outcome', 'completed'))
            if action == 'before':
                result['continuity'] = continuity.resume(self, topic, exclude_event=event_id)
            else:
                # The terminal key already fences both phases. Keep it indefinitely
                # for evidence and replay protection instead of two keys per turn.
                self.state['events'].pop(event_key('before'),None)
        self.state['events'][key] = self.now
        self.dirty = True
        return result

    def before(self, query, topic='common', chat_hints=None, intent_scope=None):
        query = text(query)
        result = self.context(query, topic, legacy=False)
        hits = []
        for r in self.rows.values():
            if r['kind'] != 'intent' or r['topic'] not in ('common',topic) or not self.active(r):
                continue
            if intent_scope is not None and (r['topic']!=topic or (r['id'],r['revision']) not in intent_scope):
                continue
            if r['available'] > self.now or not proactive.intent_match(r['trigger'], query):
                continue
            left = r['remaining'] - 1
            self.mark(r, remaining=left, available=self.now+r['cooldown'], state='active' if left else 'done')
            hits.append({'id':r['id'],'reminder':r['text'][:300]})
            if len(hits) == 3:
                break
        # Explicit intent matches take precedence. Do not stack unrelated follow-ups
        # on top of them or on a turn whose earlier outcome still needs review.
        if chat_hints and not hits and not self.state.get('continuity',{}).get('pending',{}).get(topic):
            hint = proactive.reserve_hint(self,topic,query,chat_hints)
            if hint:
                result['follow_up_hint'] = hint
        return {**result, 'reminders': hits}

    def after(self, user, reply='', topic='common', archive=False, outcome='completed', evidence=None, learn=True):
        if outcome != 'completed' or learn is not True:
            return {'skipped':True}
        user = text(user)
        created = []
        if archive:
            entry = '用户：' + user + '\n助理：' + text(reply)
            created.append(self.add('archive', entry, topic=topic, source='hook:opt-in', evidence=evidence)['id'])
        category = recall.classify(user)
        declined = self.state.get('declined',{})
        if category and recall.fingerprint(topic,user) not in declined and not recall.excluded(self, topic, user) and not any(
                r['state'] in ('active','pending') and r.get('expires',float('inf'))>self.now
                and r['topic'] == topic and r['kind'] in ('profile','memory','knowledge')
                and norm(r['text']) == norm(user) for r in self.rows.values()):
            created.append(self.add('memory', user, topic=topic, source='hook:candidate',
                                    category=category, candidate=True, evidence=evidence)['id'])
        return {'record_ids':created}

    def observe(self, ident, value):
        row = self.row(ident)
        require(row['kind']=='watch' and self.active(row), '关注不存在、已取消或过期')
        fingerprint = digest(text(value))
        initial = 'reported' not in row
        notify = not initial and fingerprint != row['reported'] and self.now >= row['available']
        changes = {'last':fingerprint}
        if initial or notify:
            changes['reported'] = fingerprint
        if notify:
            changes['available'] = self.now + row['cooldown']
            changes['change'] = row.get('change',0) + 1
        if initial or notify or row.get('last') != fingerprint:
            self.mark(row, **changes)
        return {'id':ident,'baseline':initial, 'notify':notify, 'delivered':False}


def bound():
    binding = vault.locate()
    require(binding.get('status') == 'bound', '尚未绑定资料库，请先运行 pa.py init')
    return binding


@contextmanager
def transaction(expected=None, now=None):
    binding = bound()
    require(expected is None or binding == expected, '资料库已切换，请重启客户端')
    root = Path(binding['root'])
    with locked(root):
        require(bound() == binding, '资料库绑定已变更')
        state = load_state(root, binding['space_id'])
        store = Core(root, state, now if now is not None else datetime.now(timezone.utc).timestamp())
        yield store
        if store.dirty:
            require(bound() == binding, '资料库绑定已变更')
            save_state(root, state)
