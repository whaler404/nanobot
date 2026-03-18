# 03 Agent 主循环（AgentLoop）详解

## 这篇文档回答什么问题

- 为什么 `AgentLoop` 是全项目最核心的运行时对象
- 一条消息在 Agent 内部到底经历了哪些方法调用和状态变迁
- 工具执行、上下文回填、错误处理和后台归档如何组织
- 为什么它的控制流要这样拆分
- 会话、记忆、工具系统是如何在主循环里协作的

## 相关源码文件

- `nanobot/agent/loop.py`
- `nanobot/agent/context.py`
- `nanobot/agent/memory.py`
- `nanobot/agent/subagent.py`
- `nanobot/agent/tools/registry.py`
- `nanobot/bus/events.py`
- `nanobot/session/manager.py`

## 为什么它是核心

Agent 主循环（`AgentLoop`）不是一个“调用模型的小封装”，而是整个系统的运行时协调器。它同时握住了这些关键能力：

- 消息接收
- 会话读取
- 上下文组装
- 模型调用
- 工具迭代
- 输出分发
- 记忆归档
- 子任务取消与重启控制

因此，读懂这个类，基本就读懂了 `nanobot` 的运行语义。

如果换个角度描述，它实际上在统一协调四类完全不同的东西：

- 输入输出：消息总线、channel 回包、进度事件
- 推理上下文：system prompt、历史、memory、skills、tool results
- 外部能力：本地工具、MCP 工具、子代理、定时任务
- 生命周期：取消、重启、归档、关闭清理

这也是为什么这个类虽然代码量不算大，但阅读价值极高。它定义的是运行时协议，而不是某个单点功能。

## 构造函数里初始化了什么

`AgentLoop.__init__()` 里最值得重点关注的成员包括：

- `self.bus`：消息总线（`MessageBus`）
- `self.provider`：模型提供方（`LLMProvider`）
- `self.workspace`：当前工作区根路径
- `self.context = ContextBuilder(workspace)`：上下文构建器
- `self.sessions = SessionManager(workspace)`：会话管理器
- `self.tools = ToolRegistry()`：工具注册表
- `self.subagents = SubagentManager(...)`：子代理管理器
- `self.memory_consolidator = MemoryConsolidator(...)`：记忆压缩器
- `self._processing_lock`：全局处理锁
- `self._active_tasks`：按 `session_key` 记录活跃任务
- `self._background_tasks`：后台归档任务集合

这一步已经暴露出一个很重要的设计事实：`AgentLoop` 是“组合型对象”，而不是“巨大上帝类”。它自己不实现全部细节，但掌握了所有关键协作者的生命周期。

这里还有两个值得注意的设计信号：

- `MemoryConsolidator` 在初始化时依赖 `build_messages` 和 `get_tool_definitions` 回调，说明记忆压缩不是独立子系统，而是和真实 prompt 结构强绑定的
- `SubagentManager` 复用了同一套 provider、workspace、bus 和工具约束，说明子代理不是另一套架构，而是主运行时的派生形态

## 默认工具注册

`_register_default_tools()` 会挂载默认工具集合：

- 文件系统工具：读、写、编辑、列目录
- Shell 执行工具（`ExecTool`）
- Web 搜索与抓取工具
- 消息工具（`MessageTool`）
- 子代理工具（`SpawnTool`）
- 定时任务工具（`CronTool`，前提是 `cron_service` 已注入）

这里有两个很重要的边界控制：

- `restrict_to_workspace` 为真时，文件和命令访问范围会被收紧
- 在受限模式下，内建技能目录会作为额外可读目录放开，避免技能无法被读取

这一步体现出一个很明确的设计方向：工具不是“按需临时查找”的，而是运行时启动后就拥有一套稳定的默认能力；MCP 工具则在此基础上动态补充。

## `run()` 不是业务入口，而是外层调度循环

`run()` 做的事情可以概括成三类：

1. 启动时尝试懒连接 MCP
2. 持续消费入站消息
3. 分流控制命令和普通消息

其处理策略如下：

- 收到 `/stop`，调用 `_handle_stop()` 取消当前会话相关任务和子代理
- 收到 `/restart`，调用 `_handle_restart()` 先回消息，再通过 `os.execv` 原地重启进程
- 其他消息则创建异步任务，交给 `_dispatch()` 处理

这一层的重点是“调度”，不是“推理”。

这里有个容易忽略的取舍：外层虽然对普通消息做了 `create_task()`，看起来是异步并发；但真正进入 `_dispatch()` 后，又会被全局锁串行化。

也就是说，系统采用的是：

- 外层保持响应性，方便支持 `/stop`
- 内层保持一致性，避免多个消息同时穿透共享状态

对一个轻量个人 agent 来说，这个取舍很务实。它牺牲了一些吞吐，但换来了会话、工具上下文、记忆归档的一致性。

## `_dispatch()`：异常边界和统一出口

`_dispatch()` 用 `self._processing_lock` 包住 `_process_message()`。这说明当前实现更重视串行一致性，而不是多个消息并行穿透同一个运行时状态。

它还承担统一错误出口：

- 正常情况下，把 `_process_message()` 返回的 `OutboundMessage` 发回总线
- 如果返回 `None` 且是 CLI 场景，则仍会回一个空消息，保证交互层状态完整
- 如果抛异常，则统一回退成“Sorry, I encountered an error.”

这层其实承担的是“异常隔离”和“统一出口”职责。真正的业务逻辑不在这里，但任何失败都要在这里被截住，不能让任务悄悄死掉。

## `_process_message()`：单条消息的真实入口

这是最应该细读的方法。按逻辑可以拆成四个分支。

### 分支一：系统消息

当 `msg.channel == "system"` 时，代码会从 `chat_id` 里反解出原始来源 channel 和 chat_id，再按普通会话流程处理。这类消息更像内部任务回流入口，而不是用户直接发来的聊天消息。

这个设计让“外部用户消息”和“内部任务回流消息”能共用同一条主链路，避免维护两套处理逻辑。

### 分支二：会话级控制命令

对于普通消息，会先处理两个内建命令：

- `/new`：清空当前会话，并把未 consolidate 的快照转交后台归档
- `/help`：直接返回帮助文本

这里很重要的一点是：`/new` 不是简单把内存清空，而是尽量保留旧消息供后台记忆归档，说明作者把“丢上下文”和“新开会话”区别得很清楚。

这也说明 `Session` 在系统里不是短生命周期缓存，而是有持久化语义的对象。`/new` 的含义更接近“切断当前对话上下文”，而不是“抹除一切痕迹”。

### 分支三：普通用户消息

普通消息的处理链是：

1. 按 token 预算先做一次记忆压缩检查
2. 调用 `_set_tool_context()` 把 channel/chat_id 同步给需要路由上下文的工具
3. 如果有 `message` 工具，则调用 `start_turn()` 重置本轮发送状态
4. 从 `Session` 读取历史
5. 调用 `ContextBuilder.build_messages()` 构建 `initial_messages`
6. 调用 `_run_agent_loop()` 进入模型与工具迭代
7. 调用 `_save_turn()` 持久化本轮增量消息
8. 保存 `Session`
9. 在后台再次触发一轮按 token 的记忆压缩检查

这里最值得注意的不是流程本身，而是顺序。

为什么先压缩旧历史，再进入本轮推理：

- 因为 prompt 超窗的问题必须在本轮模型调用前解决

为什么当前轮结束后还要再做一次后台压缩：

- 因为本轮新产生的工具输出和 assistant 回复也会推高 token 体积

为什么工具上下文要在跑模型前注入：

- 因为 `message`、`spawn`、`cron` 这类工具的副作用都依赖当前 channel/chat 路由

这不是简单“先后随便排”的调用链，而是很明确地围绕上下文合法性和副作用正确性排列的。

### 分支四：直接处理接口

`process_direct()` 为 CLI 或 Cron 场景提供一个更薄的调用面。它会构造一条假的 `InboundMessage`，然后复用 `_process_message()`。这说明系统并没有为“直接调用”和“聊天消息调用”维护两套独立逻辑。

这点很关键。很多项目会让 CLI、HTTP、定时任务分别走三套入口，最后逻辑慢慢分叉。这里则是刻意收敛到一套主链路里。

## `_run_agent_loop()`：真正的推理闭环

这是最关键的方法。它维护一个显式迭代循环，直到达到以下任一条件：

- 得到最终 assistant 文本
- 发生 provider 错误并转成失败消息
- 达到最大工具迭代次数

循环体的关键步骤如下。

### 第 1 步：准备工具定义

每一轮都会从 `ToolRegistry.get_definitions()` 动态取工具 schema，而不是缓存一份静态清单。这是为了让 MCP 动态挂载工具和运行时状态变化能够反映到实际模型调用中。

这说明作者把“工具集合”当成运行时状态，而不是静态配置。

### 第 2 步：调用 `provider.chat_with_retry()`

这里统一走 Provider 抽象，不关心底层是 LiteLLM、直连 API 还是 OAuth 提供方。

这一层抽象的价值不只是切换模型供应商，更重要的是把重试、错误表征、thinking/tool_calls 兼容性都收口到 provider。

### 第 3 步：如果模型返回工具调用

处理顺序是固定的：

1. 先发进度消息和工具提示
2. 再把 assistant 的 `tool_calls` 回填进 `messages`
3. 然后按顺序执行工具
4. 每个工具结果再写回 `role=tool`

这个顺序很重要，因为很多 Provider 要求工具结果前面必须有对应的 assistant `tool_calls` 声明。

这里还有两个小细节很能体现工程意识：

- `_tool_hint()` 会把一串 tool calls 变成简短的人类可读提示，供前端或聊天渠道显示“当前在做什么”
- `_strip_think()` 会把模型混进正文里的 `<think>` 块剥掉，避免推理痕迹污染最终输出和历史

所以 `_run_agent_loop()` 不只是“跑工具”，也是“规范消息格式”的最后一道关口。

### 第 4 步：如果模型返回普通文本

会先调用 `_strip_think()` 移除 `<think>...</think>`，然后决定是否把这轮结果视为正常回复还是错误回复。

代码里有一个关键保护：如果 `finish_reason == "error"`，系统不会把这类内容继续当成正常会话上下文保存，避免后续造成永久性 400 循环。

这是一个很成熟的稳定性设计。因为一旦把 provider 错误文本持久化进 session，后面的每轮都可能继续把这段错误喂回模型，形成“会话中毒”。

## 工具上下文与路由感知

`_set_tool_context()` 只给部分工具注入运行时上下文：

- `message`
- `spawn`
- `cron`

这说明并不是所有工具都需要知道当前 channel/chat_id。只有那些需要“把副作用重新投递到外部系统”的工具才需要会话级路由信息。

这个边界很干净：

- `read_file`、`web_search` 这类工具是纯能力型工具
- `message`、`spawn`、`cron` 是带外部副作用的路由型工具

后者才需要 runtime context。

## `_save_turn()`：即时上下文和持久化历史的分离点

`_save_turn()` 是一个很值得单独看的方法，因为它体现了“即时推理上下文”和“落盘历史”不是同一份数据：

- 纯空 assistant 消息会被跳过
- 过长 tool result 会被截断到 `_TOOL_RESULT_MAX_CHARS`
- 用户消息前缀的运行时上下文会被剥离
- 多模态里的 base64 图片会被替换成 `[image]`

这种处理非常务实：模型需要完整上下文，但落盘历史不应该被巨量工具输出、base64 图片和运行时注入信息污染。

这里其实回答了一个常见问题：为什么不能直接把 prompt 原样落盘？

因为 prompt 里包含很多只对当前轮推理有意义的临时数据，例如：

- runtime metadata
- 超长工具输出
- base64 图片

这些东西对“再次推理”有帮助，但对“长期保留历史”反而是污染。

## 背景任务与关闭逻辑

记忆压缩不会总是阻塞在主链路里。`_schedule_background()` 会把归档工作放进 `_background_tasks`，而 `close_mcp()` 在关闭 MCP 前会先等待这些后台任务收尾。

这保证了：

- 对用户响应尽量快
- 关闭时又不至于丢失归档任务

这是一种典型的“快路径 + 收尾保障”设计。平时优先交互速度，关闭时再保证持久化完整性。

## `ContextBuilder`、`SessionManager`、`MemoryConsolidator` 为什么必须配合看

只读 `AgentLoop` 本身，容易觉得它只是“调几个协作者”。但这三个协作者和它的耦合其实很深。

### `ContextBuilder`：负责构造合法、稳定的推理输入

`ContextBuilder.build_messages()` 会把以下内容拼成真正送给模型的 messages：

- system prompt
- 现有 history
- 当前 user message
- runtime context
- 可选多模态图片

其中 runtime context 会被明确标成 metadata，而不是 instructions；skills 摘要也只放摘要，真正内容要让 agent 再通过工具去读。

这说明作者不希望把 system prompt 做成一个巨大静态模板，而是把它拆成“身份 + 工作区 bootstrap + memory + skills + 当前轮输入”的动态组合。

### `SessionManager`：保证历史既可持久化，又能合法回放

`Session.get_history()` 不是简单裁最后 N 条，而是会做两件修正：

- 尽量从 user message 开始，避免从半轮对话中间切入
- 确保 tool result 前面有匹配的 assistant tool call

这个细节非常重要，因为很多 provider 会拒绝“孤儿 tool result”。

所以 session 层不是单纯的磁盘存储，而是在维护“可再次喂给模型的合法消息序列”。

### `MemoryConsolidator`：按真实 prompt 成本做归档，而不是按条数截断

`maybe_consolidate_by_tokens()` 会根据当前 provider、model、history 和工具定义来估算 prompt token 开销；如果超窗，就按 user-turn 边界选择旧消息块做 consolidate。

这说明记忆系统并不是一个和推理无关的后台附属功能，而是主循环能否稳定长期运行的前置条件。

## 失败分支与稳定性策略

Agent 主循环（`AgentLoop`）里最值得学习的是它对失败模式的防御：

- 工具执行异常会被 `ToolRegistry` 转成模型可继续推理的错误文本
- provider 错误不会直接污染持久化会话
- MCP 连接失败允许下一轮消息重试
- `/stop` 能取消当前会话下的任务和子代理
- 达到最大工具迭代次数时会显式失败，而不是无限递归

补充两点：

- 记忆归档失败并不会立刻让主链路崩掉，连续失败后会退化成 raw archive
- CLI 场景即使没有最终 `OutboundMessage`，也会发一个空响应保持交互层状态完整

整体上，这个 loop 的设计目标非常明确：宁可优雅降级，也不要让一次失败把整个会话状态搞坏。

## 这套设计的优点和代价

### 优点

- 分工清楚：调度、推理、持久化、归档、工具执行都有明确位置
- 稳定性好：错误文本化、后台归档、会话清洗、重试和取消都考虑到了
- 扩展性合理：增加 provider、工具、channel 不需要重写主循环
- 统一性强：CLI、system 消息、普通聊天尽量走同一条处理链

### 代价

- `_processing_lock` 让吞吐偏保守，不能真正并行处理多条消息
- 运行时职责仍然高度集中在 `AgentLoop`，后续如果再加更复杂的多 agent 协调，它会继续变重
- 工具调用、会话管理、记忆压缩的时序耦合比较强，修改一处要理解全链路

但结合 `nanobot` 的目标来看，这个取舍是成立的：优先简单、稳、可读，而不是极致并发和抽象层数。

## 阅读这部分代码时建议重点看什么

1. `__init__()` 中哪些对象被组装进来
2. `run()`、`_dispatch()`、`_process_message()` 三层的分工边界
3. `_run_agent_loop()` 中消息如何回填
4. `_save_turn()` 如何清洗落盘内容
5. `ContextBuilder`、`SessionManager`、`MemoryConsolidator` 如何和 loop 形成闭环
6. 后台归档和会话级取消如何协作

## 一句话总结

如果你只能精读一个文件，就先精读 `nanobot/agent/loop.py`。因为这个文件定义的不是某个功能点，而是整个系统“如何活起来”。
