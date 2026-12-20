[简体中文](README.md)　·　[Quick start](#quick-start)　·　[Vue workbench](https://github.com/agivector/agent-harness-frontend/blob/main/README.en.md)　·　[Agent traces](docs/langfuse.md)　·　[MIT](LICENSE)

# Agent Harness · Python runtime

Agent Harness provides streaming chat, tool execution, approvals, background tasks, checkpoint recovery and model evaluation through FastAPI. The Vue workbench connects over HTTP and SSE. Deploy one backend process per data directory in a trusted, single-user environment. Model settings and tool policies are shared across sessions.

[Architecture](docs/architecture.md) · [SQLite schema](app/infrastructure/persistence/schema.sql) · [Integration checks](docs/workshop.md)

![Agent Harness Python runtime · Tool calls and execution details for an AgentScope research task](docs/images/workbench.png)

## Execution trace

In this AgentScope research request, the [Vue workbench](https://github.com/agivector/agent-harness-frontend/blob/main/README.en.md) displays the answer alongside two `web_fetch` calls and a subsequent `get_time` request. The figures below describe one recorded turn.

| Total time | Token usage | First model call | Second model call |
| --- | --- | --- | --- |
| **19.30 s** | **≈ 61k** | 0.88 s · 1,631 tokens | 1.18 s · 7,058 tokens |

These totals cover the full turn. The image shows part of the trace, and the answer reflects that particular run.

<details>
<summary><strong>Expand the Langfuse trace for this task</strong></summary>

![Langfuse trace showing model calls, web requests and tool execution](docs/images/langfuse-trace.png)

</details>

The [chat route](app/api/routes/chat.py) controls the request lifecycle. The [agent loop](app/application/agent_service.py) invokes the [model adapter](app/infrastructure/llm/client.py) and tools. The [tracing integration](app/infrastructure/observability.py) records their outcomes separately.

## Features

- Streaming chat with persistent sessions, renaming, memory and to-do lists. Long conversations compact the model context while preserving the chat transcript.
- OpenAI-compatible models, an offline Mock mode, connection checks and model profiles. Model changes take effect on the next turn.
- Multi-step tool execution, skills, subagent delegation, human approvals and execution traces.
- Per-session MCP plugin selection and in-chat previews for HTML that the agent writes to the workspace. Each write keeps its preview version, including writes to the same filename.

## Session architecture

The Vue workbench reads titles and message pages independently of the model context. The backend retains a recent message window and protects queued or running turns from eviction. SQLite keeps the full transcript. See the [architecture](docs/architecture.md) for execution boundaries.

[![Agent Harness runtime architecture](docs/images/architecture.png)](docs/images/architecture.svg)

Open 工作台 from the chat header. Background tasks support read-only replay, approvals, cancellation, stepping and recovery from the latest safe checkpoint. Browse the active session’s files, evaluate up to four model configurations on the same cases, or run offline Mock experiments. Reports persist independently of chat sessions.

Upgrade both applications together. Back up the data directory before the first start. SQLite versions 1 through 3 migrate to v4 automatically. Session lists now default to 30 items with title search (`q`), `offset` and `hasMore`. History defaults to 40 messages. Pass `nextBefore` as `before` until it is null. Use `POST /api/sessions/pin` with `{"sessionId":"42","pinned":true}` to pin a session.

## Database schema

[The complete DDL](app/infrastructure/persistence/schema.sql) initializes an empty SQLite v4 database with 13 application tables. Existing installations use the [ordered migrations](app/infrastructure/persistence/database.py) at startup. Stop the service and back up the data directory before upgrading.

After registering a migration, run `python -m app.infrastructure.persistence.generate_schema` from the backend root. Run the same command with `--check` for read-only validation. The [schema tests](tests/test_schema.py) compare the standalone database with one initialized through application migrations.

## Quick start

Run the following commands from the backend directory with Python 3.11 installed.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
test -f .env || cp .env.example .env
python -m uvicorn app.main:app --host 127.0.0.1 --port 8090
```

On Windows PowerShell, use `py -3.11 -m venv .venv` and `.\.venv\Scripts\Activate.ps1`.

By default, SQLite data lives in `~/.agent-harness/data`, session files in `~/.agent-harness/workspace/<session-id>`, and temporary command files in `~/.agent-harness/temp`. Override these with `DATA_DIR`, `WORKSPACE_ROOT`, and `TEMP_DIR`. Changing paths leaves existing files in place. Local commands retain host permissions. On a host with Docker and a trusted local image, set `COMMAND_EXECUTOR=docker` and `SANDBOX_IMAGE=alpine:3.21` to isolate run_command. This setting does not cover MCP or other tools.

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

The [trace diagnostics](docs/langfuse.md) cover a successful calculator call and a division-by-zero error. Both requests complete, with distinct tool outcomes.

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

Run `python -m pytest -q` for backend tests. See the Chinese reference docs for [architecture](docs/architecture.md), [product changelog](docs/changelog.md), [migration coverage](docs/migration-status.md) and [integration acceptance criteria](docs/workshop.md). The legacy converter writes JSON files. The current runtime reads SQLite and does not automatically import those files.

## License

Released under the [MIT License](LICENSE).

Maintained by **AGI|林溪**.
