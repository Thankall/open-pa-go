"""Local offer/receipt protocol. No daemon, network, scheduler or implicit grant."""
from dataclasses import dataclass
from datetime import datetime
import math
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from vault import require


def can_interrupt(query):
    from recall import norm
    value = norm(query)
    # Deliberately miss ambiguous requests rather than consume a one-shot reminder.
    return not re.search(r'''[\n\r`“”‘’「」『』《》"<>]|(?:^|\s)'[^']*'|引用|转述|原文|举例|'''
                         r'取消|撤销|免打扰|稍后再说|(?:别|不要|不用|不必|停止|关闭|下次|暂停).{0,40}(?:提醒|打扰|提示)|'
                         r'\b(?:quote|example|cancel|unsubscribe|remind me|do not disturb|do not remind|stop reminding)\b', value)


def intent_match(trigger, query):
    from recall import norm
    if not can_interrupt(query):
        return False
    value = norm(query)
    key = norm(trigger)
    if re.fullmatch('[a-z0-9_ ]+', key):
        return bool(re.search(r'(?<![a-z0-9_])' + re.escape(key) + r'(?![a-z0-9_])', value))
    return key in value


STATES = ('reserved', 'unknown', 'accepted', 'delivered', 'failed', 'revoked')
CAUSES = ('due','follow_up','changed')


def validate(state):
    hints = state.get('chat_hints',{})
    require(isinstance(hints,dict) and all(re.fullmatch('[0-9a-f]{64}',key)
            and type(at) in (int,float) and math.isfinite(at) for key,at in hints.items()), '对话提醒记录无效')
    for row in state['records'].values():
        if 'notices' in row:
            choices = row['notices']
            allowed = {'changed'} if row['kind']=='watch' else {'due','follow_up'}
            require(row['kind'] in ('watch','task','goal') and isinstance(choices,dict)
                    and choices.keys() <= allowed, '提醒处理范围无效')
            for choice in choices.values():
                require(isinstance(choice,dict) and set(choice)=={'key','until'}
                        and isinstance(choice['key'],str) and re.fullmatch('[0-9a-f]{64}',choice['key'])
                        and (choice['until'] is None or type(choice['until']) in (int,float)
                             and math.isfinite(choice['until'])), '提醒处理记录无效')
        if row['kind'] == 'watch' and 'change' in row:
            require(type(row['change']) is int and row['change'] > 0 and all(
                    isinstance(row.get(k),str) and re.fullmatch('[0-9a-f]{64}',row[k])
                    for k in ('last','reported')), '变化记录无效')
    receipts = state.get('receipts', {})
    require(isinstance(receipts, dict), '投递记录格式错误')
    for key, value in receipts.items():
        require(re.fullmatch('[0-9a-f]{64}', key) and isinstance(value, dict)
                and set(value) == {'status','at','updated'} and value['status'] in STATES
                and all(type(value[k]) in (int,float) and math.isfinite(value[k]) for k in ('at','updated')),
                '投递回执格式错误')


def offers(store, topic, *, future=False, muted=False):
    from core import digest
    for row in store.rows.values():
        if row['topic'] != topic or not store.active(row):
            continue
        plan = row.get('plan', {})
        causes = []
        if row['kind'] == 'watch' and 'change' in row and row['last'] == row['reported']:
            causes.append(('changed',row['change'],4))
        if row['kind'] in ('task', 'goal'):
            if 'due' in row and (future or row['due'] <= store.now):
                causes.append(('due',row['due'],plan.get('priority',3)))
            if 'check_at' in plan and (future or plan['check_at'] <= store.now):
                causes.append(('follow_up',plan['check_at'],plan.get('priority',3)))
        for cause, occurrence, priority in causes:
            # Neither editing a title nor repeated polling creates a new occurrence.
            key = digest(f"{store.state['space_id']}:{row['id']}:{cause}:{occurrence}")
            item = {'key':key, 'id':row['id'], 'revision':row['revision'], 'cause':cause,
                    'occurrence':occurrence, 'priority':priority,
                    'status':store.state.get('receipts',{}).get(key,{}).get('status','pending')}
            # Only the exact occurrence can be silenced. A new version change or
            # the next periodic follow-up is a different event, even on the same row.
            choice = row.get('notices',{}).get(cause)
            if choice and choice['key']==key and item['status']=='pending':
                until = choice['until']
                if until is None or until > store.now:
                    if muted:
                        yield {**item,'status':'seen' if until is None else 'deferred','until':until}
                    elif future and until is not None:
                        yield {**item,'not_before':until}
                    continue
            if not muted:
                yield item


def inbox(store, topic='common', *, muted=False, details=False, offset=0):
    require(type(offset) is int and offset >= 0, '列表起点不能为负数')
    result = sorted(offers(store, topic, muted=muted),key=lambda x:(x['status'] != 'pending', -x['priority'],x['key']))
    page = result[offset:offset+50]
    if details:
        page = [{**item,'title':store.rows[item['id']]['text'][:100]} for item in page]
    return {'items':page, 'more':len(result)>offset+50, 'scheduled':False, 'can_send':False}


def notice(store, ident, cause, revision, topic='common', *, seen=False, until=None, restore=False):
    """Change local attention only. Never touch delivery receipts, deadlines or permissions."""
    from core import timestamp
    require(cause in CAUSES and sum((seen,until is not None,restore))==1, '请选择一种提醒处理方式')
    row = store.row(ident,revision)
    require(row['topic']==topic and store.active(row),'当前主题没有对应的有效事项')
    item = next((i for muted in (False,True) for i in offers(store,topic,muted=muted)
                 if i['id']==ident and i['cause']==cause),None)
    require(item and item['status'] in ('pending','seen','deferred'), '只可处理已到期、未尝试投递的提醒')
    choices = row.get('notices',{}).copy()
    if restore:
        require(item['status'] in ('seen','deferred'), '提醒未隐藏或暂缓已结束')
        del choices[cause]
        status = 'pending'
    else:
        resume_at = None if seen else timestamp(until)
        require(seen or store.now < resume_at < row.get('expires',math.inf), '稍后时间须在当前时间之后、失效之前')
        choice = {'key':item['key'],'until':resume_at}
        require(choices.get(cause)!=choice,'没有变更')
        choices[cause] = choice
        status = 'seen' if seen else 'deferred'
    store.mark(row,notices=choices)
    return {'id':ident,'revision':row['revision'],'cause':cause,'status':status,
            'until':choices.get(cause,{}).get('until'),'schedule_changed':False,'sent':False}


def unresolved(store,offset=0):
    # Keep uncertain receipts discoverable even if the originating watch was removed.
    require(type(offset) is int and offset>=0,'列表起点不能为负数')
    rows = [{'key':k, **v} for k,v in store.state.get('receipts',{}).items()
            if v['status'] in ('reserved','unknown','accepted')]
    rows.sort(key=lambda r:(r['updated'],r['key']))
    return {'items':rows[offset:offset+50], 'more':len(rows)>offset+50, 'retry':False}


@dataclass(frozen=True)
class Policy:
    """Supplied by the trusted host for this call only; never loaded from the vault."""
    topic: str
    zone: str
    expires: float
    quiet_start: int = 22
    quiet_end: int = 8
    minimum: int = 3
    daily_limit: int = 3
    cooldown: int = 1800

    def __post_init__(self):
        ZoneInfo(self.zone)
        require(isinstance(self.topic,str) and self.topic and math.isfinite(self.expires), '授权范围无效')
        for n, lo, hi in [(self.quiet_start,0,23),(self.quiet_end,0,23),(self.minimum,1,5),
                          (self.daily_limit,1,100),(self.cooldown,0,86400)]:
            require(type(n) is int and lo <= n <= hi, '投递限制无效')

    def quiet(self, at):
        hour = datetime.fromtimestamp(at, ZoneInfo(self.zone)).hour
        return (hour - self.quiet_start) % 24 < (self.quiet_end - self.quiet_start) % 24

    def deny(self, store, item, *, reserved=False):
        if store.now >= self.expires or item['priority'] < self.minimum:
            return 'ineligible'
        if self.quiet(store.now):
            return 'quiet'
        previous = [r['at'] for k,r in store.state.get('receipts',{}).items()
                    if r['status'] != 'revoked' and (not reserved or k != item['key'])]
        if previous and max(previous) + self.cooldown > store.now:
            return 'cooldown'
        if sum(t > store.now-86400 for t in previous) >= self.daily_limit:
            return 'budget'


def intent_scope(store, topic, grant):
    """The DSH bridge must opt in separately from recall, even on first use after import."""
    if (not isinstance(grant,dict) or set(grant)!={'topic','expires','allow'} or grant['topic']!=topic
            or type(grant['expires']) not in (float,int) or not store.now < grant['expires'] < 253402300800
            or not isinstance(grant['allow'],list) or not 1<=len(grant['allow'])<=32):
        return frozenset()
    allowed = set()
    for rule in grant['allow']:
        if (not isinstance(rule,dict) or set(rule)!={'id','revision'} or not isinstance(rule['id'],str)
                or not re.fullmatch('[0-9a-f]{16}',rule['id']) or type(rule['revision']) is not int
                or rule['revision']<1):
            return frozenset()
        allowed.add((rule['id'],rule['revision']))
    return frozenset(allowed)


def reserve_hint(store, topic, query, grant):
    """Offer at most one approved occurrence on a human turn, without external IO.

    The trusted host must construct a fresh grant independently of PA data. A
    reservation is NOT a read receipt or authority to suppress a phone alert.
    """
    if not isinstance(grant,dict) or set(grant)!={'topic','zone','expires','allow'} or grant['topic']!=topic:
        return None
    allow = grant['allow']
    if (not isinstance(allow,list) or not 1 <= len(allow) <= 32
            or not isinstance(grant['zone'],str) or not 1 <= len(grant['zone']) <= 80
            or type(grant['expires']) not in (int,float) or not store.now < grant['expires'] < 253402300800
            or not can_interrupt(query)):
        return None
    authorized = set()
    for rule in allow:
        if (not isinstance(rule,dict) or set(rule)!={'id','revision','cause'}
                or not isinstance(rule['id'],str) or not re.fullmatch('[0-9a-f]{16}',rule['id'])
                or type(rule['revision']) is not int or rule['revision']<1 or rule['cause'] not in CAUSES):
            return None
        authorized.add((rule['id'],rule['revision'],rule['cause']))
    try:
        policy = Policy(topic,grant['zone'],grant['expires'],daily_limit=2,cooldown=21600)
    except (ValueError,ZoneInfoNotFoundError,OSError):
        return None
    if policy.quiet(store.now):
        return None
    history = store.state.get('chat_hints',{})
    recent = [at for at in history.values() if at > store.now-86400]
    recent.extend(r['at'] for r in store.state.get('receipts',{}).values()
                  if r['status']!='revoked' and r['at'] > store.now-86400)
    if len(recent)>=policy.daily_limit or (recent and max(recent)+policy.cooldown>store.now):
        return None
    eligible = (i for i in offers(store,topic) if i['status']=='pending' and i['key'] not in history
                and i['priority']>=policy.minimum and (i['id'],i['revision'],i['cause']) in authorized)
    item = min(eligible,key=lambda i:(-i['priority'],CAUSES.index(i['cause']),i['occurrence'],i['id']),default=None)
    if not item:
        return None
    # Reserve alongside 'before' and its event key. On timeout never assume the
    # prompt was shown; the original remains in inbox for manual review.
    store.state.setdefault('chat_hints',{})[item['key']] = store.now
    store.dirty = True
    return {'id':item['id'],'revision':item['revision'],'cause':item['cause'],
            'text':store.rows[item['id']]['text'][:100],'status':'offered','auto_execute':False}


def next_wake(store, policy, authorized_ids, *, cause=None):
    """An advisory UTC timestamp, not a timer. Never invent polling for a watch."""
    previous = sorted(r['at'] for r in store.state.get('receipts',{}).values() if r['status'] != 'revoked')
    earliest = store.now
    if previous:
        earliest = max(earliest,previous[-1]+policy.cooldown)
    if len(previous) >= policy.daily_limit:
        earliest = max(earliest,previous[-policy.daily_limit]+86400)
    if earliest >= policy.expires:
        return None
    best, quiet_until = policy.expires, earliest
    pending = (item for item in offers(store, policy.topic,future=True)
               if item['id'] in authorized_ids and item['status']=='pending' and item['priority'] >= policy.minimum
               and (cause is None or item['cause'] == cause))
    def when(item):
        base = max(earliest,item['occurrence']) if item['cause'] != 'changed' else earliest
        return max(base,item.get('not_before',base))
    for item in sorted(pending,key=when):
        at = max(when(item), quiet_until)
        if at >= best:
            break
        # Traverse UTC minutes, not naive local wall times, across DST jumps and folds.
        for _ in range(48*60):
            if not policy.quiet(at):
                break
            at = (at // 60 + 1) * 60
        else:
            return None
        quiet_until = at
        if at < store.row(item['id']).get('expires',math.inf):
            best = min(best,at)
    return best if best < policy.expires else None


@dataclass(frozen=True)
class Wake:
    """Host-local plan; never persisted as permission in the portable vault."""
    at_ms: int
    key: str
    ident: str
    revision: int
    cause: str
    topic: str


def plan_wake(store, policy, ident, cause):
    """Scope one advisory wake to the authorized occurrence, not every cause of a task."""
    require(cause in CAUSES, '需要指定单项触发原因')
    at = next_wake(store,policy,{ident},cause=cause)
    if at is None:
        return None
    at_ms = math.ceil(at*1000)
    if at_ms/1000 >= min(policy.expires,store.row(ident).get('expires',math.inf)):
        return None
    item = next(i for i in offers(store,policy.topic,future=True) if i['id']==ident and i['cause']==cause)
    return Wake(at_ms,item['key'],ident,item['revision'],cause,policy.topic)


def dispatch_receipt(binding, plan, ticket, receipt, policy, authorize, send, *, now=None):
    """Join inspectWake's observation to an independently trusted local registration.

    No reads or reservations until the host checks the full registration and
    observed message. A matching JSON document is never sufficient on its own.
    """
    at = time.time() if now is None else now
    if not isinstance(ticket,dict) or not isinstance(receipt,dict) or not isinstance(plan,Wake):
        return {'status':'unconfirmed'}
    ticket, receipt = ticket.copy(), receipt.copy()
    delivered = receipt.get('deliveredMs')
    if (receipt.get('status') != 'inbox' or receipt.get('retry') is not False
            or not all(isinstance(ticket.get(k),str) and ticket[k].strip() for k in ('id','sessionId','createdAt'))
            or any(ticket[k] != receipt.get(k) for k in ('id','sessionId'))
            or not isinstance(receipt.get('messageId'),str) or not receipt['messageId'].strip()
            or type(ticket.get('atMs')) is not int or type(receipt.get('atMs')) is not int
            or ticket['atMs'] != plan.at_ms or receipt['atMs'] != plan.at_ms
            or type(delivered) is not int or not plan.at_ms <= delivered <= at*1000):
        return {'status':'unconfirmed'}
    return dispatch_wake(binding,plan,policy,lambda p:authorize(p,ticket.copy(),receipt.copy()),send,now=now)


def dispatch_wake(binding, plan, policy, authorize, send, *, now=None):
    """Trusted embedding only, after it checked the exact scheduler ticket + receipt.

    The live callback must also bind that ticket to this plan, vault and channel.
    An overdue tick is not a waiver of quiet hours, revision checks or revocation.
    """
    from core import transaction
    def permitted():
        try:
            return authorize(plan) is True
        except Exception:
            return False
    if not permitted():
        return {'status':'denied'}
    at = time.time() if now is None else now
    if plan.topic != policy.topic or at >= policy.expires or at * 1000 < plan.at_ms:
        return {'status':'ineligible'}
    require(isinstance(binding,dict) and binding.get('status') == 'bound', '缺少已核验绑定')
    with transaction(expected=binding, now=now) as store:
        item = next((i for i in offers(store,plan.topic) if i['key']==plan.key and i['id']==plan.ident
                     and i['cause']==plan.cause and i['revision']==plan.revision), None)
    if not item:
        return {'status':'stale'}
    return dispatch(binding,item,policy,lambda _:permitted(),send,now=now)


def settle(store, key, status):
    """A positive delivery acknowledgement can follow a lost/queued response."""
    record = store.state.get('receipts',{}).get(key)
    require(record and status in ('accepted','delivered','failed','unknown','revoked'), '回执无效')
    old = record['status']
    if old != status:
        require(old == 'reserved' or old in ('accepted','unknown') and status in ('delivered','failed'),
                '不可覆盖已确认结果')
        record.update(status=status, updated=store.now)
        store.dirty = True
    return {'key':key, 'status':status}


def dispatch(binding, candidate, policy, authorize, send, *, now=None):
    """One explicit attempt by a trusted local embedding. No external IO while locked.

    authorize must be a synchronous, side-effect-free live scope/source check. The host
    must also check revocation at the transport boundary. Never retry an uncertain call.
    """
    from core import transaction
    require(isinstance(binding,dict) and binding.get('status') == 'bound', '缺少已核验绑定')
    key = candidate['key']

    def current(store):
        return next((x for x in offers(store,policy.topic) if x['key'] == key), None)

    def permitted(item):
        try:
            return authorize(dict(item)) is True
        except Exception:
            return False

    # No vault access at all when the host has already denied the event.
    if not permitted(candidate):
        return {'status':'denied'}
    if policy.expires <= (time.time() if now is None else now):
        return {'status':'ineligible'}
    with transaction(expected=binding, now=now) as store:
        receipt = store.state.get('receipts',{}).get(key)
        if receipt:
            return {'status':receipt['status'], 'duplicate':True, 'key':key}
        item = current(store)
        if not item or item != candidate or not permitted(item):
            return {'status':'stale'}
        denied = policy.deny(store, item)
        if denied:
            return {'status':denied}
        store.state.setdefault('receipts',{})[key] = dict(status='reserved',at=store.now,updated=store.now)
        store.dirty = True

    with transaction(expected=binding, now=now) as store:
        item = current(store)
        if (not item or item != {**candidate, 'status':'reserved'} or policy.deny(store,item,reserved=True)
                or not permitted(candidate)):
            return settle(store,key,'revoked')
    try:
        # No personal text, host instructions, event source data or record titles on lock screen.
        status = send({'key':key, 'cause':item['cause'], 'text':'有一项个人事务待核对'})
        if status not in ('accepted','delivered','failed'):
            status = 'unknown'
    except Exception:
        status = 'unknown'
    with transaction(expected=binding, now=now) as store:
        return settle(store,key,status)
