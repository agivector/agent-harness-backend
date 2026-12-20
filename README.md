[English](README.en.md)　·　[本地启动](#本地启动)　·　[Vue 工作台](https://github.com/agivector/agent-harness-frontend)　·　[链路诊断](docs/langfuse.md)　·　[MIT](LICENSE)

# Agent Harness · Python 运行时

Agent Harness 基于 FastAPI 和 SQLite，提供流式对话、工具调度、人工审批、后台任务、检查点恢复及模型评测。配套 Vue 工作台通过 HTTP 和 SSE 接入。

**部署范围**为可信环境中的单用户、单进程实例。模型配置和常规工具策略由实例共享。会话目录按编号分开，服务尚未提供多租户资源授权或分布式任务调度。

[系统架构](docs/architecture.md) · [完整 DDL](app/infrastructure/persistence/schema.sql) · [集成验收](docs/workshop.md) · [功能迁移清单](docs/migration-status.md)

![Agent Harness Python 运行时 · AgentScope 调研中的工具调用、回答和执行观测](docs/images/workbench.png)

## 执行链路样本

AgentScope 调研请求在 [Vue 工作台](https://github.com/agivector/agent-harness-frontend) 中展示回答及工具记录。对应的 Langfuse 链路记录了两次 `web_fetch` 和后续的 `get_time`。以下数据来自同一次执行，仅用于说明指标口径。

| 整轮耗时 | 累计用量 | 第一次模型调用 | 第二次模型调用 |
| --- | --- | --- | --- |
| **19.30 秒** | **约 6.1 万 Token** | 0.88 秒 · 1,631 Token | 1.18 秒 · 7,058 Token |

前两列统计完整回合，后两列只列出最初两次调用。截图中的版本信息来自当次模型回答。

<details>
<summary><strong>展开查看同一任务的 Langfuse 执行链路</strong></summary>

![Langfuse 中的模型调用、网页抓取和工具执行耗时](docs/images/langfuse-trace.png)

</details>

[聊天路由](app/api/routes/chat.py) 负责请求生命周期，[Agent Loop](app/application/agent_service.py) 编排模型与工具，[模型适配器](app/infrastructure/llm/client.py) 解析服务端响应，[观测模块](app/infrastructure/observability.py) 关联各阶段耗时。工具失败与回合成功可以同时发生，判定规则见[链路诊断](docs/langfuse.md)。

## 产品能力

- 对话支持流式回复、会话标题搜索、置顶、重命名、历史分页、记忆和待办。长对话会自动压缩模型上下文，聊天记录单独保存。
- 模型支持本地 Mock、OpenAI 兼容服务、连接测试和配置档案。切换模型后，新配置从下一轮开始生效。
- 执行过程支持工具调用、技能、子代理、人工审批和轨迹观测。MCP 插件可按会话启用。
- Agent 写入工作区的 HTML 可在聊天中预览或在新标签页打开。同名写入保留各自的预览版本。

[产品迭代历史](docs/changelog.md)

## 整体架构

工作台通过 HTTP 读取会话，通过 SSE 接收实时执行事件。后端以单进程运行，主代理和子代理共用工具调度与审批逻辑。查看旧消息直接查询 SQLite，不需要把整段聊天重新送给模型。

[![Agent Harness 系统架构，包含工作台、API、Agent Loop、模型与工具适配及持久化](docs/images/architecture.png)](docs/images/architecture.svg)

[可编辑 SVG](docs/images/architecture.svg) · [高清 PNG](docs/images/architecture.png) · [阅读完整架构设计](docs/architecture.md) · [会话管理](app/application/session_service.py) · [执行循环](app/application/agent_service.py) · [SQLite 仓储](app/infrastructure/persistence/sqlite_session_repository.py)

### 功能版本与运行边界

版本编号标识功能阶段。前端和后端应配套升级。任务、文件、评测和实验的入口位于对话区右上角的「工作台」。

| 阶段 | 功能 | 运行边界 |
| --- | --- | --- |
| V0.3 | 会话搜索、置顶、历史分页、空闲缓存回收 | 导航分页和模型上下文独立，完整历史保存在 SQLite |
| V0.4 | 后台任务、事件回放、单步执行、检查点恢复 | 回放只读。仅后台任务可从最近的有效检查点继续 |
| V0.5 | Docker 命令沙箱、工作区文件浏览 | 默认本机执行。Docker 模式仅隔离 `run_command`。文件浏览接口只读 |
| V0.6 | 自动化评测与模型对比 | 每批最多 4 个模型、20 条用例，按文本匹配和可选工具断言评分。外部模型按服务商规则计费 |
| V0.7 | 交互式实验室 | 使用独立的本地 Mock 上下文验证工具调用、失败、权限和上下文压缩 |

## 技术栈

- Python 3.11+
- FastAPI
- Pydantic
- httpx
- pytest

## 本地启动

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
test -f .env || cp .env.example .env
python -m uvicorn app.main:app --host 127.0.0.1 --port 8090
```

默认可访问以下地址。

- 健康检查：`http://127.0.0.1:8090/health`
- OpenAPI：`http://127.0.0.1:8090/docs`

用全新的数据目录启动时，示例配置会自动进入 Mock 模式。另开终端启动配套 Vue 项目，在工作台发送「请计算 17 * 23」，应看到计算器返回 `391`。也可以直接验证 HTTP 接口。

```bash
curl -sS http://127.0.0.1:8090/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"请计算 17 * 23"}'
```

要接入真实模型，在 `.env` 配置 `MODEL_BASE_URL`、`MODEL_ENDPOINT`、`MODEL_API_KEY` 和 `MODEL_NAME`，或者从工作台的「模型设置」配置。已有模型档案以数据目录中保存的当前配置为准。推理强度需要模型服务商支持。

真实模型连通测试需要服务地址、模型名和 API Key。编辑已保存的档案时，可沿用同一接口的密钥。用 `mock` 为模型名称时，按钮只测试本地运行时。

## Langfuse 观测（可选）

在后端执行 `python -m pip install -e '.[observability]'`，设置 `LANGFUSE_ENABLED=true`、`LANGFUSE_BASE_URL`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` 后重启。默认镜像未安装此依赖，构建时可将安装目标改为 `'.[observability]'`。

每轮一条 Trace，按会话关联。默认关闭，配置缺失或上报失败时聊天可继续。启用后的采集范围由 [.env.example](.env.example) 第 05 组控制。

- `LANGFUSE_CAPTURE_MODE=metadata` 为默认值，只上报模型标识、会话编号、耗时、状态和已知用量等元数据。
- `LANGFUSE_CAPTURE_MODE=debug` 还会保存脱敏后的提示词、会话上下文、工具参数和返回结果。自由文本可能包含隐私，限可信开发环境使用。修改后重启后端，历史记录不变。

配置验证与故障排查见 [Langfuse 链路诊断](docs/langfuse.md)。

## 独立部署

先从 `.env.example` 创建 `.env`。

```bash
docker build -t agent-harness-backend .
docker volume create agent-harness-data
docker volume create agent-harness-workspace
docker run --rm -p 127.0.0.1:8090:8090 --env-file .env \
  -e DATA_DIR=/app/data -e WORKSPACE_ROOT=/app/workspace \
  -v agent-harness-data:/app/data -v agent-harness-workspace:/app/workspace \
  agent-harness-backend
```

前端单独部署时，将 `CORS_ORIGINS` 设为用户实际访问的前端 Origin。若调整容器内的 `APP_PORT`，同步更新端口映射。以下是模型和前端 Origin 的配置示例。

```env
APP_HOST=0.0.0.0
APP_PORT=8090
CORS_ORIGINS=https://your-frontend.example.com
MODEL_BASE_URL=https://api.example.com
MODEL_ENDPOINT=/chat/completions
MODEL_API_KEY=replace-me
MODEL_NAME=your-model
```

推荐在本地或受控网络内单实例运行。会话、配置和审批由同一个后端进程管理，面向多人部署需要统一的身份校验、会话隔离和工具执行隔离。备份或提交文件时，单独保护 `.env`、`data/` 和工作区。模型档案和 MCP 配置可能包含凭据。

## 测试

```bash
pytest -q
```

架构和设计模式说明见 `docs/architecture.md`。

## 运行目录

- `DATA_DIR` 默认使用 `~/.agent-harness/data`，保存数据库和部署配置。
- `WORKSPACE_ROOT` 默认使用 `~/.agent-harness/workspace`。文件工具、命令工作目录和 HTML 文件预览按会话编号分目录。删除会话保留磁盘产物。
- `TEMP_DIR` 默认使用 `~/.agent-harness/temp`。每次内置命令使用独立临时目录，执行结束清理。默认的 local 命令具有宿主进程权限。

已有环境变量和 .env 配置优先。切换目录不会搬迁旧数据。

### Docker 命令沙箱

适用于直接运行在宿主机、可以使用本机 Docker 的后端。准备可信镜像，例如 `docker pull alpine:3.21`，在后端 `.env` 设置以下两项后重启。

```env
COMMAND_EXECUTOR=docker
SANDBOX_IMAGE=alpine:3.21
```

每段 `run_command` 创建独立容器，禁用外部网络，根文件系统只读，当前会话目录可写。缺少 Docker 或镜像时返回失败。命令仍走守卫与审批。默认后端部署镜像没有内置 Docker CLI。该开关不覆盖 Python 文件工具、MCP 服务、网页访问或模型连接。使用 `VERIFY_DOCKER=1 pytest -q tests/test_sandbox.py` 运行本机容器验收。

## SQLite 存储

[完整建库脚本 schema.sql](app/infrastructure/persistence/schema.sql) 包含 SQLite v4 的 13 张业务表、索引、外键、约束和中文注释。脚本可独立初始化空库。应用启动仍按 [MIGRATIONS](app/infrastructure/persistence/database.py) 和 `PRAGMA user_version` 执行缺失版本。

| 版本 | 迁移脚本 | 结构变更 |
| --- | --- | --- |
| v1 | [001_init.sql](app/infrastructure/persistence/migrations/001_init.sql) | 会话、模型、消息、工具、记忆、待办、上下文与 MCP 配置 |
| v2 | [002_session_pin.sql](app/infrastructure/persistence/migrations/002_session_pin.sql) | 会话置顶及排序索引 |
| v3 | [003_execution.sql](app/infrastructure/persistence/migrations/003_execution.sql) | 回合输入与回答、后台标记、步骤和检查点 |
| v4 | [004_evaluations.sql](app/infrastructure/persistence/migrations/004_evaluations.sql) | 评测批次与报告快照 |

**部署升级**。默认数据库路径为 `~/.agent-harness/data/agent-harness.db`，可通过 `DATA_DIR` 指定持久化目录。升级前停服并备份整个数据目录。v1 至 v3 库会自动补齐到 v4，旧版后端无法直接打开 v4 库。已有数据库禁止重复执行全量建库脚本。旧版 JSON 转换工具的输出范围见[迁移清单](docs/migration-status.md)。

**结构维护**。新增迁移时，在 `migrations/` 编写带注释的 SQL 并追加到 `MIGRATIONS`。以下命令在后端根目录执行。生成器使用两个内存数据库对照最终结构，不读取业务数据。请将快照与迁移一起维护。

```bash
python -m app.infrastructure.persistence.generate_schema
python -m app.infrastructure.persistence.generate_schema --check
python -m pytest -q tests/test_schema.py
```

生成器支持当前项目格式的建表、追加列、建索引及版本登记。新增其他迁移语法时需扩展生成规则。只读检查在快照缺失或与生成结果不一致时返回非零退出码。

单进程运行，重启时将执行中的回合标为中断，保留有检查点的主动暂停任务。会话和模型编号在数据库中为 64 位整数，API 传递十进制字符串。时间使用北京时间，精确到秒。模型密钥、MCP 配置、消息、工具结果、检查点和评测内容在数据库中可直接读取，请限制数据目录及备份的访问权限，工作区请与数据目录分开。

### 会话接口与升级注意事项

请配套升级前后端。列表和历史接口省略参数时也会分页。原来一次获取全部数据的客户端需要循环翻页。

| 请求 | 行为 |
| --- | --- |
| `GET /api/sessions?q=调研&limit=30&offset=0` | 按标题子串搜索，置顶优先、同组按创建编号倒序。默认 30 个，最多 500 个，按 `hasMore` 继续 |
| `GET /api/sessions/42` | 只取元数据，页外会话不等于已删除 |
| `POST /api/sessions/pin` | 提交 `{"sessionId":"42","pinned":true}`，传 `false` 取消置顶 |
| `GET /api/history?sessionId=42&limit=40` | 最新一页按时间正序返回。默认 40 条，最多 200 条 |
| `GET /api/history?sessionId=42&limit=40&before=80` | 读取序号小于 80 的消息。将上一页的 `nextBefore` 作为 `before`，直到返回 `null` |

搜索、置顶、删除后从列表第一页重新查询。置顶不改变省略会话 ID 时的聊天目标。执行环境默认缓存 16 个会话，按需清理空闲会话。生成、排队及审批中的回合受保护。运行时只保留最近 40 条聊天消息，模型上下文独立保存，完整历史及旧 HTML 版本仍可读取。

## MCP 服务配置

在输入框下方打开「插件」，勾选「回显示例」，发送 `MCP 回显：你好` 即可验证工具调用。同一个菜单中的「管理插件」支持表单、JSON、连接测试和保存。每次发送时只连接本会话选中的插件。如果某个插件连接失败，可以移除它并重发原消息。

stdio 服务由部署者在 `DATA_DIR/mcp-servers.json` 中登记，默认位置是 `~/.agent-harness/data/mcp-servers.json`。下面展示一个独立的服务 ID。

```json
{
  "mcpServers": {
    "my-service": {
      "name": "我的 MCP 服务",
      "command": "/path/to/mcp-server",
      "args": []
    }
  }
}
```

`command` 填后端环境中可执行的程序，`args` 中每项对应一个参数。`env` 可选，用来补充服务需要的环境变量。更新部署者文件后，重启后端或调用 `POST /api/mcp/reload` 读取更新。网页中的 stdio 档案使用相同的启动参数和环境变量。

远程服务使用 Streamable HTTP。在后端设置 `MCP_HTTP_URLS`，以逗号分隔允许连接的完整端点。然后在插件编辑器填入 URL 和 Headers。JSON 使用相同字段，例如 `{"mcpServers":{"docs":{"url":"https://example.com/mcp","headers":{"Authorization":"Bearer YOUR_TOKEN"}}}}`。保存后，Header 和环境变量只回显名称，留空会保留同一目标的既有值。

本机开发可直接打开插件编辑器。远程编辑需要设置 `MCP_ADMIN_TOKEN`，通过页面输入令牌。客户端选中的插件按会话隔离，当前用户数据存储仍使用单机模式。独立部署时把前后端放在相同访问控制范围内。网页档案保存到 `DATA_DIR/agent-harness.db`，部署者应保管该目录。

## 注释与日志

`app/` 下的 Python 文件以模块文档字符串记录作者、时间和描述。类和方法用中文说明职责，涉及约束、并发、返回值或副作用时一并注明。运行 `pytest -q tests/test_source_docs.py` 可以检查覆盖情况。

`LOG_LEVEL=INFO` 展示启动、会话、对话、工具、审批和模型等关键事件。`LOG_LEVEL=DEBUG` 额外显示模型步骤和持久化记录。对话日志使用会话 ID、字符数、耗时和 Token 等字段。

集成环境、验收步骤和异常判定见[集成验收手册](docs/workshop.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

维护者 **AGI|林溪**
