# 05 模型提供方适配层（Provider）

## 这篇文档回答什么问题

- 多个模型服务商如何被统一成一个调用接口
- Provider 是如何被配置系统选中并装配进运行时的
- LiteLLM、Azure OpenAI、OpenAI Codex 这些不同协议形态是如何被统一的

## 相关源码文件

- `nanobot/providers/base.py`
- `nanobot/providers/registry.py`
- `nanobot/providers/litellm_provider.py`
- `nanobot/providers/azure_openai_provider.py`
- `nanobot/providers/custom_provider.py`
- `nanobot/providers/openai_codex_provider.py`
- `nanobot/config/schema.py`
- `nanobot/cli/commands.py`

## 这层的定位

Provider 适配层的目标，不是简单“封装几个模型 SDK”，而是把不同厂商、不同网关、不同 API 协议统一成一套稳定的运行时契约。

对 `AgentLoop` 来说，它只关心一件事：

```python
response = await self.provider.chat_with_retry(
    messages=messages,
    tools=tool_defs,
    model=self.model,
)
```

上层不应该关心底层到底是：

- OpenAI / Anthropic 这类标准 provider
- OpenRouter / SiliconFlow 这类 gateway
- Azure OpenAI 这类协议变体
- OpenAI Codex 这类 OAuth + Responses API

这正是 Provider 层存在的意义：差异下沉，接口统一。

## 统一抽象：`LLMProvider`

`nanobot/providers/base.py` 里的 `LLMProvider` 是这一层的核心抽象。它定义了统一的 `chat()` 调用接口，但真正重要的是围绕它组织出来的一整套兼容逻辑。

### 统一输入输出协议

这层定义了两个关键数据结构：

- `ToolCallRequest`
- `LLMResponse`

前者统一描述模型返回的 tool call，后者统一描述本轮模型输出，包括：

- `content`
- `tool_calls`
- `finish_reason`
- `usage`
- `reasoning_content`
- `thinking_blocks`

这样上层拿到的永远是统一返回结构，而不是每家 provider 的原始响应格式。

### Provider 基类内置了哪些兼容逻辑

`LLMProvider` 不只是抽象接口，还内置了多项“兼容性修复”能力：

- `_sanitize_empty_content()`：避免空 content 或空 text block 导致 provider 400
- `_sanitize_request_messages()`：清理 provider 不接受的消息字段
- `_is_transient_error()`：识别限流、超时、5xx 这类可重试错误
- `_is_image_unsupported_error()`：识别 provider 不支持图片输入的报错
- `_strip_image_content()`：必要时把图片块降级为文本占位
- `_safe_chat()`：把异常转成 `LLMResponse(error)`，避免上层直接炸掉
- `chat_with_retry()`：统一默认 generation 参数、重试和降级策略

所以 Provider 层不是“发请求的薄封装”，而是面向多 provider 现实差异的协议兼容层。

## 统一规则中心：`ProviderSpec`

如果说 `LLMProvider` 定义了统一接口，那么 `ProviderSpec` 就定义了“各家 provider 的规则知识”。

`nanobot/providers/registry.py` 中的 `ProviderSpec` 集中了 provider 的关键元数据，包括：

- `name`
- `keywords`
- `env_key`
- `litellm_prefix`
- `skip_prefixes`
- `env_extras`
- `is_gateway / is_local / is_direct / is_oauth`
- `detect_by_key_prefix`
- `detect_by_base_keyword`
- `default_api_base`
- `strip_model_prefix`
- `model_overrides`
- `supports_prompt_caching`

这份注册表是这一层真正的 single source of truth。很多运行时行为不是散在实现类里的，而是从这里导出来的：

- provider 匹配
- model 前缀改写
- env 变量设置
- gateway/local fallback
- prompt caching 支持能力

## Provider 选择逻辑：配置和注册表如何配合

Provider 并不是在 CLI 里临时猜出来的，真正的选择逻辑在 `Config._match_provider()`。

它大致按下面顺序匹配：

1. 如果 `agents.defaults.provider` 显式指定了 provider，直接使用
2. 如果模型名前缀显式匹配某个 provider，优先用它
3. 按 registry 中的关键字匹配模型名
4. 本地 provider 做一层 local fallback
5. 最后按 registry 顺序做全局 fallback

这里有两个很关键的设计点：

- Provider 选择是显式策略，不是运行时拍脑袋猜测
- `PROVIDERS` 注册表顺序本身就是策略的一部分

这也解释了为什么 gateway provider 会放得比较靠前，因为它们往往可以承接更多模型路由。

## 运行时装配：`_make_provider()`

CLI 启动时真正把配置变成 provider 实例的是 `commands.py` 里的 `_make_provider()`。

这里的逻辑并不复杂，因为 provider 选择知识已经被前移到 config + registry：

- `openai_codex` 走 `OpenAICodexProvider`
- `custom` 走 `CustomProvider`
- `azure_openai` 走 `AzureOpenAIProvider`
- 其余默认走 `LiteLLMProvider`

最后再统一把 `temperature / max_tokens / reasoning_effort` 写进 provider 的 `generation` 默认设置。

这说明装配层只是“实例化哪种 provider”，而不是“决定 provider 规则”。

## 默认主干实现：`LiteLLMProvider`

`LiteLLMProvider` 是项目里最重要的默认 provider 实现，承接了绝大多数标准 provider、gateway 和本地 provider。

### 它解决的核心问题

LiteLLMProvider 的价值不只是“接 LiteLLM”，而是把 registry 里的 provider 规则真正落地成请求转换行为：

- 自动解析 gateway / local 模式
- 自动设置环境变量
- 自动处理 model prefix
- 支持 provider-specific model overrides
- 对支持 prompt caching 的 provider 注入 `cache_control`

### 这层最成熟的几个细节

#### 1. model 名规范化

`_resolve_model()` 会根据 gateway 或 provider spec 改写最终请求里的 model 名。例如：

- gateway 可能要求统一前缀
- 某些 provider 需要 strip 原始前缀再重新拼接
- 显式 provider prefix 会先 canonicalize 再处理

也就是说，用户写的 model 名和真正发给底层的 model 名，可能不是同一个，但这个差异被很好地收在 Provider 层内部。

#### 2. prompt caching 注入

`_supports_cache_control()` 和 `_apply_cache_control()` 会根据 provider 能力，在 system message 和最后一个 tool 上注入 `cache_control`。这不是简单全量打标，而是很克制地选择最有价值的部分做缓存提示。

#### 3. tool_call id 兼容

一些 provider 对 tool call id 的长度和字符集要求很严格。`LiteLLMProvider` 会把 `tool_calls[].id` 和 `tool_call_id` 一起规范化，保证 assistant tool call 和 tool result 的 linkage 不会断掉。

这个细节非常关键，因为一旦 ID 对不上，严格 provider 会直接拒绝消息序列。

#### 4. 多 choice 合并

某些 provider 会把文本内容和 tool_calls 分散在多个 choice 里。`_parse_response()` 会主动合并这些 choice，避免 tool call 丢失。

这体现了 Provider 层真正承担的是“把底层怪异行为修正成统一上层协议”。

## 特例实现一：`AzureOpenAIProvider`

Azure OpenAI 之所以单独实现，不是因为“名字不一样”，而是它的协议细节已经明显偏离标准 OpenAI-compatible 路线。

它有几个关键差异：

- URL 中的 model 实际是 deployment name
- 用 `api-key` header，而不是 `Authorization: Bearer`
- 使用 `max_completion_tokens`，不是 `max_tokens`
- API version 被固定为 `2024-10-21`

这说明 Azure OpenAI 在这个项目里被正确地视为“协议变体”，而不是只靠 LiteLLM 做轻包装。

另外它还做了一个比较实用的兼容判断：某些推理模型或带 `reasoning_effort` 的部署，不再发送 `temperature`，避免触发 Azure 侧参数不兼容。

## 特例实现二：`OpenAICodexProvider`

`OpenAICodexProvider` 更特殊，因为它走的是 ChatGPT/Codex Responses API，而不是常规 chat completion。

它的主要工作不是“发 HTTP 请求”这么简单，而是做协议转换：

- 把 OpenAI 风格 `messages` 转成 Responses API 的 `instructions + input items`
- 把 tool schema 从 function-calling 结构改成 Codex flat tool 格式
- 通过 SSE 流消费增量事件
- 把 `function_call` 和参数增量重新组装成统一 `ToolCallRequest`

这类 provider 已经不是“换个模型后端”，而是“换一整套消息协议”。但由于最终仍然产出统一 `LLMResponse`，上层完全不需要知道这件事。

这就是 Provider 适配层设计成功的地方。

## 这一层到底屏蔽了哪些差异

从源码看，Provider 层真正帮上层屏蔽掉了这些问题：

### 请求格式差异

不同 provider 对 messages、tool schema、header、URL、token 参数的要求不同，这些都被收在各自 provider 实现里。

### model 路由差异

网关 provider、本地 provider、显式前缀 provider 的 model 处理规则都不同，这些通过 registry 和 `_resolve_model()` 统一解决。

### 工具调用协议差异

不同 provider 的 tool call id、参数格式、tool call payload 结构不一致，但最终都被转成统一 `ToolCallRequest`。

### 容错与降级差异

有的 provider 支持图片，有的不支持；有的错误值得重试，有的不值得；有的需要规避空 content。这些兼容逻辑都被封在 base provider 和具体实现里。

## 设计取舍

这层设计有几个很明确的取舍：

### 1. 注册表优先，而不是实现类优先

Provider 规则知识尽量集中在 `registry.py`，避免散落在各实现类和调用方。

### 2. 接受多种接入后端并存

项目没有强迫所有 provider 都走一套技术路径，而是允许：

- LiteLLM 包装
- direct HTTP provider
- OAuth provider
- SSE / Responses API provider

这比硬做一个过度抽象、更脆弱的统一层要务实得多。

### 3. 让上层只面对统一返回协议

不管底层多复杂，最终上层只看到统一 `LLMResponse` 和统一 `ToolCallRequest`。这保证了 `AgentLoop` 不会被 provider 差异污染。

## 如果要新增一个 Provider，应该先看什么

1. 这个 provider 属于标准、gateway、本地、direct 还是 OAuth
2. `config/schema.py` 是否已有对应配置字段
3. `providers/registry.py` 应如何增加 `ProviderSpec`
4. 能否复用 `LiteLLMProvider`，还是必须新写 provider 类
5. 是否需要补消息清洗、tool call、model prefix、错误兼容逻辑
6. 是否要补 provider 匹配和响应解析测试

## 总结

Provider 适配层最核心的价值，是把“多模型后端”这件事从 Agent 主循环里完全剥离出来。`LLMProvider` 定义统一调用契约，`ProviderSpec` 集中表达路由和兼容规则，`LiteLLMProvider` 承接大多数通用 provider，而 Azure/Codex 这类协议特例则单独实现。

这套设计的优点是非常明确的：上层只需要统一 messages 和统一 tool schema，就能在多个 provider 之间切换。代价是 Provider 层本身会比较工程化，承担不少协议补丁和兼容处理。但这正是适配层应该承担的复杂度。
