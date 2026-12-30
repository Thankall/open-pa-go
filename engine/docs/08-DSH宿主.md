# DSH 0.3 生命周期桥

## 已验证范围

`engine/dsh/bridge.mjs` 是供可信 DSH 嵌入方使用的可选模块，不是启用所有会话的全局插件。Python CLI 不依赖 Node。用本机 DSH 0.3.0-rc.2 的 Cordis、Session、AgentLoop、原生工具注册、TokenMeter、BasicCompactionEngine 和一个离线模型适配器测试，不启动服务器，不装入当前 profile，不调用付费模型。

在提供 `DSH_INSTALL_DIR`（已安装 DSH CLI 包根目录）与 `node` 的终端中执行：

```sh
python3 -I -B engine/tests/test_dsh.py
```

没有依赖时真实宿主用例标记为 skipped，不算通过。夹具在临时目录创建程序副本和假资料；真实 `compactNow` 连续做 10 次压缩，摘要故意丢弃所有个人内容。检查每次压缩后可见会话中不再有合成名字，再由另一个进程更新合成任务进度。在下一次发给离线模型的消息中检查全新独立来源、身份、偏好、任务版本、进度、下一步和命中字条。另测回合后候选、撤权、非真人消息、隔离会话、错误库标识、管道截断和 1 ms 超时仍能普通聊天。这不是手机 UI 验收，也不验证某个云模型是否正确遵循提示。

## 嵌入方式

在创建新 Agent **之前**，由知道真实登录身份、分享状态、执行主机及当前目录的宿主代码注册模块。建议显式选择一个独占的私有会话，在整个会话生命周期禁用分享。不得把用户文本、环境变量里的目录或会话 ID 单独视作授权。

```js
import { createBridge } from './engine/dsh/bridge.mjs'
const bridge = createBridge({
  root, python, configHome, space, topic: 'common',
  attest: session => ownerPolicy.currentGrant(session),
  report: (status, counts) => metrics.record(status, counts),
})
await ctx.plugin(bridge.plugin)
// 在受控关闭边界：
await bridge.drain(agent.session)
```

`ownerPolicy` 和 `metrics` 是嵌入方提供的策略与可选状态接收器，不是 DSH 内置服务。前三个路径是宿主选定的可信程序根、Python 可执行文件、该工作区绑定所用 XDG 配置根的真实绝对路径，不接受软链接。`space` 是已确认的本机绑定空间 UUID。不得执行不可信共享目录中的脚本。每次 `attest` 必须同步返回当前会话的 `{sessionId, space, cwd, privateOwner:true, shared:false, local:true}`，未知、未授权或撤回时返回 null。根目录、会话和空间逐项比对；额外拒绝继承历史的分叉、子代理、侧会话和远端。不在日志或公开仓库保存真实配置。

- `agent/created` 先检查私有作用域和绑定，测试可恢复性，不复制历史；`agent/pre-step` 等 `next()`，仅对获准且仍在决策中的单条带 ID 真人纯文本消息召回，不替换原话。拒绝、附件、批量输入和非真人来源不会被当作记忆。工具续步遇到 `compaction/summary` 时可只重建当前已登记回合的上下文。PA 片段独立标为 `open-pa-go/recall`，上限 4096 UTF-8 字节，宁可舍弃额外检索片段。不是精确 token 计费。
- `session/event` 核实原始消息实际进入日志，只有 `turn/end` 的 completed 才进入候选提取并核对待办等计数；其他结束原因不学习。未注册完整 Hook 的宿主不要混用同一事件 ID。按会话顺序处理，`session/flush` 等待队列；硬杀进程可能留下待核对回合，不盲重试。`report` 只接收状态和数量。没有归档原文或自动批准候选。
- `pa bridge` 是内部标准输入接口。宿主负责鉴权；传入布尔值不是安全边界。只运行受信任的解释器及固定入口，不拼接 shell。`--stream` 每个私有会话使用一条独立父子进程管道，单行限 64 KiB；每次重新核对绑定、锁定并读取新快照，不跨请求持有资料锁。换主题、换库或遇到坏帧即终止。无共享端口或守护程序。默认空闲 30 秒关闭（`idleMs` 可设 1–120000），会话结束、插件卸载时关闭，下一次获准请求可以新开进程。
- 初始化和回合后调用单次 `timeout` 默认 1500 ms；普通模型请求前的额外等待 `recallMs` 默认 150 ms，不含上游 `next()` 和初始化。不等待繁忙的上个回合。超时不注入迟到结果，继续普通聊天，不自动重放写入。事件循环阻塞、创建进程等可能使实测时长超过预算。冷启动可能导致本轮没有 PA 上下文。小库在写入中途超时仍要核对状态，不能由超时断言未写入。
- 当记录文件达到 1 MiB，桥接的 `interactive` 请求自动退为只读，不在聊天关键路径重写整个库。可取身份、当前工作与相关资料，但不消耗意图次数、登记回合或学习该轮，状态回调为 `read-only`。显式 CLI、MCP 和普通 `hook` 不受此门槛影响。需要完整跟踪时由已获准的宿主选择非交互接口，不要并用多套 Hook。
- 注入内容仍进入模型和宿主日志。撤权只阻止后续读写，不能从已有会话、导出、分叉或模型缓存中撤回。切换用户、绑定或分享前应换全新会话，不能以撤权代替隔离。

**DSH Go 默认模式**：使用随仓库附带的工作区指令和显式 CLI。已安装的 DSH 事件头可识别来源、父会话和分叉，但没有仅凭该头即可证明实时私有访问权的字段。未提供可信策略时不安装全局监听器，不改变手机设置。离线测试的合成授权不可移植到生产环境；手机端真实登录、分享切换、后台退出和通知送达仍需分别验收。
