# Agent Harness Backend

[简体中文](README.md)

Agent Harness is a workbench for orchestrating and observing agents. This project provides the Python runtime. Its companion project, `agent-harness-frontend`, provides the Vue interface. The two projects deploy independently and communicate over HTTP and SSE.

Maintained by **AGI|林溪**, Senior AI Engineer.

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
