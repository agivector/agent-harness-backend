[English](README.en.md)　·　[本地启动](#本地启动)　·　[Vue 工作台](https://github.com/agivector/agent-harness-frontend)　·　[观测实战](docs/langfuse.md)　·　[MIT](LICENSE)

![Agent Harness Python 运行时 · AgentScope 调研中的工具调用、回答和执行观测](docs/images/workbench.png)

**Agent Harness** 是用 Python 和 FastAPI 实现的智能体运行时。从一条消息出发，你可以跟着源码看模型怎样选工具、等待审批，再根据工具结果生成回复。

## 从工作台追到模型调用

**「AgentScope 2.0 进展如何？」** 上图是 [Vue 工作台](https://github.com/agivector/agent-harness-frontend) 中的回答和工具记录。展开下方同一任务的 Langfuse 链路，可以看到模型先发起两次 `web_fetch`，读取结果后又请求 `get_time`。

| 整轮耗时 | 累计用量 | 第一次模型调用 | 第二次模型调用 |
| --- | --- | --- | --- |
| **19.30 秒** | **约 6.1 万 Token** | 0.88 秒 · 1,631 Token | 1.18 秒 · 7,058 Token |

前两列统计完整回合，后两列只列出最初两次调用。截图中的版本信息来自当次模型回答。

<details>
<summary><strong>展开查看同一任务的 Langfuse 执行链路</strong></summary>

![Langfuse 中的模型调用、网页抓取和工具执行耗时](docs/images/langfuse-trace.png)

</details>

按执行顺序读源码，从[聊天入口](app/api/routes/chat.py)进入 [Agent Loop](app/application/agent_service.py)，再看[模型适配器](app/infrastructure/llm/client.py)和[观测模块](app/infrastructure/observability.py)。想自己跑一次，可以用[计算器实战教程](docs/langfuse.md)对比两轮结果，定位一次「聊天成功、工具失败」的原因。

## 产品能力

- 对话支持流式回复、会话重命名、历史恢复、记忆和待办。长对话会自动压缩模型上下文，聊天记录单独保存。
- 模型支持本地 Mock、OpenAI 兼容服务、连接测试和配置档案。切换模型后，新配置从下一轮开始生效。
- 执行过程支持工具调用、技能、子代理、人工审批和轨迹观测。MCP 插件可按会话启用。
- Agent 写入工作区的 HTML 可在聊天中预览或在新标签页打开。同名写入保留各自的预览版本。

[产品迭代历史](docs/changelog.md)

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
cp .env.example .env
mkdir -p workspace
WORKSPACE_ROOT=./workspace python -m uvicorn app.main:app --host 127.0.0.1 --port 8090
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

详见[两轮计算实战与排错](docs/langfuse.md)。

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

## 旧数据导入

从后端目录预览将新增的记录数量。

```bash
.venv/bin/python -m app.import_legacy \
  --sessions /path/to/legacy/sessions.json \
  --profiles /path/to/legacy/model-profiles.json \
  --data-dir ./data
```

可以只指定会话或模型档案。预览后先停止正在使用目标目录的后端，再添加 `--apply` 写入并重启。导入会备份现有目标文件，重复导入会跳过已有的旧记录。旧版保存了最后一轮的观测数据，因此导入后的历史回放也以最后一轮为准。

档案导入后在「模型配置」中可以直接查看。API Key 默认留空，可在页面补充，或在首次导入时显式使用 `--include-api-keys`。启用哪个模型仍由当前工作台的模型配置决定。

## MCP 服务配置

在输入框下方打开「插件」，勾选「回显示例」，发送 `MCP 回显：你好` 即可验证工具调用。同一个菜单中的「管理插件」支持表单、JSON、连接测试和保存。每次发送时只连接本会话选中的插件。如果某个插件连接失败，可以移除它并重发原消息。

stdio 服务由部署者在 `DATA_DIR/mcp-servers.json` 中登记，默认位置是 `data/mcp-servers.json`。下面展示一个独立的服务 ID。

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

本机开发可直接打开插件编辑器。远程编辑需要设置 `MCP_ADMIN_TOKEN`，通过页面输入令牌。客户端选中的插件按会话隔离，当前用户数据存储仍使用单机模式。独立部署时把前后端放在相同访问控制范围内。网页档案保存到 `DATA_DIR/mcp-managed.json`，部署者应保管该目录。

## 注释与日志

`app/` 下的 Python 文件以模块文档字符串记录作者、时间和描述。类和方法用中文说明职责，涉及约束、并发、返回值或副作用时一并注明。运行 `pytest -q tests/test_source_docs.py` 可以检查覆盖情况。

`LOG_LEVEL=INFO` 展示启动、会话、对话、工具、审批和模型等关键事件。`LOG_LEVEL=DEBUG` 额外显示模型步骤和持久化记录。对话日志使用会话 ID、字符数、耗时和 Token 等字段。

功能对照见 [功能迁移清单](docs/migration-status.md)。

学习和演示见 [Agent Harness 实操教程](docs/workshop.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

维护者 **AGI|林溪**
