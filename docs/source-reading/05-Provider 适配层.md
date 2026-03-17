# 05 模型提供方适配层（Provider）

## 这篇文档回答什么问题

- 多个模型服务商如何被统一成一个调用接口
- 提供方选择和模型名前缀处理是怎么做的
- 为什么 `registry.py` 是这一层最关键的文件

## 相关源码文件

- `nanobot/providers/base.py`
- `nanobot/providers/registry.py`
- `nanobot/providers/litellm_provider.py`
- `nanobot/providers/azure_openai_provider.py`
- `nanobot/providers/custom_provider.py`
- `nanobot/providers/openai_codex_provider.py`
- `nanobot/config/schema.py`

## 这层要解决的核心问题

从 Agent 主循环（`AgentLoop`）视角看，理想状态是：

- 我只关心 `provider.chat_with_retry(...)`
- 我不关心底层是 OpenAI、Anthropic、OpenRouter、Azure OpenAI 还是本地 Ollama

提供方适配层（`Provider`）存在的意义，就是把这些差异尽量吸收到内部，让上层只面向统一接口。

## 两个核心抽象

### 模型提供方基类（`LLMProvider`）

`nanobot/providers/base.py` 中定义了统一抽象。除了 `chat(...)` 这样的基础调用面之外，还内置了不少“请求清洗”逻辑，例如：

- 清洗空内容消息，避免某些 Provider 因空字符串 400
- 过滤不安全或不兼容的消息字段
- 检测暂时性错误，决定是否重试
- 检测图片输入不支持的错误，并做降级处理

这说明 Provider 层不仅是“转发 API 请求”，还是“兼容性修复层”。

### 提供方规格（`ProviderSpec`）

`nanobot/providers/registry.py` 中的 `ProviderSpec` 是这一层的真正中心。它把各家 Provider 的元数据规则集中到了一个注册表里，包括：

- `name`
- `keywords`
- `env_key`
- `litellm_prefix`
- `skip_prefixes`
- `is_gateway` / `is_local` / `is_direct` / `is_oauth`
- `detect_by_key_prefix`
- `detect_by_base_keyword`
- `default_api_base`
- `strip_model_prefix`
- `model_overrides`

这份结构化元数据直接决定了 Provider 的匹配、回退、环境变量设置和显示行为。

## 为什么 `ProviderSpec` 是这一层最关键的对象

这个项目把“Provider 规则知识”尽量集中在注册表，而不是散落在各个实现类里。这样做有三个明显好处：

- 新增 Provider 时，改动点集中
- 模型选择逻辑更容易保持一致
- `Config`、CLI 状态展示、环境变量推导都能复用同一份元数据

从维护角度说，这比把规则写成大量隐式 `if/else` 要可靠得多。

## Provider 选择逻辑

配置入口在 `Config._match_provider()`。它大致按下面顺序选择 Provider：

1. 如果用户显式指定 `agents.defaults.provider`，直接使用
2. 如果模型名前缀显式匹配某个 Provider，则优先使用
3. 按关键字匹配模型名
4. 本地 Provider 作为局部回退
5. 再按注册表顺序做全局回退

这里有两个结论很重要：

- Provider 选择并不是临时猜测，而是显式策略
- 注册表顺序本身就是策略的一部分

## Provider 类型划分

### 标准提供方（Standard Provider）

如 OpenAI、Anthropic。模型名与 Provider 的对应关系相对直接，通常不需要复杂路由。

### 网关提供方（Gateway Provider）

如 OpenRouter、AiHubMix、SiliconFlow、VolcEngine。这类 Provider 能代理多种模型，因此往往需要：

- 额外 `api_base`
- 模型名前缀改写
- 更高的匹配优先级

### 本地提供方（Local Provider）

如 Ollama、vLLM。它们不一定依赖标准 API key 流程，更多依赖本地服务地址。

### 直连提供方（Direct Provider）

如 `custom` 或 Azure OpenAI，可能绕过 LiteLLM，直接实现自己的请求逻辑。

### OAuth 提供方（OAuth Provider）

如 OpenAI Codex 或 GitHub Copilot，这类 Provider 不完全依赖传统 API key。

## Agent 主循环如何使用这一层

在 `AgentLoop` 里，这一层的使用方式非常简单：

```python
response = await self.provider.chat_with_retry(
    messages=messages,
    tools=tool_defs,
    model=self.model,
)
```

上层完全不关心底层 Provider 是通过 LiteLLM 还是直接 API 实现。这说明架构目标非常明确：差异下沉，接口统一。

## Provider 层里的兼容性工作

这一层不只是“调用某个 SDK”，还会处理很多现实问题：

- 某些 Provider 不接受空消息内容
- 某些 Provider 不支持图片输入
- 某些 Provider 的错误是暂时性错误，值得重试
- 某些网关要求特定模型名前缀
- 某些 Provider 需要清理掉多余字段才能接受请求

这些细节决定了项目能否真正做到“多 Provider 可替换”。

## 设计取舍

### 1. 注册表优先

规则集中在 `registry.py`，比散乱实现更稳。

### 2. 允许多种接入后端

项目没有强迫所有 Provider 走同一种实现路径，而是允许：

- LiteLLM 包装
- 直接 API
- OAuth

### 3. 配置与 Provider 选择联动

`Config` 和 Provider Registry 紧密配合，这使得“用户写什么配置”与“系统最终如何路由”之间关系很清楚。

## 如果要新增一个 Provider，应先看什么

1. `config/schema.py` 里是否已有对应配置字段
2. `providers/registry.py` 应如何添加 `ProviderSpec`
3. 这个 Provider 属于标准、网关、本地、直连还是 OAuth
4. 是否需要自定义实现类，还是直接复用 LiteLLM Provider
5. 是否需要补特殊兼容逻辑和测试

## 阅读建议

理解这一层最好的顺序是：

1. 先读 `config/schema.py` 中的 Provider 配置结构
2. 再读 `providers/registry.py` 中的注册表
3. 再看 `base.py` 的统一接口和兼容逻辑
4. 最后挑一个具体 Provider 实现阅读

如果你准备接新模型服务商，这一层必须读透。
