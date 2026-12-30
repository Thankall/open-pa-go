"""Local lexical retrieval. The disposable index contains no copies on disk."""
from collections import defaultdict
from heapq import nlargest
import math
import re
import unicodedata

from vault import require


TYPES = ('fact', 'episode', 'prospective', 'procedure', 'preference', 'decision', 'idea', 'inference')
FACETS = ('interest', 'habit', 'preference', 'decision', 'need', 'fact')
RECALLABLE = {'profile', 'memory', 'knowledge', 'lesson', 'skill', 'goal', 'task'}
DEFAULTS = {'profile':'preference', 'lesson':'procedure', 'skill':'procedure', 'archive':'episode',
            'goal':'prospective', 'task':'prospective', 'intent':'prospective', 'watch':'prospective'}
HALF_LIFE = {'episode':30, 'idea':14, 'preference':180, 'procedure':365, 'decision':365}


def norm(value):
    return unicodedata.normalize('NFKC', value).strip().casefold()


def terms(value):
    value = norm(value)
    tokens = set(re.findall(r'[a-z0-9_]+', value))
    for part in re.findall(r'[\u3400-\u9fff]+', value):
        tokens.update(part[i:i+2] for i in range(len(part)-1))
    return tokens


def classify(value):
    """Conservative, single-sentence extraction. Never creates a task or an active fact."""
    if not 3 <= len(value) <= 500 or re.search(r'[\n\r?？「」“”`]|^(?:不要|别|取消|假设)', value):
        return None
    for prefix, category in [
        (r'我(?:喜欢|偏好|习惯)|i prefer\b', 'preference'),
        (r'我(?:决定|已决定)|i decided\b', 'decision'),
        (r'我(?:在考虑|想试试|也许想)|i might\b', 'idea'),
        (r'我今天(?:完成|遇到)|今天我(?:完成|遇到)', 'episode'),
        (r'下次我(?:需要|应该)', 'prospective'),
        (r'(?:请)?记住(?:步骤|流程)', 'procedure'),
        (r'(?:请)?记住|remember\b', 'fact'),
    ]:
        if re.fullmatch('(?:' + prefix + r')\s*[:：]?\s*\S.{0,498}', value, re.I):
            return category
    return None


def category(row):
    return row.get('category', DEFAULTS.get(row['kind'], 'fact'))


def importance(row, now):
    age = max(0, now - row['updated']) / 86400
    recency = 2 ** (-age / HALF_LIFE.get(category(row), 120))
    return row.get('importance', 3) * 0.4 + recency


def validate(state):
    # Shelved records live outside the retrieval corpus, including its index.
    # No model-facing path should need to interpret a visibility flag on a hit.
    shelf = state.get('shelved',{})
    require(isinstance(shelf,dict),'搁置区格式无效')
    for ident,row in shelf.items():
        require(isinstance(row,dict) and ident not in state['records'] and row.get('id')==ident
                and re.fullmatch('[0-9a-f]{16}',ident) and row.get('kind') in ('memory','profile','knowledge')
                and row.get('state')=='pending' and type(row.get('revision')) is int and row['revision']>0
                and isinstance(row.get('text'),str) and isinstance(row.get('topic'),str)
                and isinstance(row.get('source',''),str) and 'related' not in row
                and (row['kind']!='profile' or isinstance(row.get('key'),str))
                and type(row.get('updated')) in (float,int) and math.isfinite(row['updated'])
                and ('expires' not in row or type(row['expires']) in (float,int) and math.isfinite(row['expires'])),
                '搁置记录无效')
    for row in state['records'].values():
        if not any(k in row for k in ('importance','category','facet','related','key')):
            continue
        rank = row.get('importance', 3)
        require(type(rank) is int and 1 <= rank <= 5 and category(row) in TYPES, '无效记忆类别或重要度')
        require(category(row) != 'inference' or row['state'] != 'active', '推测不能作为已确认事实')
        require('facet' not in row or (row['kind'] == 'profile' and row['facet'] in FACETS), '画像维度无效')
        require('key' not in row or isinstance(row['key'], str), '记忆键无效')
        links = row.get('related', [])
        require(isinstance(links, list) and len(links) <= 8 and all(
            isinstance(k, str) and k != row['id'] and k in state['records'] and
            state['records'][k]['topic'] == row['topic'] for k in links), '关联记忆无效')
    for field in ('suppressed','declined'):
        markers = state.get(field, {})
        require(isinstance(markers, dict) and all(re.fullmatch('[a-f0-9]{64}', k) for k in markers),
                '遗忘或拒绝标记无效')


def fingerprint(topic, value):
    from core import digest
    return digest(topic + '\0' + norm(value))


def suppress(store, row, *, remove_duplicates=True):
    if row['kind'] not in ('memory', 'profile', 'knowledge', 'lesson', 'archive'):
        return
    blocked = store.state.setdefault('suppressed', {})
    blocked[fingerprint(row['topic'], row['text'])] = store.now
    if 'key' in row:
        blocked[fingerprint(row['topic'], row['key'] + ': ' + row['text'])] = store.now
    if not remove_duplicates:
        return
    for other in store.rows.values():
        if other is not row and other['topic'] == row['topic'] and other['state'] == 'pending' and (
                other['kind'] == row['kind'] and norm(other['text']) == norm(row['text'])):
            store.mark(other, state='cancelled', text='[removed]')


def excluded(store, topic, value):
    markers = store.state.get('suppressed', {})
    return bool(markers) and any(fingerprint(t, value) in markers for t in {topic, 'common'})


def shelf(store,topic='common',offset=0):
    """Metadata only, even on the local CLI. A shelf is not a secret store."""
    require(type(offset) is int and offset>=0,'列表起点不能为负数')
    rows = [row for row in store.state.get('shelved',{}).values() if row['topic']==topic]
    rows.sort(key=lambda r:(-r['updated'],r['id']))
    return {'topic':topic,'total':len(rows),'items':[
        {k:r[k] for k in ('id','revision','kind','updated')} for r in rows[offset:offset+20]]}


def shelve(store,ident,revision,topic='common'):
    row = store.row(ident,revision)
    require(row['topic']==topic and row['kind'] in ('memory','profile','knowledge')
            and row['state'] in ('active','pending'),'只能搁置本主题的记忆、画像或知识')
    from continuity import invalidate
    invalidate(store,row,retire=True)
    suppress(store,row,remove_duplicates=False)
    detach(store,ident)
    row.pop('related',None)
    store.mark(row,state='pending')
    store.state.setdefault('shelved',{})[ident] = store.rows.pop(ident)
    store.index = None
    return {'id':ident,'revision':row['revision'],'state':'shelved','deleted':False}


def unshelve(store,ident,revision,topic='common',*,forget=False):
    shelf = store.state.get('shelved',{})
    row = shelf.get(ident)
    require(row and row['topic']==topic and row['revision']==revision,'请核对搁置记录的主题、标识和版本')
    if forget:
        del shelf[ident]
        store.dirty = True
        return {'forgotten':ident,'scope':'仅此搁置记录，不含其他副本'}
    require(row.get('expires',math.inf)>store.now,'记录已过期，不能重新提案')
    store.rows[ident] = shelf.pop(ident)
    store.mark(row,state='pending')
    store.index = None
    return {'id':ident,'revision':row['revision'],'state':'pending','approved':False}


def shadowed(store, topic):
    """Prefer a live topic-specific value over the common value for the same typed key.

    Return both record IDs and exact legacy lines so links and fallback notes
    cannot accidentally reintroduce a conflicting global preference. No writes.
    """
    if topic == 'common':
        return frozenset(), frozenset()
    cache = store.shadow_cache
    if cache and cache[:2] == (topic,store.now):
        return cache[2:]
    keys = {(r['kind'],norm(r['key'])) for r in store.rows.values()
            if 'key' in r and r['topic']==topic and store.active(r)}
    ids, lines = set(), set()
    if keys:
        for r in store.rows.values():
            if (r['topic']=='common' and 'key' in r and store.active(r)
                    and (r['kind'],norm(r['key'])) in keys):
                ids.add(r['id'])
                lines.update((norm(r['text']),norm(r['key']+': '+r['text'])))
    store.shadow_cache = (topic,store.now,frozenset(ids),frozenset(lines))
    return store.shadow_cache[2:]


def conflict(store, row):
    if 'key' not in row:
        return None
    return next((r for r in store.rows.values() if r['id'] != row.get('id') and
                 r['kind'] == row['kind'] and r['topic'] == row['topic'] and
                 r.get('key') == row['key'] and store.active(r)), None)


def categorize(store, ident, revision, kind, key, *, facet=None, importance=None):
    """File an existing proposal without copying, approving or overwriting anything."""
    from core import text
    row = store.row(ident,revision)
    require(row['state']=='pending' and row.get('expires',math.inf)>store.now
            and row['kind'] in ('memory','profile','knowledge') and category(row)!='inference',
            '只能整理未过期、非推测的记忆、画像或知识候选')
    require(kind in ('memory','profile','knowledge') and (facet is None or kind=='profile' and facet in FACETS),
            '画像维度只能用于画像候选')
    require(importance is None or type(importance) is int and 1 <= importance <= 5,'重要程度必须为 1–5')
    changes = {'kind':kind,'key':norm(text(key,80)),'category':category(row)}
    if importance is not None:
        changes['importance'] = importance
    if kind=='profile':
        changes['facet'] = facet or row.get('facet','preference')
    require(any(row.get(k)!=v for k,v in changes.items()),'没有变更')
    if kind!='profile':
        row.pop('facet',None)
    store.mark(row,**changes)
    current = conflict(store,row)
    decision = 'approve'
    if current:
        decision = 'cancel' if norm(current['text'])==norm(row['text']) else 'resolve'
    return {'id':ident,'revision':row['revision'],'kind':row['kind'],'key':row['key'],'state':'pending',
            'current':{'id':current['id'],'revision':current['revision']} if current else None,
            'next':decision}


def combine(store, ident, revision, current, expected):
    """Explicitly accept a conflicting proposed correction with CAS on both sides."""
    row = store.row(ident, revision)
    old = store.row(current, expected)
    require(row['state'] == 'pending' and row.get('expires', math.inf) > store.now
            and category(row) != 'inference' and conflict(store, row) is old, '不是可替换的同键候选')
    require(norm(old['text']) != norm(row['text']), '内容相同，无需更正')
    suppress(store, old)
    for field in ('expires', 'facet', 'category', 'importance'):
        if field in row:
            old[field] = row[field]
    detach(store, ident)
    del store.rows[ident]
    store.index = None
    return store.mark(old, text=row['text'], source='user:confirmed', evidence=row.get('evidence', 'manual'))


def detach(store, ident):
    for row in store.rows.values():
        if ident in row.get('related', ()):
            store.mark(row, related=[k for k in row['related'] if k != ident])


def link(store, ident, revision, target, remove=False):
    row = store.row(ident, revision)
    other = store.row(target)
    require(row['kind'] in RECALLABLE and other['kind'] in RECALLABLE and row['topic'] == other['topic']
            and ident != target and (remove or store.active(row) and store.active(other)), '只能关联同主题的有效记录')
    links = set(row.get('related', []))
    if remove:
        links.discard(target)
    else:
        links.add(target)
    require(len(links) <= 8, '每条记录最多关联八条')
    return store.mark(row, related=sorted(links))


def organize(store, topic):
    groups = defaultdict(list)
    result = {'duplicates':[], 'conflicts':[], 'expired':[]}
    for row in store.rows.values():
        if row['topic'] != topic or row['state'] not in ('active', 'pending'):
            continue
        if row.get('expires', math.inf) <= store.now:
            result['expired'].append(row['id'])
            continue
        if row['kind'] not in RECALLABLE:
            continue
        key = (row['kind'], row.get('key'), category(row), norm(row['text']))
        groups[key].append(row['id'])
        if row['state'] == 'pending' and (old := conflict(store, row)):
            result['conflicts'].append({'current':old['id'], 'proposal':row['id']})
    result['duplicates'] = [ids[:10] for ids in groups.values() if len(ids) > 1]
    return {k:v[:20] for k,v in result.items()}


class Index:
    """Lazy per-snapshot inverted index. Validate all hits against authoritative rows."""
    def __init__(self, rows):
        self.words = defaultdict(set)
        self.bodies = {}
        self.fallback = set()
        budget = 250000
        for ident, row in rows.items():
            body = norm(row.get('key', '') + ' ' + row['text'])
            self.bodies[ident] = body
            if budget <= 0:
                self.fallback.add(ident)
                continue
            keys = terms(body)
            for key in keys:
                self.words[key].add(ident)
            budget -= len(keys)

    def candidates(self, queries):
        # Preserve substring matches (including partial ASCII words) even without a token hit.
        matches = set(self.fallback)
        for q in queries:
            for key in terms(q):
                matches.update(self.words.get(key, ()))
            if not re.search(r'[\u3400-\u9fff]{2}', q):
                matches.update(k for k,v in self.bodies.items() if q in v)
        return matches


def search(store, query, kind, topic, limit, state, expand=(), *, offset=0):
    from core import text
    require(type(limit) is int and 1 <= limit <= 50, '返回数量应为 1–50')
    require(type(offset) is int and offset >= 0,'列表起点不能为负数')
    require(isinstance(expand, (list, tuple)) and len(expand) <= 4, '最多提供四个扩展词')
    queries = [norm(text(query))] + [norm(text(q, 64)) for q in expand] if query else []
    if queries and store.index is None and store.queried:
        store.index = Index(store.rows)
    if queries:
        store.queried = True
    candidates = store.index.candidates(queries) if queries and store.index else store.rows
    hidden = shadowed(store,topic)[0] if state=='active' else ()
    tokens = [terms(q) for q in queries]
    # For a single Chinese bigram the substring test is already exhaustive.
    simple = len(queries) == 1 and bool(re.fullmatch(r'[\u3400-\u9fff]{1,2}', queries[0]))

    def scored():
        for ident in candidates:
            if ident in hidden:
                continue
            row = store.rows[ident]
            if row['topic'] not in ('common',topic) or (row['kind'] != kind if kind else row['kind'] not in RECALLABLE):
                continue
            if state != 'all' and (not store.active(row) if state == 'active' else row['state'] != state):
                continue
            score = 0
            if queries:
                body = store.index.bodies[ident] if store.index else norm(row.get('key', '') + ' ' + row['text'])
                if queries[0] in body:
                    score = 24 + len(queries[0]) / max(1,len(body))
                elif simple:
                    continue
                elif any(q in body for q in queries[1:]):
                    score = 19
                else:
                    # One-shot CLI queries need not allocate a full positional index.
                    if not store.index and not any(t in body for keys in tokens for t in keys):
                        continue
                    words = terms(body)
                    score = min(14, max(len(words & t) for t in tokens))
                if not score:
                    continue
                score += importance(row, store.now) + (0.5 if row['topic'] == topic else 0)
            yield score, row['updated'], ident
    if offset >= len(candidates):
        return []
    return [store.rows[i] for _,_,i in nlargest(offset+limit,scored())[offset:]]
