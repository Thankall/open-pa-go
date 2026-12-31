"""Local PA vault binding. No network, credential storage or Git mutations."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import uuid


WORKSPACE = Path(__file__).resolve().parents[1]
FILES = {'记忆.md': '# 共同记忆\n', '事务.md': '# 共同事务\n',
         '记录/说明.md': '# 主题记录\n', '资料/说明.md': '# 私人资料\n'}


def require(condition, error):
    if not condition:
        raise ValueError(error)


def clean(path):
    p = Path(path).expanduser()
    require(p.is_absolute() and '..' not in p.parts, '请使用本机绝对路径，不能使用 URL 或 ..')
    require(p.resolve() == p, '不支持符号链接或路径别名')
    return p


def separate(a, b):
    require(not (a.is_relative_to(b) or b.is_relative_to(a)), '程序、配置与个人库不能相同或互相嵌套')


def checkout(path):
    for directory in (path, *path.parents):
        if os.path.lexists(directory / '.git'):
            return directory
    return None


def config_file():
    base = clean(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    d = clean(base / 'pa-vault')
    separate(d, WORKSPACE)
    require(checkout(d) is None, '本机绑定不能保存在 Git 工作树内')
    key = hashlib.sha256(os.fsencode(WORKSPACE)).hexdigest()
    return d / (key + '.json')


def check_location(path):
    p = clean(path)
    separate(p, WORKSPACE)
    separate(p, config_file().parent)
    return p


def data_root(mode, path):
    p = check_location(path)
    if mode == 'local':
        require(checkout(p) is None, '本地目录位于 Git 工作树内，请改用独立目录或 git 模式')
        return p
    require(mode == 'git', '不支持的存储类型')
    require((p / '.git').is_dir() and not (p / '.git').is_symlink(), '需要普通独立 Git 仓库根目录')
    require(checkout(p.parent) is None, '不接受嵌套仓库')
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0')
    check = subprocess.run(['git', '-C', str(p), 'rev-parse', '--show-toplevel'],
                           capture_output=True, env=env, timeout=5, check=False)
    require(check.returncode == 0 and check.stdout == os.fsencode(p) + b'\n', 'Git 工作树校验失败')
    return clean(p / 'pa-data')


def regular(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, '拒绝链接、特殊文件或多重硬链接')
    return st


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), 'JSON 含重名字段')
    return fields


def load(path):
    require(regular(path).st_size < 8192, '配置或库标识过大')
    value = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique_fields)
    require(isinstance(value, dict) and type(value.get('schema')) is int and value['schema'] == 1,
            '未知配置或资料库版本')
    return value


def binding_stamp():
    """Local continuity guard, including rebinding the same restored space."""
    cfg = config_file()
    stamp = regular(cfg)
    data = [load(cfg),stamp.st_dev,stamp.st_ino,stamp.st_ctime_ns]
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()


def save_local(feature, obj, expected):
    """Replace only a known local feature file; caller holds the vault lock."""
    require(feature in ('schedule','recovery'),'不支持的本机设置')
    path = config_file().with_suffix('.'+feature+'.json')
    payload = json.dumps(obj,ensure_ascii=False,allow_nan=False).encode()
    limit = 1024*1024 if feature=='schedule' else 8191
    require(len(payload)<=limit,'本机配置或检查历史过大，停止操作')
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.'+feature+'-',delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            require(binding_stamp()==expected,'绑定已变更，请重新核对')
            if os.path.lexists(path):
                regular(path)
            os.replace(tmp,path)
        finally:
            tmp.unlink(missing_ok=True)


def write_new(path, value):
    with path.open('x', encoding='utf-8') as f:
        f.write(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def validate(root, *, staging=False):
    require(root.is_dir(), '资料库不可用；请检查挂载或路径')
    require(staging or not os.path.lexists(root / '.pa-incomplete'), '复制未完成，不可使用此目录')
    meta = load(root / 'space.json')
    sid = meta.get('space_id')
    require(isinstance(sid, str) and str(uuid.UUID(sid)) == sid, '无效的资料库标识')
    def failed(exc):
        raise exc
    for parent, dirs, names in os.walk(root, onerror=failed, followlinks=False):
        for name in dirs + names:
            require(name.casefold() not in {'.git', 'agents.md', 'agents.local.md', 'claude.md', 'claude.local.md'},
                    '库内不应包含嵌套仓库或工作区指令')
        for name in dirs:
            require(not (Path(parent) / name).is_symlink(), '库内目录不能是符号链接')
        for name in names:
            regular(Path(parent) / name)
    for name in ('记忆.md', '事务.md'):
        regular(root / name)
    for name in ('记录', '资料'):
        require((root / name).is_dir(), '缺少记录或资料目录')
    return sid


def locate():
    cfg = config_file()
    if not os.path.lexists(cfg):
        return {'status': 'unbound'}
    conf = load(cfg)
    require(conf.get('workspace') == str(WORKSPACE), '工作区标识不匹配')
    root = data_root(conf['mode'], conf['path'])
    sid = validate(root)
    require(sid == conf['space_id'], '资料库已经变更，请停止并核对身份')
    return {'status': 'bound', 'mode': conf['mode'], 'space_id': sid, 'root': str(root)}


def initialize(mode, path):
    root = data_root(mode, path)
    root.mkdir(mode=0o700, exist_ok=True)
    require(not any(root.iterdir()), '仅可初始化空目录；已有资料库请使用 bind')
    for name, text in FILES.items():
        dest = root / name
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        write_new(dest, text)
    write_new(root / 'space.json', {'schema': 1, 'space_id': str(uuid.uuid4())})
    return validate(root)


def bind(mode, path, *, github=None):
    cfg = config_file()
    require(not os.path.lexists(cfg), '已绑定；必须先显式解绑才能切换')
    sid = validate(data_root(mode, path))
    cfg.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    config = {'schema': 1, 'workspace': str(WORKSPACE), 'mode': mode,
              'path': str(clean(path)), 'space_id': sid}
    if github is not None:
        config['github'] = github
    write_new(cfg, config)
    return {'status': 'bound', 'mode': mode, 'space_id': sid}


def run(args):
    cfg = config_file()
    if args.command in ('status', 'locate'):
        result = locate()
        if args.command == 'status':
            return {k: v for k, v in result.items() if k in ('status', 'mode')}
        require(result['status'] == 'bound', '未绑定；不回退到旧目录')
        return result
    if args.command == 'unbind':
        if os.path.lexists(cfg):
            require(load(cfg).get('workspace') == str(WORKSPACE), '工作区标识不匹配')
            cfg.unlink()  # Only the known, verified host binding. Never touch the vault.
        return {'status': 'unbound'}
    if args.command == 'init':
        sid = initialize(args.mode, args.path)
        return {'status': 'initialized', 'space_id': sid, 'binding_changed': False}
    return bind(args.mode, args.path)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for command in ('init', 'bind'):
        p = commands.add_parser(command)
        p.add_argument('mode', choices=('local', 'git'))
        p.add_argument('path', help='本机绝对目录；git 模式传入已克隆的仓库根目录')
    for command in ('locate', 'status', 'unbind'):
        commands.add_parser(command)
    try:
        print(json.dumps(run(parser.parse_args()), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired) as e:
        message = str(e) if type(e) is ValueError else '检查目录、绑定配置、文件权限和 Git 可用性'
        print(json.dumps({'status': 'error', 'error': message}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
