# Agent Harness Backend 架构说明

- 作者：AGI|林溪
- 时间：2026-12-09
- 描述：面向初学者说明后端分层、依赖方向和设计模式。

## 1. 为什么要分层

如果把 HTTP、模型请求、工具执行和会话保存全部写在一个文件里，代码一开始很快，但后续很难测试和替换。这个项目采用四层结构：

```text
api            HTTP 协议适配：参数校验、SSE 输出
  ↓
application    用例编排：Agent Loop、审批、会话、运行时门面
  ↓
domain         核心对象和规则：Message、Guardrails、端口接口
  ↑
infrastructure 技术实现：OpenAI、MCP、JSON Repository、内置工具
```

依赖方向的关键点是：`domain` 不导入 FastAPI、httpx 或文件系统实现。

## 2. 设计模式

| 模式 | 代码位置 | 解决的问题 |
|---|---|---|
| Strategy | `infrastructure/tools/builtin.py` | 每个工具都有统一接口，可独立增加或替换 |
| Adapter | `infrastructure/llm/client.py`、`infrastructure/mcp/stdio_client.py` | 把外部协议转换为领域层统一接口 |
| Repository | `domain/repositories.py`、`json_session_repository.py` | 应用层不关心会话存储在 JSON 还是数据库 |
| Factory | `create_model()`、`ApplicationRuntime._create_harness()` | 把复杂对象创建集中到一个位置 |
| Observer | `AgentHarness.chat(..., emit)` | Agent 执行事件实时推送给 SSE，但不依赖 FastAPI |
| Facade | `ApplicationRuntime`、`AgentHarness` | 给 API 层提供少量稳定入口，隐藏内部协作细节 |

## 3. 一次对话的流程

1. API 接收 `POST /api/chat/stream`。
2. SessionStore 找到会话并取得独立的 AgentHarness。
3. 输入先通过 Guardrails。
4. AgentHarness 组装 system、Skills、历史和新输入。
5. 模型返回文本或 tool_calls。
6. tool_calls 先经过工具守卫和人工审批，再由 Toolbox 执行。
7. 工具观察写回 messages，模型继续推理。
8. 模型不再调用工具时结束循环。
9. 最终回答写入历史，必要时触发上下文压缩。
10. Observer 事件被 API 转换成 SSE 发给 Vue 前端。

## 4. 如何替换实现

- 换模型协议：实现 `domain.ports.ChatModel`。
- 换数据库：实现 `domain.repositories.SessionRepository`。
- 加工具：创建一个 `Tool` 并注册到 `Toolbox`。
- 加 API：在 `api/routes` 新建路由，不要把业务逻辑写进路由。

