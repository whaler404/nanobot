# 06 渠道接入层（Channel）

## 这篇文档回答什么问题

- 多个聊天平台是如何统一接入的
- 渠道管理器（`ChannelManager`）负责什么，不负责什么
- 新增渠道时需要实现哪些能力和边界

## 相关源码文件

- `nanobot/channels/base.py`
- `nanobot/channels/manager.py`
- `nanobot/channels/registry.py`
- `nanobot/channels/*.py`
- `docs/CHANNEL_PLUGIN_GUIDE.md`

## 这层的定位

渠道接入层（`Channel`）是系统的外部消息边界。它只负责两类工作：

- 把外部平台消息转换成入站消息（`InboundMessage`）
- 把内部结果转换成平台可发送的消息并发出去

它不负责模型推理，也不负责会话历史构造。换句话说，渠道层是 I/O 边界，不是业务中心。

## 渠道管理器（`ChannelManager`）的职责

`ChannelManager` 负责管理所有启用的渠道实例，核心职责包括：

- 发现可用渠道
- 根据配置实例化启用的渠道
- 启动和关闭渠道生命周期
- 启动出站消息分发器
- 根据 `OutboundMessage.channel` 把消息路由给正确渠道

它明确不负责这些事：

- 不调用 LLM
- 不管理 `Session`
- 不执行工具
- 不拼装提示词

## 渠道初始化：`_init_channels()`

初始化时，`ChannelManager` 会调用 `nanobot.channels.registry.discover_all()` 获取所有可发现的渠道类，然后按配置逐个判断是否启用。

这个过程里有几个很实在的工程细节：

- 只对配置中存在并启用的渠道做实例化
- 每个渠道实例化失败不会拖死整个系统，只记录 warning
- 会把 Groq key 注入到 `transcription_api_key`，供音频转写复用
- 最后会执行 `_validate_allow_from()`，防止 `allowFrom=[]` 这种“看似配置了权限，实际拒绝所有人”的危险配置

这说明渠道层的初始化不是简单 new 一堆对象，而是带着可用性和安全校验的。

## 渠道生命周期

### `start_all()`

启动顺序是：

1. 先启动出站消息分发器 `_dispatch_outbound()`
2. 再并发启动所有渠道 `channel.start()`

这样做的好处是，渠道一旦启动并开始收到消息，系统已经具备把回复发回去的能力。

### `stop_all()`

关闭顺序相反：

1. 先取消分发器任务
2. 再逐个调用 `channel.stop()`

这体现了很典型的运行时资源管理思路：先收口流量，再停服务对象。

## 出站路由：`_dispatch_outbound()`

这是渠道层最关键的运行时循环。它会：

1. 从消息总线读取 `OutboundMessage`
2. 检查是否带有 `_progress` 或 `_tool_hint` 标记
3. 按 `config.channels.send_progress` 和 `send_tool_hints` 决定是否过滤
4. 根据 `msg.channel` 找到对应渠道实例
5. 调用 `channel.send(msg)` 发送

这里有两个值得特别注意的点：

- 中间进度消息和最终回复走的是同一条标准出站链路
- 如果渠道不存在或发送失败，错误会被记录，但不会反向污染 Agent 主循环

## 渠道基类（`BaseChannel`）定义了什么

`BaseChannel` 是所有平台适配的统一抽象。一个具体渠道实现至少要回答下面几个问题：

- 如何 `start()` 启动监听
- 如何 `stop()` 停止并释放资源
- 如何 `send()` 发送出站消息
- 如何把平台原始事件转成 `InboundMessage`
- 如何处理权限判断 `is_allowed()`
- 是否需要音频转写支持 `transcribe_audio()`

因此，具体渠道类写的不是“平台 SDK 调用细节”而已，而是“平台事件向内部标准协议的映射”。

## 渠道实现里的常见差异

### 身份与会话标识

不同平台的 `chat_id`、`thread_id`、`group_id` 语义不一样，会直接影响 `session_key` 的设计和会话隔离粒度。

### 富媒体能力

有的平台擅长文本，有的平台强在图片、文件、音频，有的平台还需要先走独立 bridge。

### 回复线程模型

Slack、Telegram、Discord、Matrix 等平台的 reply/thread 语义差别很大，这决定了消息上下文是否按群组、私聊或线程维度隔离。

### 连接方式与鉴权

有的是长轮询，有的是 WebSocket，有的是 webhook，还有的要额外桥接服务。渠道层必须把这些差异封装掉，不能泄漏到 Agent 主循环。

## 新增一个渠道的典型步骤

1. 在 `nanobot/channels/` 下实现渠道类
2. 继承 `BaseChannel` 并实现 `start()`、`stop()`、`send()`
3. 把平台事件映射成 `InboundMessage`
4. 让 `registry.py` 可以发现它
5. 增加配置说明和测试
6. 检查权限、线程、媒体、错误恢复等边界

## 阅读这层时建议先看什么

建议阅读顺序是：

1. `manager.py`，理解生命周期和路由
2. `base.py`，理解统一抽象
3. 任选一个熟悉的平台实现，例如 Telegram 或 Slack
4. 最后再看 `docs/CHANNEL_PLUGIN_GUIDE.md`

这样可以先区分“统一框架语义”和“平台特有语义”，不容易把两者混在一起。
