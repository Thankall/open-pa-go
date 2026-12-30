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
               GIT_CONFIG_NOSYSTEM='1', GIT_ALLOW_PROTOCOL='https', GH_PROMPT_DISABLED='1')
    if index:
        env['GIT_INDEX_FILE'] = str(index)
    return command(['git', '-c', 'credential.helper=', '-c',
                    'credential.https://github.com.helper=!gh auth git-credential',
                    '-c', 'core.hooksPath=/dev/null', '-c', 'http.followRedirects=false',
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


def plan_sync():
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
    require(not any((path / '.git' / marker).exists() for marker in
                    ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-apply', 'rebase-merge', 'index.lock')),
            'Git 操作尚未结束，请先处理资料仓库状态')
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
        item = Path(filename)
        require(item.parts[0] == 'pa-data' and action in ('A','M','D'), '发现非资料目录变更或异常文件类型')
        if action != 'D':
            require(not any(s.startswith('.') for s in item.parts) and
                    item.suffix.lower() not in {'.key','.pem','.p12','.pfx','.env','.sqlite','.sqlite3','.db'} and
                    item.name.lower() not in {'id_rsa','id_ed25519','credentials.json'}, '发现隐藏文件、数据库或疑似凭据，请移出同步区')
        files.append([action, filename])
    return {'action': 'sync', 'github': info, 'path': str(path), 'head': head, 'tree': tree,
            'space_id': located['space_id'], 'changes': files}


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
