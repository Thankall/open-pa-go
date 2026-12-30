"""Offline directory snapshots. Checksums detect damage, not forged provenance.

Use trusted, quiescent local storage. Snapshots are plaintext. No file or path
from a manifest is ever executed, imported or even used to select a destination.
"""
from contextlib import contextmanager
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import unicodedata
import uuid

import vault
from vault import require


MAX_ENTRIES = 50000
MAX_DEPTH = 32
MAX_TOTAL = 8 * 1024**3
MAX_MANIFEST = 16 * 1024**2


_BLOCKED = {
    'agents.md', 'agents.local.md', 'claude.md', 'claude.local.md', 'gemini.md',
    'skill.md', 'autorun.inf', 'id_rsa', 'id_ed25519', 'id_dsa', 'id_ecdsa',
    'credentials', 'credential', 'secrets', 'secret', 'passwords', 'password',
    'tokens', 'token', 'api_key', 'apikey', 'kubeconfig', 'netrc', 'hosts.yml',
}
_EXTENSIONS = set('pem key p12 pfx jks kdbx env sqlite sqlite3 db tmp exe com bat cmd '
                  'ps1 sh bash zsh js vbs py pyc lnk url desktop appimage'.split())
_SECRET = re.compile(
    rb'-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-{5}|gh[pousr]_[a-z0-9]{20}|github[_]pat_[a-z0-9_]{20}'
    rb'|sk-[a-z0-9_-]{20}|AKIA[A-Z0-9]{16}|https?://[^/\s]{1,100}:[^/\s]{1,100}@'
    rb'|\b(?:password|passwd|api[_-]?key|access[_-]?token|refresh[_-]?token|client_secret|'
    rb'token|secret)["\']?\s{0,32}[:=]\s{0,32}["\']?[^\s"\'{}\[\],]{4}', re.I)


def _name(name):
    key = unicodedata.normalize('NFC', name).casefold()
    require(not key.startswith('.') and not key.endswith(('.', ' ')) and
            not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', key) and
            not re.fullmatch(r'con|prn|aux|nul|com[1-9]|lpt[1-9]', key.split('.')[0]),
            '不安全或不便携的文件名')
    require(key not in _BLOCKED and key.split('.')[0] not in _BLOCKED and
            key.split('.')[-1] not in _EXTENSIONS, '拒绝凭据、脚本、指令或临时文件')
    return key


def _open(path):
    before = vault.regular(path)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    stream = os.fdopen(os.open(path, flags), 'rb')
    current = os.fstat(stream.fileno())
    if not os.path.samestat(before, current) or current.st_nlink != 1:
        stream.close()
        raise ValueError('文件在读取时发生变化')
    return stream


def _create(path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')


def _digest(path, budget):
    digest = hashlib.sha256()
    tail = b''
    size = 0
    with _open(path) as src:
        require(os.fstat(src.fileno()).st_size <= budget, '资料超过快照容量')
        while chunk := src.read(128 * 1024):
            block = tail + chunk
            require(not _SECRET.search(block), '检测到疑似明文凭据，已停止')
            tail = block[-256:]
            digest.update(chunk)
            size += len(chunk)
            require(size <= budget, '资料超过快照容量')
    return {'bytes': size, 'sha256': digest.hexdigest()}


def _inspect(root, sid):
    """Read using the running engine, not code or settings from the snapshot."""
    import core
    try:
        state = core.load_state(root, sid, strict=True)
        require(set(state) <= {'schema','space_id','records','events','continuity','suppressed',
                               'corrections','receipts','pins','declined','chat_hints','shelved'},
                '记录库含不支持的扩展')
        # Also reject non-finite numbers and escaped lone surrogates that cannot be saved.
        json.dumps(state, ensure_ascii=False, allow_nan=False).encode('utf8')
        require(all(re.fullmatch('[a-f0-9]{64}', k) and type(v) in (int,float) and math.isfinite(v)
                    for k,v in state['events'].items()), '事件摘要格式不兼容')
        for row in state['records'].values():
            require(type(row['revision']) is int and row['revision'] >= 1 and
                    isinstance(row.get('source',''),str) and
                    all(type(row[k]) in (int,float) and math.isfinite(row[k])
                        for k in ('created','updated','expires','due','cooldown','available') if k in row),
                    '记录版本或时间无效')
        for name in ('记忆.md','事务.md'):
            with _open(root/name) as raw, io.TextIOWrapper(raw,encoding='utf8') as text:
                while text.read(65536):
                    pass
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, IndexError):
        raise ValueError('记录库版本、身份、内容或笔记编码校验失败') from None
    return {'schema':state['schema'], 'records':len(state['records']), 'events':len(state['events']),
            'shelved':len(state.get('shelved',{})),
            'unresolved':sum(v['status'] in ('reserved','unknown') for v in state.get('receipts',{}).values())}


def _entries(root, *, staging=False, legacy=False):
    entries = {}
    total = 0

    def add(child, depth):
        nonlocal total
        require(len(entries) < MAX_ENTRIES, '快照文件数量过多')
        relative = child.relative_to(root).as_posix()
        require(len(relative.encode('utf8')) <= 1024, '快照相对路径过长')
        if stat.S_ISDIR(child.lstat().st_mode):
            entries[relative] = None
            visit(child, depth+1)
        else:
            entries[relative] = _digest(child, MAX_TOTAL-total)
            total += entries[relative]['bytes']

    def visit(directory, depth):
        require(depth <= MAX_DEPTH, '资料子目录过深')
        seen = set()
        with os.scandir(directory) as children:
            for entry in children:
                if staging and directory == root and entry.name == '.pa-incomplete':
                    continue
                key = _name(entry.name)
                require(key not in seen, '存在重名或大小写冲突')
                seen.add(key)
                add(directory/entry.name, depth)

    if legacy:
        require(not any(os.path.lexists(root/name) for name in ('space.json','records.json','.pa-incomplete')),
                '检测到外置库或未完成的复制，不按旧目录迁移')
        # Do not even list the old workspace. No host files or custom rules are imported.
        for name in ('记忆.md','事务.md','记录','资料'):
            mode = (root/name).lstat().st_mode
            require(stat.S_ISREG(mode) if name.endswith('.md') else stat.S_ISDIR(mode), '旧目录结构不完整')
            add(root/name, 0)
    else:
        visit(root, 0)
    return entries


def _inventory(root, *, staging=False):
    entries = _entries(root, staging=staging)
    sid = vault.validate(root, staging=staging)
    return {'format': 'open-pa-go/1', 'space_id': sid, 'entries': entries}


def _outside(path):
    p = vault.data_root('local', path)
    require(not any((a / 'space.json').exists() or
                    ((a / 'manifest.json').exists() and (a / 'data').exists()) or
                    ((a / 'HEAD').exists() and (a / 'objects').is_dir())
                    for a in p.parents), '不能嵌套在资料库、快照或 Git 仓库中')
    return p


def _scan(source, restoring):
    root = source
    if restoring:
        with os.scandir(source) as items:
            require(all(item.name in ('manifest.json','data') for item in items), '快照目录结构异常')
        require((source/'data').is_dir() and (source/'manifest.json').is_file(), '快照缺少资料或清单')
        root = vault.clean(source / 'data')
    manifest = _inventory(root)
    encoded = (json.dumps(manifest, ensure_ascii=False, sort_keys=True) + '\n').encode()
    require(len(encoded) <= MAX_MANIFEST, '快照清单过大')
    if restoring:
        # Match the complete canonical inventory; never trust paths from JSON.
        with _open(source / 'manifest.json') as f:
            require(f.read(len(encoded) + 1) == encoded, '快照清单或内容校验失败')
    info = _inspect(root, manifest['space_id'])
    files = [meta for meta in manifest['entries'].values() if meta is not None]
    info.update(space_id=manifest['space_id'], files=len(files), bytes=sum(m['bytes'] for m in files),
                binding_changed=False, manifest_sha256=hashlib.sha256(encoded).hexdigest())
    return root, manifest, encoded, info


def verify(source: Path) -> dict:
    """Check a snapshot without needing a binding or allocating a recovery directory."""
    return {'status':'verified', **_scan(_outside(source), True)[3]}


def _destination(source, destination):
    dest = _outside(destination)
    vault.separate(source, dest)
    require(not os.path.lexists(dest) and dest.parent.is_dir(), '目标必须不存在且父目录已存在')
    return dest


@contextmanager
def _staging(dest, size, *, snapshot=False):
    require(shutil.disk_usage(dest.parent).free >= size, '可用空间不足，未执行复制')
    dest.mkdir(mode=0o700)  # exclusive; never reuse even an empty existing target
    created = dest.lstat()
    try:
        target = dest / 'data' if snapshot else dest
        if snapshot:
            target.mkdir(mode=0o700)
        marker = target / '.pa-incomplete'
        vault.write_new(marker, 'incomplete\n')
        yield target
        marker.unlink()
    except BaseException:
        if dest.resolve() == dest and os.path.samestat(dest.lstat(), created):
            shutil.rmtree(dest)
        raise


def _copy(root, target, entries):
    for relative, meta in entries.items():
        out = target / relative
        if meta is None:
            out.mkdir(mode=0o700)
            continue
        with _open(vault.clean(root / relative)) as src, _create(out) as dst:
            require(os.fstat(src.fileno()).st_size == meta['bytes'], '源文件大小发生变化')
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())


def _transfer(source, destination, restoring):
    source = _outside(source) if restoring else vault.check_location(source)
    dest = _destination(source, destination)
    root, manifest, encoded, info = _scan(source, restoring)
    with _staging(dest, info['bytes'] + (0 if restoring else len(encoded)), snapshot=not restoring) as target:
        _copy(root,target,manifest['entries'])
        require(_inventory(target,staging=True) == manifest and _inventory(root) == manifest,
                '复制过程中资料发生变化，已停止')
        _inspect(target, manifest['space_id'])
        if not restoring:
            with _create(dest / 'manifest.json') as f:
                f.write(encoded)
                f.flush()
                os.fsync(f.fileno())
    return {'status': 'restored' if restoring else 'backed_up', 'destination': str(dest), **info}


def migrate(source: Path, destination: Path, *, preview=False, confirm=None) -> dict:
    """Copy four explicitly selected legacy roots; never merge, infer facts or bind."""
    require(bool(preview) != bool(confirm), '先预览，再明确确认迁移')
    source = vault.check_location(source)
    dest = _destination(source, destination)
    entries = _entries(source, legacy=True)
    plan = json.dumps(['legacy/1', str(source), str(dest), entries], sort_keys=True).encode()
    require(len(plan) <= MAX_MANIFEST and len(entries) < MAX_ENTRIES, '迁移清单过大')
    token = hashlib.sha256(plan).hexdigest()
    files = [m for m in entries.values() if m is not None]
    result = {'source':str(source), 'destination':str(dest), 'files':len(files),
              'bytes':sum(m['bytes'] for m in files), 'binding_changed':False}
    if preview:
        return {**result,'status':'preview','confirm':token,
                'scope':'仅复制记忆.md、事务.md、记录/、资料/；不导入其他文件、不生成结构化记录。'}
    require(confirm == token, '迁移来源、内容或目标发生变化，请重新预览')
    sid = str(uuid.uuid4())
    with _staging(dest, result['bytes'] + 128) as target:
        _copy(source,target,entries)
        vault.write_new(target/'space.json', {'schema':1,'space_id':sid})
        copied = _inventory(target,staging=True)
        copied['entries'].pop('space.json')
        require(copied['space_id'] == sid and copied['entries'] == entries == _entries(source,legacy=True),
                '迁移期间内容发生变化')
        _inspect(target,sid)
    return {**result,'status':'migrated','space_id':sid,'records':0}


def backup(root: Path, destination: Path) -> dict:
    """Snapshot a local or Git-backed data root to a fresh external folder."""
    return _transfer(root, destination, False)


def restore(source: Path, destination: Path) -> dict:
    """Verify and recover a snapshot into a fresh folder without binding it."""
    return _transfer(source, destination, True)
