[简体中文](README.md)　·　[Quick start](#quick-start)　·　[Vue workbench](https://github.com/agivector/agent-harness-frontend/blob/main/README.en.md)　·　[Agent traces](docs/langfuse.md)　·　[MIT](LICENSE)

![Agent Harness Python runtime · Tool calls and execution details for an AgentScope research task](docs/images/workbench.png)

**Agent Harness** is a Python and FastAPI runtime for agents that use tools. Follow a request from the first model call through approvals, tool results and the final streamed answer.

## From the workbench to a trace

**“How far has AgentScope 2.0 progressed?”** The [Vue workbench](https://github.com/agivector/agent-harness-frontend/blob/main/README.en.md) above shows the answer and web requests. The Langfuse trace below shows when the model called `web_fetch`, returned to the loop and requested `get_time`.

| Total time | Token usage | First model call | Second model call |
| --- | --- | --- | --- |
| **19.30 s** | **≈ 61k** | 0.88 s · 1,631 tokens | 1.18 s · 7,058 tokens |

These totals cover the full turn. The image shows part of the trace, and the answer reflects that particular run.

<details>
<summary><strong>Expand the Langfuse trace for this task</strong></summary>

![Langfuse trace showing model calls, web requests and tool execution](docs/images/langfuse-trace.png)

</details>

Follow [the chat route](app/api/routes/chat.py) → [the agent loop](app/application/agent_service.py) → [the model adapter](app/infrastructure/llm/client.py) → [the tracing code](app/infrastructure/observability.py). For an offline example, [compare two calculator calls](docs/langfuse.md) and see why a tool can fail even when the chat returns a reply.

## Features

- Streaming chat with persistent sessions, renaming, memory and to-do lists. Long conversations compact the model context while preserving the chat transcript.
- OpenAI-compatible models, an offline Mock mode, connection checks and model profiles. Model changes take effect on the next turn.
- Multi-step tool execution, skills, subagent delegation, human approvals and execution traces.
- Per-session MCP plugin selection and in-chat previews for HTML that the agent writes to the workspace. Each write keeps its preview version, including writes to the same filename.

## Quick start

Run the following commands from the backend directory with Python 3.11 installed.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp .env.example .env
mkdir -p workspace
WORKSPACE_ROOT=./workspace python -m uvicorn app.main:app --host 127.0.0.1 --port 8090
```

On Windows PowerShell, use `py -3.11 -m venv .venv` and `.\.venv\Scripts\Activate.ps1`. Set the workspace with `$env:WORKSPACE_ROOT = './workspace'` before starting Uvicorn.

The example configuration starts in Mock mode with a fresh data directory. Send `请计算 17 * 23` in the workbench or call the chat endpoint. The calculator should return `391`.

```bash
curl -sS http://127.0.0.1:8090/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"请计算 17 * 23"}'
```

[Health check](http://127.0.0.1:8090/health) · [OpenAPI](http://127.0.0.1:8090/docs)

Configure a provider through Model Settings in the workbench or set `MODEL_BASE_URL`, `MODEL_ENDPOINT`, `MODEL_API_KEY`, and `MODEL_NAME` in `.env`. A saved active configuration in the data directory takes precedence over environment defaults. Reasoning effort depends on provider support.

To verify a provider connection, enter its URL, model name, and API key. A saved profile can reuse its key for the same endpoint. Select `mock` as the model name to test the local runtime.

## MCP plugins

- In Mock mode, select **回显示例** (Echo demo) under **插件** (Plugins) and send `MCP 回显：你好`.
- Register local stdio commands and their arguments and environment in `DATA_DIR/mcp-servers.json`.
- Add the exact Streamable HTTP endpoint to `MCP_HTTP_URLS` before connecting to it. **管理插件** (Manage Plugins) accepts forms or JSON, including HTTP headers, and can test tool discovery.
- If a selected plugin fails to connect, the workbench can remove that plugin and retry the original message.
- Set `MCP_ADMIN_TOKEN` to enable plugin profile management beyond loopback. Managed plugin profiles and model profiles may contain credentials, so keep the data directory private.

## Optional Langfuse tracing

Install `python -m pip install -e '.[observability]'` in the backend environment. Set `LANGFUSE_ENABLED=true`, the project instance URL in `LANGFUSE_BASE_URL`, and the project keys in `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. Restart the backend. The default Docker image omits this extra. Use `'.[observability]'` as the install target during the image build to include it.

Each JSON or SSE turn has one trace grouped by session. Search for the ID logged by `langfuse_turn`. Inspect plugin connections, model calls, tool execution, approvals, subagents and session saves. Tracing is off by default. Missing configuration or failed exports do not stop chat. The default `LANGFUSE_CAPTURE_MODE=metadata` includes session and model IDs, timing, status and known provider usage. Mock estimates are excluded.

Use `LANGFUSE_CAPTURE_MODE=debug` only in a trusted development environment. It also records filtered prompts, chat history, tool schemas, calls, results, approvals and error types. Each input and output is limited to 16,000 characters plus a truncation marker. Free text can still contain private data. Restart the backend after changing the mode. Previous traces are unaffected. See section 05 of [.env.example](.env.example).

Try `8 * 9` and then `8 / 0` with the Mock model. The second turn completes with a failed calculator observation. See the [Chinese walkthrough](docs/langfuse.md) for commands and source links.

## Docker deployment

Create `.env` from `.env.example` before running the container.

```bash
docker build -t agent-harness-backend .
docker volume create agent-harness-data
docker volume create agent-harness-workspace
docker run --rm -p 127.0.0.1:8090:8090 --env-file .env \
  -e DATA_DIR=/app/data -e WORKSPACE_ROOT=/app/workspace \
  -v agent-harness-data:/app/data -v agent-harness-workspace:/app/workspace \
  agent-harness-backend
```

Set `CORS_ORIGINS` to the frontend's full browser origin. If you change the container's `APP_PORT`, update the port mapping too. Run one backend instance locally or in a controlled network. A shared deployment requires authentication, session-level access controls and isolation for tool execution. Keep `.env`, `data/` and workspace files out of public commits.

## Development

Run `python -m pytest -q` for backend tests. See the Chinese reference docs for [architecture](docs/architecture.md), [product changelog](docs/changelog.md), [migration coverage](docs/migration-status.md) and the [hands-on workshop](docs/workshop.md). The [Chinese README](README.md#旧数据导入) also describes the offline legacy-data import.

## License

Released under the [MIT License](LICENSE).

Maintained by **AGI|林溪**.
