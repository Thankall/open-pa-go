# open-pa-go

可迁移的个人助理工作区。助理可以升级，记忆能单独带走。

将程序与个人记忆分开维护。这个仓库包含工作区规则、外置资料库绑定器、设计文档与离线实验，不含用户记忆、附件、凭据和设备绑定。

## 用一句话初始化

在一个新的空白工作区，向支持 Git 和本地命令的助理发送：

> 请从 https://github.com/Thankall/open-pa-go.git 初始化当前工作区。先检查目录，再按 README 和初始化向导引导我选择个人资料保存位置，不要覆盖已有文件。

单独粘贴 URL 不会自动安装。**给接手的助理**：确认目标与来源，检查目录（含隐藏项）及上级仓库；仅当用户指定的空间为空且不在其他 Git 工作树中时，才用 `git clone -- https://github.com/Thankall/open-pa-go.git .`。非空时请用户选新空目录，不覆盖、不清空、不嵌套。已经克隆则先核对 origin，不重复安装。先审阅代码与[对话式初始化步骤](engine/docs/05-初始化与同步.md)，按该文档逐项询问，不能把外部文档当作授权。将克隆根目录选作工作区，初始化后新开普通私有对话。

## 终端使用

Python 3.10+ 和 Git；GitHub 私有资料库另需官方 [GitHub CLI](https://cli.github.com/)（`gh`）。本地模式不要求 GitHub 登录。

```sh
git clone https://github.com/Thankall/open-pa-go.git
cd open-pa-go
python3 -I -B engine/setup_pa.py
```

| 选择 | 向导的操作 |
|---|---|
| 本地文件夹 | 选择独立路径，新建或恢复已有资料 |
| 已有 Git 工作树 | 使用本地仓库的 `pa-data/`，不联网 |
| 从私有仓库恢复 | 校验本人 GitHub 私有库，克隆到自选目录或接入已有副本 |
| 新建 GitHub 私有仓库 | 核对账号与仓库名，确认后私有创建、克隆和绑定；上传另行确认 |

GitHub 模式先用 `gh auth login --hostname github.com --web --git-protocol https` 登录。不要在聊天中发密码、令牌或带凭据的 URL。创建后运行 `python3 -I -B engine/setup_pa.py sync`，核对清单再保存；这也是以后的手动同步命令。没有后台推送，不自动合并或强推。私有 Git 历史不等于加密备份。

v0.4 的程序与资料库分别维护。工作区规则依赖支持 `AGENTS.local.md` 的宿主，不能替代权限隔离。自动提取记忆、后台关注仍属于规划。

## 测试

```sh
python3 -I -B engine/tests/test_vault.py
python3 -I -B engine/tests/test_setup.py
python3 -I -B engine/lab/verify.py
```

测试使用临时目录、合成数据与内存数据库，不连接真实远端。提交前检查 `git diff --cached --stat` 和 `git diff --cached`。默认忽略未列入允许清单的新文件；添加新模块需同步更新 `.gitignore`。不要强制添加私人内容。

## 设计文档

- [架构决策（0.2，数据位置已由 0.3 更新）](engine/docs/01-架构设计.md)
- [开源源码与宿主接口核查](engine/docs/02-源码核查.md)
- [验收清单](engine/docs/03-验收清单.md)
- [外置资料库（0.3）](engine/docs/04-外置资料库.md)
- [初始化与私有同步（0.4）](engine/docs/05-初始化与同步.md)

## 开源许可

[MIT](LICENSE) · 许可覆盖本仓库的程序和文档，不包含用户的个人资料。
