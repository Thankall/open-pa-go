# MindSatchel · 随心囊

可迁移的个人助理工作区。助理可以升级，记忆能单独带走。

将程序与个人记忆分开维护。这个仓库包含工作区规则、外置资料库绑定器、设计文档与离线实验，不含用户记忆、附件、凭据和设备绑定。

## 当前能力

v0.3 可初始化和绑定独立本地目录，或绑定另一个普通 Git 仓库中的 `pa-data/`。资料存储为可迁移的 Markdown 和文件。绑定器只检查本机工作树，不操作远端。工作区规则依赖支持 `AGENTS.local.md` 的宿主，不能替代系统级隔离。自动提取记忆、后台关注和自动同步仍属于规划。

## 快速开始

依赖 Python 3.10+，Git 模式及完整测试还需要 Git。克隆后在仓库根目录执行：

```sh
python3 -I -B engine/vault.py status
```

新建独立本地资料库时，选择空目录或父目录已存在的新路径：

```sh
python3 -I -B engine/vault.py init local "$HOME/PA-data"
python3 -I -B engine/vault.py bind local "$HOME/PA-data"
```

已有资料库只执行 `bind`。选择 Git 模式时传入另一个已克隆的可信私有仓库根目录，不要传入本程序仓库。将**程序仓库根目录**添加为 DSH 工作区，再新开本人私有普通对话。参见[资料库配置与迁移](engine/docs/04-外置资料库.md)。

## 测试

```sh
python3 -I -B engine/tests/test_vault.py
python3 -I -B engine/lab/verify.py
```

测试使用临时目录、合成数据与内存数据库，不连接真实远端。提交前检查 `git diff --cached --stat` 和 `git diff --cached`。默认忽略未列入允许清单的新文件；添加新模块需同步更新 `.gitignore`。不要强制添加私人内容。

## 设计文档

- [架构决策（0.2，数据位置已由 0.3 更新）](engine/docs/01-架构设计.md)
- [开源源码与宿主接口核查](engine/docs/02-源码核查.md)
- [验收清单](engine/docs/03-验收清单.md)
- [外置资料库（0.3）](engine/docs/04-外置资料库.md)
