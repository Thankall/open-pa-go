"""Interactive and agent-friendly onboarding for open-pa-go."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import private_github as github
import vault
from vault import require


def preview(action, path, repo=None):
    if action == 'pull':
        return github.plan_pull()
    if action == 'sync':
        return github.plan_sync()
    require(not os.path.lexists(vault.config_file()), '已有绑定，请先检查 status；不会自动切换资料库')
    dest = vault.check_location(path)
    require(dest.parent.is_dir() and (not dest.exists() or dest.is_dir()), '需要已有父目录和有效的目录路径')
    plan = {'action': action, 'path': str(dest)}
    if action == 'local':
        root = vault.data_root('local', dest)
    elif action == 'git':
        root = vault.data_root('git', dest)
    else:
        require(vault.checkout(dest.parent) is None, '目标位置不能嵌套在 Git 工作树内')
        empty = not dest.exists() or not any(dest.iterdir())
        require(action != 'create' or empty, '新建私有库需要空的本地工作目录')
        user = github.account()
        full = github.repo_name(repo, user)
        plan.update(account=user, repo=full, visibility='private', clone=empty)
        if action == 'create':
            plan.update(initialize=True, upload='仅创建 GitHub 默认 README 和本地空模板；资料需单独确认同步')
            return plan
        info = github.inspect_repo(full)
        plan['github'] = info
        if empty:
            plan.update(initialize=False, purpose='克隆并绑定已有资料；不会在缺少资料时自动建库')
            return plan
        github.verify_checkout(dest, info)
        root = vault.data_root('git', dest)
    if root.is_dir() and (root / 'space.json').is_file():
        plan.update(initialize=False, space_id=vault.validate(root))
    else:
        require(action != 'restore', '仓库没有可恢复的 pa-data；请核对分支和旧设备是否已同步')
        require(not root.exists() or (root.is_dir() and not any(root.iterdir())), '资料目录非空且没有有效标识，拒绝覆盖')
        plan['initialize'] = True
    return plan


def apply_plan(plan):
    action = plan['action']
    if action in ('pull','sync'):
        import core
        binding = core.bound()
        require(binding['mode']=='git' and binding['space_id']==plan['space_id'] and
                Path(binding['root'])==Path(plan['path'])/'pa-data', '绑定变化，停止同步')
        with core.locked(Path(binding['root'])):
            return github.pull(plan) if action == 'pull' else github.push(plan)
    require(preview(action, plan['path'], plan.get('repo')) == plan, '配置或身份已变化，请重新预览')
    dest = Path(plan['path'])
    info = plan.get('github')
    if action == 'create':
        info = github.create_repo(plan['repo'])
    if info:
        if plan['clone']:
            github.clone(info, dest)
        github.verify_checkout(dest, info)
        require(github.inspect_repo(plan['repo']) == info, '远端身份发生变化，停止绑定')
        if not plan['initialize']:
            require((dest / 'pa-data' / 'space.json').is_file(), '没有可恢复的 pa-data；保留本地副本，不自动初始化')
    mode = 'local' if action == 'local' else 'git'
    if plan['initialize']:
        vault.initialize(mode, dest)
    result = vault.bind(mode, dest, github=info)
    if info:
        result.update(repo=info['repo'], sync='请运行 sync 预览；本次没有上传个人文件')
    return result


def fingerprint(plan):
    data = json.dumps([str(vault.WORKSPACE), plan], sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:16]


def ask(label, default):
    return input(f'{label} [{default}]：').strip() or default


def guide(args):
    if not args.action:
        if os.path.lexists(vault.config_file()):
            return {'status': vault.locate()['status'], 'message': '已绑定，不重复初始化。'}
        print('程序目录：', vault.WORKSPACE)
        print('1 本地文件夹（新建或恢复）  2 已有本地 Git 工作树\n'
              '3 从本人 GitHub 私有资料仓库恢复  4 创建 GitHub 私有资料仓库  0 退出')
        choice = ask('选择保存方式', '1')
        if choice == '0':
            return {'status': 'cancelled'}
        args.action = {'1':'local', '2':'git', '3':'restore', '4':'create'}.get(choice)
        require(args.action, '未知选项')
        if args.action in ('restore','create'):
            args.repo = ask('资料仓库名或 GitHub 地址（勿输入密码和令牌）', 'open-pa-go-data')
        folder = 'PA-data' if args.action == 'local' else 'private-pa-repo'
        args.path = ask('本机保存路径（程序目录之外的绝对路径）', str(Path.home() / folder))
    if args.action in ('sync','pull'):
        require(not args.repo and not args.path, '同步只能使用已绑定的私有库')
    else:
        require(args.path, '需要 --path 保存位置')
        require(bool(args.repo) == (args.action in ('create','restore')), '仅 create 和 restore 需要 --repo')
    plan = preview(args.action, args.path, args.repo)
    if args.action == 'pull' and plan.get('status') == 'up_to_date':
        return {'status':'up_to_date','repo': plan['github']['repo']}
    if args.action == 'sync' and not plan['changes']:
        return {'status': 'up_to_date', 'repo': plan['github']['repo']}
    token = fingerprint(plan)
    if not args.confirm:
        result = {'status':'preview', 'plan':plan, 'confirm':token}
        if not sys.stdin.isatty() or args.preview:
            return result
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        if args.action in ('create','sync'):
            print('私有仓库不是加密存储，历史版本可能永久保留。请确认账号、仓库及变更范围。')
        if input('确认执行请输入 yes；其他输入取消：').strip().lower() != 'yes':
            return {'status':'cancelled'}
    else:
        require(args.confirm == token, '预览不匹配或已变化，未执行。请重新预览')
    return apply_plan(plan)


def main(argv=None):
    os.umask(0o077)
    cli = argparse.ArgumentParser(description='open-pa-go 初始化向导；无参数进入交互，非终端默认只预览。',
                                  epilog='绑定后使用 pa.py init continuity 配置身份恢复，pa.py init schedule 配置调度。')
    cli.add_argument('action', nargs='?', choices=['local','git','create','restore','sync','pull'])
    cli.add_argument('--path', help='资料库本机路径，不是程序目录')
    cli.add_argument('--repo', help='本人 GitHub 资料库的仓库名或 HTTPS 地址')
    group = cli.add_mutually_exclusive_group()
    group.add_argument('--preview', action='store_true', help='仅显示计划及确认标识')
    group.add_argument('--confirm', help='确认已核对的预览标识')
    args = cli.parse_args(argv)
    try:
        if not args.action and not sys.stdin.isatty():
            require(not (args.confirm or args.path or args.repo), '请指定初始化方式')
            result = {'status':vault.locate()['status'], 'options':['local','git','restore','create'],
                      'guide':'engine/docs/05-初始化与同步.md'}
        else:
            result = guide(args)
        if result.get('status') == 'bound':
            # Never turn successful binding into a failed / retryable operation
            # just because optional host discovery is unavailable.
            try:
                import recovery
                result['continuity'] = recovery.onboarding()
            except (ImportError,OSError,ValueError,KeyError,RuntimeError,TypeError):
                result['continuity'] = {'status':'check','command':'pa.py init continuity','automatic_verified':False}
            try:
                import native_schedule
                result['schedule'] = native_schedule.onboarding()
            except (ImportError,OSError,ValueError,KeyError,RuntimeError,TypeError):
                result['schedule'] = {'status':'check','next':'pa.py init schedule','retry_create':False}
        print(json.dumps(result, ensure_ascii=False))
    except (EOFError, KeyboardInterrupt):
        print('已中断；如已提交网络请求，请先核对仓库。', file=sys.stderr)
        return 130
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
        error = str(exc) if type(exc) is ValueError else '无法完成操作；请检查路径、GitHub 登录及远端状态，不要盲目重试'
        print(json.dumps({'status':'error','error':error}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
