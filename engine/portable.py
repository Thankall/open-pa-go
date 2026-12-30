"""Offline directory snapshots. Checksums detect damage, not forged provenance.

Use trusted, quiescent local storage. Snapshots are plaintext. No file or path
from a manifest is ever executed, imported or even used to select a destination.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import unicodedata

import vault
from vault import require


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


def _digest(path):
    digest = hashlib.sha256()
    tail = b''
    size = 0
    with _open(path) as src:
        while chunk := src.read(128 * 1024):
            block = tail + chunk
            require(not _SECRET.search(block), '检测到疑似明文凭据，已停止')
            tail = block[-256:]
            digest.update(chunk)
            size += len(chunk)
    return {'bytes': size, 'sha256': digest.hexdigest()}


def _inventory(root):
    sid = vault.validate(root)
    entries = {}

    def visit(directory):
        seen = set()
        for child in directory.iterdir():
            key = _name(child.name)
            require(key not in seen, '存在重名或大小写冲突')
            seen.add(key)
            relative = child.relative_to(root).as_posix()
            if stat.S_ISDIR(child.lstat().st_mode):
                entries[relative] = None
                visit(child)
            else:
                entries[relative] = _digest(child)

    visit(root)
    return {'format': 'open-pa-go/1', 'space_id': sid, 'entries': entries}


def _outside(path):
    p = vault.data_root('local', path)
    require(not any((a / 'space.json').exists() or
                    ((a / 'manifest.json').exists() and (a / 'data').exists()) or
                    ((a / 'HEAD').exists() and (a / 'objects').is_dir())
                    for a in p.parents), '不能嵌套在资料库、快照或 Git 仓库中')
    return p


def _transfer(source, destination, restoring):
    source = _outside(source) if restoring else vault.check_location(source)
    dest = _outside(destination)
    vault.separate(source, dest)
    require(not os.path.lexists(dest) and dest.parent.is_dir(), '目标必须不存在且父目录已存在')
    root = source
    if restoring:
        require({item.name for item in source.iterdir()} == {'manifest.json', 'data'},
                '快照目录结构异常')
        root = vault.clean(source / 'data')
    manifest = _inventory(root)
    encoded = (json.dumps(manifest, ensure_ascii=False, sort_keys=True) + '\n').encode()
    if restoring:
        # Match the complete canonical inventory; never trust paths from JSON.
        with _open(source / 'manifest.json') as f:
            require(f.read(len(encoded) + 1) == encoded, '快照清单或内容校验失败')

    dest.mkdir(mode=0o700)  # exclusive; never reuse even an empty existing target
    created = dest.lstat()
    try:
        target = dest if restoring else dest / 'data'
        if not restoring:
            target.mkdir(mode=0o700)
        files = size = 0
        for relative, meta in manifest['entries'].items():
            out = target / relative
            if meta is None:
                out.mkdir(mode=0o700)
                continue
            with _open(vault.clean(root / relative)) as src, _create(out) as dst:
                shutil.copyfileobj(src, dst)
            size += meta['bytes']
            files += 1
        require(_inventory(target) == manifest and _inventory(root) == manifest,
                '复制过程中资料发生变化，已停止')
        if not restoring:
            with _create(dest / 'manifest.json') as f:
                f.write(encoded)
    except BaseException:
        if dest.resolve() == dest and os.path.samestat(dest.lstat(), created):
            shutil.rmtree(dest)
        raise
    return {'status': 'restored' if restoring else 'backed_up', 'destination': str(dest),
            'space_id': manifest['space_id'], 'binding_changed': False, 'files': files, 'bytes': size}


def backup(root: Path, destination: Path) -> dict:
    """Snapshot a local or Git-backed data root to a fresh external folder."""
    return _transfer(root, destination, False)


def restore(source: Path, destination: Path) -> dict:
    """Verify and recover a snapshot into a fresh folder without binding it."""
    return _transfer(source, destination, True)
