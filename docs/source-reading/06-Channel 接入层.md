# 06 渠道接入层（Channel）

## 这篇文档回答什么问题

- 多个聊天平台是如何被统一接入系统的
- Channel 层和 `MessageBus`、`AgentLoop` 的边界在哪里
- `BaseChannel`、`ChannelManager`、`registry` 分别负责什么
- Slack、Telegram 这类平台差异是如何被封装掉的

## 相关源码文件

- `nanobot/channels/base.py`
- `nanobot/channels/manager.py`
- `nanobot/channels/registry.py`
- `nanobot/channels/slack.py`
- `nanobot/channels/telegram.py`
- `docs/CHANNEL_PLUGIN_GUIDE.md`

## 这层的定位

Channel 接入层不是“聊天平台 SDK 封装集合”，而是系统的外部消息边界。它做的事情只有两类：

- 把平台原始事件标准化成 `InboundMessage`
- 把系统内部的 `OutboundMessage` 翻译回平台可发送格式

它不负责：

- 调用模型
- 构造 prompt
- 管理 `Session`
- 执行工具
- 决定 Agent 如何推理

所以这层本质上是 I/O boundary，而不是业务中心。真正的核心链路是：

`Channel -> MessageBus -> AgentLoop -> MessageBus -> ChannelManager -> Channel`

这样设计的直接好处是，平台差异被限制在系统最外层，进入 Agent 核心之后，看到的都是统一消息协议。

## 统一抽象：`BaseChannel`

`BaseChannel` 是所有渠道实现的共同协议。它要求每个渠道至少实现三个生命周期方法：

- `start()`：建立连接并开始监听平台事件
- `stop()`：停止监听并清理资源
- `send()`：把 `OutboundMessage` 发回平台

看起来只是一个普通抽象基类，但真正重要的是 `_handle_message()`。具体渠道实现并不直接调用 `AgentLoop`，而是把平台消息先送进这里，由它统一完成：

- `allow_from` 权限检查
- `sender_id / chat_id / content / media / metadata` 标准化
- `session_key_override` 注入
- 发布到 `MessageBus`

也就是说，`BaseChannel` 真正定义的不是 SDK 接口，而是“平台事件向系统内部协议的映射入口”。

### 权限与默认安全语义

`is_allowed()` 的默认策略非常保守：

- `allow_from` 为空列表时，拒绝所有访问
- 包含 `"*"` 时，允许所有访问
- 否则按用户 ID 精确匹配

这说明渠道权限不是在 Agent 层补救的，而是在最外层边界直接收口。不同渠道如果有更复杂的身份语义，可以重写 `is_allowed()`，例如 Telegram 就兼容 `id|username` 这种历史 allowlist 形式。

### 媒体能力的最小公共接口

`BaseChannel` 还提供了 `transcribe_audio()`，通过 Groq Whisper 做可选音频转写。这个设计很克制：它没有把媒体处理抽成一大套多媒体框架，只提供一个跨渠道都可能用到的最小能力。这样具体渠道可以复用，但不会把渠道层做得过重。

## 生命周期与路由中心：`ChannelManager`

`ChannelManager` 是 Channel 层的 runtime coordinator。它不关心平台协议细节，而负责统一管理：

- 发现可用渠道
- 根据配置实例化已启用渠道
- 启动和关闭渠道
- 启动出站分发循环
- 按 `OutboundMessage.channel` 路由消息

这意味着 `ChannelManager` 不是“超级渠道”，而是一个托管者。

### 初始化：`_init_channels()`

初始化时，`ChannelManager` 会调用 `registry.discover_all()` 找到所有内建和插件渠道，然后按配置判断哪些需要实例化。这里有几个值得注意的工程细节：

- 只有配置存在且 `enabled=true` 的渠道才会被创建
- 单个渠道初始化失败只记录 warning，不影响其他渠道
- 会把 Groq API key 注入到每个渠道的 `transcription_api_key`
- 最后统一做 `_validate_allow_from()`，拦住 `allowFrom=[]` 这种“表面配置了权限，实际上拒绝所有人”的危险配置

这说明启动逻辑不是简单 `new` 一堆对象，而是带着运行时可用性和安全校验。

### 启动与停止顺序

`start_all()` 的顺序是：

1. 先启动 outbound dispatcher
2. 再并发启动所有渠道

这么做是合理的，因为渠道一旦连上外部平台开始收消息，系统必须已经具备把回复发回去的能力。

`stop_all()` 则反过来：

1. 先停 dispatcher
2. 再逐个调用 `channel.stop()`

这是比较典型的服务收口策略：先停止流量分发，再释放底层连接资源。

### 出站主循环：`_dispatch_outbound()`

这是 Channel 层真正长期运行的核心循环。它会：

1. 从 `MessageBus` 读取 `OutboundMessage`
2. 检查 `metadata` 里的 `_progress` / `_tool_hint`
3. 根据 `config.channels.send_progress` 和 `send_tool_hints` 过滤
4. 根据 `msg.channel` 找到目标渠道
5. 调用 `channel.send(msg)`

这里有两个关键设计点：

- 进度消息、工具提示、最终回复走的是同一条标准出站链路
- 如果某个渠道发送失败，错误只在渠道层记录，不会反向污染 `AgentLoop`

所以 Channel 层不仅是接入层，也是统一出站层。

## 可发现与可扩展：`registry.py`

渠道不是写死在一个列表里的，而是通过 `registry.py` 动态发现。它做了两件事：

- 扫描 `nanobot/channels/` 下的内建渠道模块
- 通过 `nanobot.channels` entry points 发现外部插件

这意味着项目把 Channel 明确建模成“可插拔接入器”，而不是内核硬编码能力。`discover_all()` 最后会把内建渠道和插件渠道合并成一个注册表，交给 `ChannelManager` 使用。

这个设计的价值很直接：

- 内部渠道和外部插件走同一套抽象
- 新增渠道不需要改 `AgentLoop`
- 渠道扩展边界清晰，适合社区化或私有扩展

## 代表实现一：Slack

Slack 实现很能体现这层“封装平台语义”的角色。

它用 Socket Mode 接入，收到事件后并不把原始 payload 往里传，而是先做一轮平台级清洗：

- 过滤 bot/system message
- 避免 `message` 和 `app_mention` 双重触发
- 区分 DM 与 channel/group 消息
- 根据 `group_policy` 和 mention 规则决定是否响应
- 去掉 bot mention

之后最关键的一步是构造 thread-scoped `session_key`：

- 如果是群组/频道线程回复，就用 `slack:{chat_id}:{thread_ts}`
- 如果是 DM，就维持普通 chat 级会话

同时它把 `thread_ts`、`channel_type` 等平台特有语义塞进 metadata。这样 Agent 核心不需要理解 Slack 线程模型，只要消费标准消息；真正发回去时，`send()` 再根据 metadata 把回复挂回正确线程。

换句话说，Slack 渠道承担的是“把 Slack 的 thread 语义折叠进统一会话模型”。

## 代表实现二：Telegram

Telegram 的复杂度更高，因为它既有 topic/thread 语义，又有更复杂的媒体和格式化能力。

它在入站时会处理：

- `/start`、`/help` 等平台命令
- group mention 策略
- `message_thread_id` 对应的 topic 会话隔离
- reply context 提取
- 图片、语音、音频、文档下载
- 必要时调用音频转写

其中一个很重要的设计是 topic-scoped session key：

- 私聊走普通 chat 级会话
- forum/topic 消息则用 `telegram:{chat_id}:topic:{message_thread_id}`

这样 Telegram 的 forum topic 会自然映射成独立 session，而不需要 Agent 层理解“topic”这种平台概念。

出站时 Telegram 还要做更多适配：

- Markdown 转 Telegram-safe HTML
- 长消息切片
- 媒体逐个发送
- 根据 `reply_to_message` 和 `message_thread_id` 决定回复位置
- 对最终文本模拟 draft streaming

这些逻辑都说明一个事实：渠道层不只是“收消息入口”，还负责把统一输出重新翻译成平台可接受的最终表现形式。

## 这层真正隔离了什么

从源码看，Channel 层真正帮内核隔离掉的是四类差异：

### 平台连接差异

有的是 polling，有的是 WebSocket，有的是 webhook。连接和鉴权细节都被封在 `start()/stop()` 里。

### 身份与权限差异

不同平台用户标识、群组标识、allowlist 语义都不同，统一收敛在渠道配置和 `is_allowed()`。

### 会话粒度差异

thread、topic、reply thread 这些平台概念，被折叠成 `session_key_override`，从而统一进入 Session 系统。

### 展示与媒体差异

HTML、mrkdwn、长消息切片、图片/音频/文件上传下载，这些平台表现层差异都留在 `send()` 和渠道内部辅助方法里。

## 新增一个渠道时真正要做的事

如果新增一个 Channel，核心不是“接个平台 SDK”这么简单，而是要明确回答几个系统级问题：

1. 这个平台如何建立和维持连接
2. 哪些平台事件应该进入 agent，哪些应该过滤
3. 用户身份和权限如何判定
4. 会话粒度是 chat、thread 还是 topic
5. 平台特有语义需要哪些 metadata 才能在出站时恢复
6. 文本、媒体、错误恢复怎么处理

实现步骤通常是：

1. 在 `nanobot/channels/` 下新增渠道类并继承 `BaseChannel`
2. 实现 `start()`、`stop()`、`send()`
3. 把平台事件统一映射成 `_handle_message(...)`
4. 设计好 `session_key` 和 metadata 结构
5. 让 `registry.py` 可以发现它，或通过 entry points 注册插件
6. 补充配置、文档和边界测试

## 总结

Channel 接入层的设计重点，不是“多支持几个平台”，而是把平台差异稳定地限制在系统外侧。`BaseChannel` 定义统一抽象，`ChannelManager` 托管生命周期和出站路由，`registry` 提供可插拔发现机制，而具体渠道实现负责把线程、topic、mention、媒体、格式化这些平台细节折叠进统一消息模型。

这套设计的直接收益是：Agent 核心完全不需要理解 Telegram topic、Slack thread、平台 markdown 甚至连接模式差异。它只处理统一的消息协议和统一的会话语义。代价是具体渠道实现会比较工程化，但这是正确的复杂度落点。
