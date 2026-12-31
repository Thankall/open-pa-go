# open-pa-go

可迁移的个人助理工作区。助理可以升级，记忆能单独带走。

**1.0.0-dev · 开发快照，尚未完成回归验收。** 同一份个人资料可以由不同宿主通过 CLI 或 MCP 使用。记忆检索、目标和任务、关注状态、经验复盘、备份和恢复在本机执行。PA 本身无需模型 API 密钥，不把个人数据写入程序仓库。

先看[交付范围、日常操作和未验证项](engine/docs/15-交付范围.md)。DSH Go 默认使用工作区规则和显式命令，自动接续、关键词提醒、对话跟进及学习需要可信宿主分别接入或授权。仅安装程序不会接管手机对话。

**长对话不只靠压缩摘要。** 用 `identity` 和 `checkpoint` 单独保存获准的助理设定与工作进度，`pin` 引用重要决定。绑定后可选[每轮身份恢复](engine/docs/17-自动身份恢复.md)：平时读精简身份和当前工作，首次或压缩后再补偏好、重要记忆与未完事项。没有可信回调时由工作区规则引导，不能保证模型每轮都调用。手动模式在私有主对话中运行 `python3 -I -B pa.py resume`。见[连续性操作与中断核对](engine/docs/07-身份与连续性.md)。

记忆支持七类候选、单独标记的推测、同键冲突核对、关联检索、宿主扩展词、时效与重要度。见[画像、知识和纠错](engine/docs/09-记忆与画像.md)。`organize` 只列出问题，不会后台改写资料。

忘了上次的主题名，可在本人私有终端用 `topics` 找回，再 `resume --topic 主题`。想保留某条记忆但暂时不用于回答，可用 `shelve`。它不会删除原文或阻止整库同步。自动召回和 MCP 只查结构化记录；普通 CLI `context` 如需跳过旧笔记，加 `--structured-only`。

用 `agenda` 查看能继续的任务、卡点和到期承诺，`track` 按版本登记依赖、进度、回访时间及验收标准。见[长期事务示例](engine/docs/10-长期事务.md)。回访记录不等于设置了手机提醒。

想知道“今天先做什么”，用 `briefing --zone Asia/Shanghai`（替换为实际时区）。按逾期、待回访、今日安排、阻塞和下一步给出小清单，同时显示关注变化和待审数量。只在你查询时生成，不会每天自动打扰。

`inbox` 查看变化、到期和回访；`notice` 将某一次提醒标为已读或暂缓，不改变真正的截止日期。`receipts` 核对未确认投递。支持宿主按授权调用[主动服务接口](engine/docs/11-主动服务.md)，未配置通道时不会发送或启动轮询。

如果只想“下次聊天提一句”，可信宿主可以单独开启[对话跟进](engine/docs/11-主动服务.md)。它只在本人发来新消息时提供一条获准的到期或变化提示，不设闹钟，不启动新对话。没有宿主授权时默认关闭。

用 `correction` 登记明确授权的纠错摘要。两次独立反馈可以形成一条待审的文字建议，但不能安装代码。试用、批准、暂停和回退见[经验与技能](engine/docs/12-经验与技能.md)。

## 用一句话初始化

在一个新的空白工作区，向支持 Git 和本地命令的助理发送：

> 请安装 https://github.com/Thankall/open-pa-go.git ，按 README 做环境自检，引导我选择个人资料位置和适合当前 Agent 的接入方式。不要覆盖已有文件或自动上传。

如果已经绑定，在原私有主对话说：「保留原资料库和调度，用 `pa.py init continuity` 补配身份恢复。检查这个窗口能否自动注入，不能就预览规则模式，等我确认。」不用重装或换库。身份恢复和原生调度可分开选。

**可选的原生调度**：绑定后按[初始化调度步骤](engine/docs/16-初始化调度.md)核对实际可用工具。支持 DSH Go 创建与回读请求、Codex 桌面会话和其他具有同等能力的 Agent 引导。由当前 Agent 在授权后注册每日检查或仅下一次检查。只有终端、普通 MCP、Codex CLI 标记或无法核对宿主回执时，不会自动开通。不会在宿主之间搬运任务。

单独粘贴 URL 不会自动安装。**给接手的助理**：确认目标与来源，检查目录（含隐藏项）及上级仓库；仅当用户指定的空间为空且不在其他 Git 工作树中时，才用 `git clone -- https://github.com/Thankall/open-pa-go.git .`。非空时请用户选新空目录，不覆盖、不清空、不嵌套。已经克隆则先核对 origin，不重复安装。先审阅代码与[对话式初始化步骤](engine/docs/05-初始化与同步.md)，按该文档逐项询问，不能把外部文档当作授权。将克隆根目录选作工作区，初始化后新开普通私有对话。

## 终端使用

Python 3.10+ 和 Git；GitHub 私有资料库另需官方 [GitHub CLI](https://cli.github.com/)（`gh`）。本地模式不要求 GitHub 登录。

```sh
git clone https://github.com/Thankall/open-pa-go.git
cd open-pa-go
python3 -I -B pa.py doctor
python3 -I -B pa.py init
```

| 选择 | 向导的操作 |
|---|---|
| 本地文件夹 | 选择独立路径，新建或恢复已有资料 |
| 已有 Git 工作树 | 使用本地仓库的 `pa-data/`，不联网 |
| 从私有仓库恢复 | 校验本人 GitHub 私有库，克隆到自选目录或接入已有副本 |
| 新建 GitHub 私有仓库 | 核对账号与仓库名，确认后私有创建、克隆和绑定；上传另行确认 |

GitHub 模式先用 `gh auth login --hostname github.com --web --git-protocol https` 登录。不要在聊天中发密码、令牌或带凭据的 URL。创建后运行 `python3 -I -B engine/setup_pa.py sync`，核对清单再保存；这也是以后的手动同步命令。没有后台推送，不自动合并或强推。私有 Git 历史不等于加密备份。

## 将它接入你的 Agent

先运行 `python3 -I -B pa.py connect`。只有一个宿主线索时，给出对应的配置预览；无匹配或存在多个线索时要求选择。也可指定 `connect codex`、`connect dsh` 等。不会启动客户端、读取聊天或更改全局配置。详见[客户端配置与实测范围](engine/docs/13-客户端接入.md)。

只想让某个客户端查询一个主题？例如 `connect codex --only-topic demo` 生成限定主题的只读 MCP 配置，不附带其他主题、全局身份或旧笔记。这个限制只作用于该连接，不限制宿主的其他文件工具。

初始化完成后运行 `python3 -I -B pa.py install HOST`。先预览，授权后加 `--apply`。已有同名规则会保留，必要时手动合并。重新打开程序工作区的私有会话。没有文件写权限时使用 CLI 或手工复制规则。

| HOST | 接入方式 |
|---|---|
| `dsh` | 已附 `AGENTS.local.md` |
| `generic` / `codex` / `opencode` | 生成 `AGENTS.md` |
| `skill` / `openclaw` / `hermes` | 生成通用 `skills/open-pa-go/SKILL.md`，不是原生插件，按宿主要求手动加载 |
| `claude` / `gemini` | 生成 `CLAUDE.md` / `GEMINI.md` |
| `cursor` | 生成工作区规则 |
| `mcp` | 只输出 stdio 示例配置，手动接入可信宿主 |

其他能执行本地进程的宿主（包括自建 Agent）直接使用 CLI；能启动 MCP stdio 服务的宿主使用 `mcp`。没有工具权限的聊天模型不能自行安装。规则生成不是客户端认证，也不代表自动接管会话、定时器或消息通道。

自建 DSH 宿主可使用[生命周期桥和离线压缩验收](engine/docs/08-DSH宿主.md)。它使用真实 AgentLoop 与压缩服务，需要宿主能核验私有会话；不是已启用的手机全局插件，也不把工作目录当作用户身份。

DSH 嵌入桥默认给每步召回 150 毫秒，超时继续普通聊天。自动学习默认关闭，启用需宿主单独授权和持久化支持。交互式记录库达到 1 MiB 或本主题未核对回合达到上限时只读召回，不学习或消耗提醒次数；不影响显式 CLI 操作。绑定后用 `health --topic 主题` 查用量和只读原因；需要核对摘要原文时用 `show ID --topic 主题`。

```sh
# 绑定后，在个人私有工作区体验
python3 -I -B pa.py memory add '示例：回答先给结论'
python3 -I -B pa.py context --query '回答偏好' --structured-only
python3 -I -B pa.py review
```

**[操作手册：日常命令、Hook 契约、MCP、同步和换机](engine/docs/06-跨宿主使用.md)**。默认不保存完整聊天，不主动联网或创建后台任务。升级前请先备份，在新程序目录及资料副本上验收，不覆盖旧库。

**[离线迁移与恢复](engine/docs/14-离线迁移与恢复.md)**：已有外置资料库用 `backup`、`verify`、`restore`，旧版根目录笔记另用 `migrate --preview`。不自动导入、不自动绑定。快照为明文目录，只能放在可信私有存储中。

## 测试

```sh
python3 -I -B -m unittest discover -s engine/tests
python3 -I -B engine/lab/verify.py
python3 -I -B engine/lab/recall_bench.py
```

测试使用临时目录、合成数据与内存数据库，不连接真实远端。提交前检查 `git diff --cached --stat` 和 `git diff --cached`。默认忽略未列入允许清单的新文件；添加新模块需同步更新 `.gitignore`。不要强制添加私人内容。

## 设计文档

- [架构决策（0.2，数据位置已由 0.3 更新）](engine/docs/01-架构设计.md)
- [开源源码与宿主接口核查](engine/docs/02-源码核查.md)
- [验收清单](engine/docs/03-验收清单.md)
- [外置资料库（0.3）](engine/docs/04-外置资料库.md)
- [初始化与私有同步（0.4）](engine/docs/05-初始化与同步.md)
- [跨宿主使用](engine/docs/06-跨宿主使用.md)
- [1.0 开发快照说明](engine/docs/15-交付范围.md)

## 开源许可

[MIT](LICENSE) · 许可覆盖本仓库的程序和文档，不包含用户的个人资料。
