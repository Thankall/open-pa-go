"""GitHub.com-only transport for a dedicated, privately owned PA data repo."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import vault
from vault import require


def command(argv, *, cwd=None, env=None):
    # Never forward subprocess diagnostics (credential helpers can include secrets).
    try:
        proc = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=90, check=False)
    except FileNotFoundError:
        raise ValueError(f'缺少 {argv[0]}，请先安装。GitHub 模式需要 Git 和官方 GitHub CLI (gh)。') from None
    require(proc.returncode == 0, 'GitHub 或 Git 操作失败。请检查 gh auth status、权限、网络、分支和目标目录；若已提交请求请先核对远端。')
    return proc.stdout.decode('utf-8').rstrip('\n')


def api(route, *params):
    return json.loads(command(['gh', 'api', '--hostname', 'github.com', route, *params]))


def account():
    name = api('user')['login']
    require(re.fullmatch(r'[A-Za-z0-9-]+', name), '无法确认当前 GitHub 账号')
    return name


def repo_name(value, user):
    # Accept a GitHub URL or owner/name, never an arbitrary Git transport or credentials.
    raw = value.strip().removeprefix('https://github.com/').removeprefix('git@github.com:')
    raw = raw.removesuffix('/').removesuffix('.git')
    owner, _, name = raw.rpartition('/')
    require('/' not in raw or owner.casefold() == user.casefold(), '请使用当前个人账号下的专用资料库')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', name) and
            not name.lower().endswith('.git') and name.lower() != 'open-pa-go',
            '资料仓库名无效或与程序仓库相同')
    return f'{user}/{name}'


def inspect_repo(full_name):
    repo = api('repos/' + full_name)
    require(repo['full_name'].casefold() == full_name.casefold() and
            repo['owner']['type'] == 'User' and repo['private'] is True and
            repo['visibility'] == 'private' and not repo['fork'] and not repo['archived'] and
            repo['permissions']['push'] is True, '必须是本人可写的独立私有仓库，禁止公开仓库、归档库或 fork')
    return {'repo': repo['full_name'], 'id': repo['id'], 'branch': repo['default_branch']}


def create_repo(full_name):
    repo = api('user/repos', '--method', 'POST', '-f', 'name=' + full_name.split('/')[1],
               '-F', 'private=true', '-F', 'auto_init=true')
    require(repo.get('private') is True and repo['full_name'] == full_name,
            '创建结果不符合预期，未上传资料，先核对 GitHub')
    info = inspect_repo(full_name)
    require(info['id'] == repo['id'], '创建后仓库身份有变化，已停止')
    return info


def url(info):
    return 'https://github.com/' + info['repo'] + '.git'


def git(path, *args, index=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='https', GH_PROMPT_DISABLED='1',
               GIT_NO_REPLACE_OBJECTS='1')
    if index:
        env['GIT_INDEX_FILE'] = str(index)
    return command(['git', '-c', 'credential.helper=', '-c',
                    'credential.https://github.com.helper=!gh auth git-credential',
                    '-c', 'core.hooksPath=/dev/null', '-c', 'http.followRedirects=false',
                    '-c', 'core.fsmonitor=false', '-c', 'submodule.recurse=false',
                    '-c', 'user.name=PA Data', '-c', 'user.email=pa-data@users.invalid',
                    *args], cwd=path, env=env)


def clone(info, dest):
    git(dest.parent, 'clone', '--single-branch', '--no-tags', '--', url(info), str(dest))


def verify_checkout(path, info):
    vault.data_root('git', path)
    keys = git(path, 'config', '--local', '--name-only', '--list').lower().splitlines()
    require(not any(k.startswith(('url.', 'filter.', 'include.', 'includeif.')) for k in keys),
            '专用资料仓库不支持 URL 重写、外部过滤器或额外 Git 配置')
    require(git(path, 'remote', 'get-url', '--all', 'origin') == url(info) and
            git(path, 'remote', 'get-url', '--push', '--all', 'origin') == url(info) and
            git(path, 'ls-remote', '--get-url', url(info)) == url(info), '本地仓库地址与已核对的私有库不符')
    require(git(path, 'symbolic-ref', '--short', 'HEAD') == info['branch'], '必须使用资料仓库默认分支')


def remote_head(path, info):
    result = git(path, 'ls-remote', '--exit-code', '--refs', url(info), 'refs/heads/' + info['branch'])
    return result.split('\t')[0]


def _verified_binding():
    located = vault.locate()
    require(located.get('mode') == 'git', '当前不是 Git 资料库')
    cfg = vault.load(vault.config_file())
    info = cfg.get('github')
    require(info and cfg['space_id'] == located['space_id'] and
            str(Path(cfg['path']) / 'pa-data') == located['root'], '请先通过初始化向导核对并绑定 GitHub 私有库')
    name = repo_name(info['repo'], account())
    require(inspect_repo(name) == info, '资料仓库 ID、账号、可见性或分支已变化')
    path = Path(cfg['path'])
    verify_checkout(path, info)
    require(not any(os.path.lexists(path / '.git' / marker) for marker in
                    ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-apply', 'rebase-merge',
                     'sequencer', 'index.lock', 'info/grafts')),
            'Git 操作尚未结束，请先处理资料仓库状态')
    return path, info, located['space_id']


def _check_filename(filename):
    parts = filename.split('/')
    require(len(parts) > 1 and parts[0] == 'pa-data' and '\\' not in filename and
            all(c.isprintable() for c in filename), '发现非资料目录或不安全路径')
    instructions = {'agents.md', 'agents.local.md', 'claude.md', 'claude.local.md',
                    'gemini.md', 'skill.md', 'copilot-instructions.md'}
    secrets = {'id_rsa', 'id_ed25519', 'id_dsa', 'id_ecdsa', 'credentials.json', 'credentials',
               'secrets.json', 'hosts.yml', 'auth.json'}
    for part in parts[1:]:
        name = part.casefold()
        require(name and not name.startswith('.') and name.rstrip(' .') == name and
                name not in instructions and name not in secrets and
                not name.endswith(('.key', '.pem', '.p12', '.pfx', '.env', '.sqlite', '.sqlite3', '.db')),
                '发现隐藏文件、数据库、工作区指令或疑似凭据，请移出同步区')


def plan_sync():
    path, info, sid = _verified_binding()
    require(not git(path, 'diff', '--cached', '--name-only', '-z'), '存在已暂存文件，请先自行处理')
    head = git(path, 'rev-parse', 'HEAD')
    require(remote_head(path, info) == head, '远端与本地版本不一致，请先核对并手动快进或处理冲突；不会强推')
    # A temporary index captures the exact reviewed tree without staging users' files.
    with tempfile.TemporaryDirectory() as d:
        idx = Path(d) / 'index'
        git(path, 'read-tree', head, index=idx)
        git(path, 'add', '-A', '--', 'pa-data', index=idx)
        tree = git(path, 'write-tree', index=idx)
        changes = git(path, 'diff', '--cached', '--no-renames', '--name-status', '-z', head, index=idx)
        ignored = git(path, 'ls-files', '--others', '--ignored', '--exclude-standard', '-z', '--', 'pa-data', index=idx)
    require(not ignored, '资料库存在被 Git 忽略的文件，需先核对，避免备份不完整')
    parts = changes.rstrip('\0').split('\0') if changes else []
    files = []
    for action, filename in zip(parts[::2], parts[1::2], strict=True):
        require(filename.startswith('pa-data/') and action in ('A','M','D'), '发现非资料目录变更或异常文件类型')
        if action != 'D':
            _check_filename(filename)
        files.append([action, filename])
    if files:
        _check_snapshot(path, tree, sid)
    return {'action': 'sync', 'github': info, 'path': str(path), 'head': head, 'tree': tree,
            'space_id': sid, 'changes': files}


def push(plan):
    require(plan_sync() == plan, '预览后资料或远端已变化，请重新预览')
    path, info = Path(plan['path']), plan['github']
    branch = 'refs/heads/' + info['branch']
    # Commit the previewed tree, not files that may have changed since the preview.
    oid = git(path, 'commit-tree', plan['tree'], '-p', plan['head'], '-m', 'Sync PA vault')
    require(inspect_repo(info['repo']) == info, '上传前私有库校验失败')
    git(path, 'push', '--no-follow-tags', url(info), oid + ':' + branch)
    require(remote_head(path, info) == oid, '推送状态不明，请先核对远端，不要重复提交')
    verify_checkout(path, info)
    require(not git(path, 'diff', '--cached', '--name-only', '-z'), '远端已保存；本地暂存区发生变化，请手动核对')
    git(path, 'update-ref', branch, oid, plan['head'])
    git(path, 'read-tree', oid)
    git(path, 'update-ref', 'refs/remotes/origin/' + info['branch'], oid)
    return {'status': 'synced', 'repo': info['repo'], 'commit': oid, 'files': len(plan['changes'])}


def _clean_for_pull(path):
    # Even ignored files can collide with incoming paths. Do not stash, clean, or reset.
    require(not git(path, '--no-optional-locks', 'status', '--porcelain=v1', '-z',
                    '--ignored', '--untracked-files=all', '--ignore-submodules=none'),
            '接收更新前请先处理本地修改、暂存、未跟踪或忽略文件，不会自动覆盖')
    tracked = git(path, 'ls-files', '-v', '-z').split('\0')
    require(all(not row or row.startswith('H ') for row in tracked),
            '不接受跳过检查或稀疏检出的资料库')
    return git(path, 'rev-parse', '--verify', 'HEAD')


def _check_snapshot(path, target, sid):
    from core import load_state
    # Inspect Git objects before allowing even a temporary checkout. Only materialize
    # pa-data: unrelated files (e.g. an unchanged repository README) do not belong here.
    listing = git(path, 'ls-tree', '-r', '-z', target, '--', 'pa-data')
    require(listing, '远端缺少 pa-data')
    for entry in listing.rstrip('\0').split('\0'):
        meta, filename = entry.split('\t', 1)
        require(meta.startswith('100644 blob '), '资料快照只接受普通非可执行文件')
        _check_filename(filename)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / 'pa-data'
        root.mkdir(mode=0o700)
        index = Path(d) / 'index'
        git(path, 'read-tree', target + ':pa-data', index=index)
        git(path, 'checkout-index', '--all', '--prefix=' + str(root) + '/', index=index)
        require(vault.validate(root) == sid, '远端资料库标识发生变化，拒绝接收')
        load_state(root, sid)


def _check_incoming(path, head, target):
    require(git(path, 'merge-base', head, target) == head, '资料库存在本地提交或分叉，无法仅快进接收')
    # Inspect every incoming commit (including merge parents), not just the net
    # diff. A prohibited file added and then deleted is still part of the history.
    raw = git(path, 'log', '--raw', '-m', '--no-renames', '--format=', '-z', head + '..' + target)
    records = raw.rstrip('\0').split('\0') if raw else []
    for meta, filename in zip(records[::2], records[1::2], strict=True):
        old, new, _, _, action = meta.split()
        require(old in (':000000', ':100644') and new in ('000000', '100644') and
                action in ('A', 'M', 'D'), '拒绝符号链接、可执行文件、子模块或文件类型变更')
        _check_filename(filename)


def plan_pull() -> dict:
    """Inspect a private default branch without updating the user's refs, index or files."""
    path, info, sid = _verified_binding()
    head = _clean_for_pull(path)
    target = remote_head(path, info)
    require(re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', target), '远端默认分支提交无效')
    plan = {'action': 'pull', 'status': 'up_to_date' if head == target else 'preview',
            'github': info, 'path': str(path), 'space_id': sid, 'head': head,
            'target': target, 'changes': []}
    if head == target:
        return plan
    git(path, 'fetch', '--no-tags', '--no-write-fetch-head', '--no-recurse-submodules',
        '--no-auto-maintenance', '--no-write-commit-graph', '--', url(info), 'refs/heads/' + info['branch'])
    _check_incoming(path, head, target)
    _check_snapshot(path, target, sid)
    raw = git(path, 'diff', '--name-status', '--no-renames', '-z', head, target, '--')
    parts = raw.rstrip('\0').split('\0') if raw else []
    for action, filename in zip(parts[::2], parts[1::2], strict=True):
        _check_filename(filename)
        require(action in ('A', 'M', 'D'), '拒绝异常文件变更')
        plan['changes'].append([action, filename])
    return plan


def pull(plan: dict) -> dict:
    """Apply only a previously confirmed, freshly revalidated snapshot."""
    checked = plan_pull()
    require(checked == plan, '接收预览已过期，请重新核对本地与远端')
    path, info, target = Path(checked['path']), checked['github'], checked['target']
    result = {'status': 'up_to_date', 'repo': info['repo'], 'commit': target,
              'files': len(checked['changes'])}
    if checked['status'] == 'up_to_date':
        return result
    require(remote_head(path, info) == target and _verified_binding() == (path, info, checked['space_id']),
            '接收前远端或绑定发生变化，请重新预览')
    require(_clean_for_pull(path) == checked['head'], '本地提交发生变化，请重新预览')
    git(path, 'merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', '--no-edit', target)
    require(git(path, 'rev-parse', 'HEAD') == target and
            vault.validate(path / 'pa-data') == checked['space_id'], '快进后校验异常，请先核对本地资料')
    git(path, 'update-ref', 'refs/remotes/origin/' + info['branch'], target)
    return {**result, 'status': 'pulled'}
