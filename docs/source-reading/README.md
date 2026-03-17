# nanobot 源码阅读文档

这组文档面向两个目标：

1. 帮助第一次接触 `nanobot` 的读者快速建立系统级心智模型。
2. 为二次开发者提供可检索的模块说明、扩展入口和阅读顺序。

## 推荐阅读顺序

1. `00-项目总览.md`
2. `01-启动与入口链路.md`
3. `02-消息主链路.md`
4. `03-Agent Loop 详解.md`：Agent 主循环（`AgentLoop`）详解
5. `04-工具系统设计.md`
6. `05-Provider 适配层.md`：模型提供方适配层（`Provider`）
7. `06-Channel 接入层.md`：渠道接入层（`Channel`）
8. `08-会话、记忆与上下文管理.md`
9. `07-配置系统与运行时约束.md`
10. `09-定时任务与后台服务.md`
11. `10-测试地图与质量保障.md`
12. `11-扩展开发指南.md`

## 文档分层

- 总览层：项目目标、目录、运行方式、核心角色
- 主链路层：启动、消息流、Agent 主循环（`AgentLoop`）
- 模块层：工具系统（`Tools`）、模型提供方（`Providers`）、渠道接入（`Channels`）、配置（`Config`）、会话与记忆（`Session` / `Memory`）、定时任务与心跳（`Cron` / `Heartbeat`）
- 工程层：测试地图、扩展开发

## 术语约定

为避免文档语言和源码名脱节，后续统一使用“中文说明 + 英文源码名”的写法，例如：

- Agent 主循环（`AgentLoop`）
- 消息总线（`MessageBus`）
- 上下文构建器（`ContextBuilder`）
- 会话管理器（`SessionManager`）
- 提供方注册表（`Provider Registry`）
- 渠道管理器（`ChannelManager`）

这样做的目的不是翻译所有术语，而是让读者在中文叙述和源码跳转之间能直接对齐。

## 阅读方法

- 先看入口，再看主链路，不要一开始就逐个目录平铺阅读。
- 先建立“消息如何流动”的整体模型，再深入看单个模块的抽象。
- 读实现时优先关注状态对象、注册点和边界条件，而不是先看所有细节分支。

## 核心源码入口

- CLI 入口：`nanobot/__main__.py`
- 命令组织：`nanobot/cli/commands.py`
- Agent 主循环（`AgentLoop`）：`nanobot/agent/loop.py`
- 上下文构建器（`ContextBuilder`）：`nanobot/agent/context.py`
- 会话管理器（`SessionManager`）：`nanobot/session/manager.py`
- 渠道管理器（`ChannelManager`）：`nanobot/channels/manager.py`
- 提供方注册表（`Provider Registry`）：`nanobot/providers/registry.py`
- 配置模型（`Config`）：`nanobot/config/schema.py`

## 维护约定

建议后续补文档时统一保留以下小节：

- 这篇文档回答什么问题
- 相关源码文件
- 核心对象
- 运行流程
- 设计取舍
- 扩展点
- 风险与注意事项
