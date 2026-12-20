"""
作者：AGI|林溪
时间：2026-12-09
描述：验证 FastAPI 健康检查、会话接口和 SSE 对话端点。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes.chat import chat, chat_stream
from app.api.schemas import ChatRequest
from app.application.runtime import ApplicationRuntime
from app.domain.models import ChatResponse, ToolCall
from app.infrastructure.llm.client import MockChatModel
from app.infrastructure.mcp import http_client
from app.main import app, settings


def test_health_and_sessions() -> None:
    """应用启动后应自动创建默认会话。"""
    with TestClient(app) as client:
        assert client.get("/health").json()["status"] == "ok"
        payload = client.get("/api/sessions").json()
        assert payload["sessions"]


def test_streaming_chat_emits_done_event(caplog) -> None:
    """验证 SSE 指标、历史恢复和日志脱敏。"""
    caplog.set_level(logging.INFO, logger="app")
    with TestClient(app) as client:
        session_id = client.post("/api/sessions").json()["session"]["id"]
        message = "请计算 8 * 9"
        with client.stream(
            "POST",
            "/api/chat/stream",
            json={
                "sessionId": session_id,
                "message": message,
            },
        ) as response:
            body = "".join(response.iter_text())
        assert response.status_code == 200
        assert "event: tool" in body
        assert "event: done" in body
        assert "72" in body
        done = json.loads(body.split("event: done\ndata: ", 1)[1].splitlines()[0])
        assert done["durationMs"] >= 0
        assert done["usageTokens"] > 0
        trace_kinds = [event["kind"] for event in done["trace"]]
        assert trace_kinds.index("model_result") < trace_kinds.index("tool_plan")
        assert trace_kinds.index("tool_call") < trace_kinds.index("tool_result")
        history = client.get("/api/history", params={"sessionId": session_id}).json()["history"]
        assert history[-1]["usageTokens"] == done["usageTokens"]
        assert history[-1]["durationMs"] == done["durationMs"]
        assert "chat_started" in caplog.text
        assert "tool_finished tool=calculator" in caplog.text
        assert "chat_finished" in caplog.text
        assert message not in caplog.text


def test_html_artifact_is_available_in_stream_and_restored_history(tmp_path, monkeypatch) -> None:
    """验证文件写入、流式附件以及压缩和重启后的历史预览。"""
    monkeypatch.setattr("app.main.settings", replace(settings, data_dir=tmp_path, workspace_root=tmp_path))
    monkeypatch.setenv("MODEL_NAME", "mock")

    class HtmlWriter(MockChatModel):
        """用固定的模型响应触发真实文件写入工具。"""

        async def chat_stream(self, messages, tools, on_delta):
            """收到工具回执后结束当前回合。"""
            if messages[-1].role == "tool":
                return ChatResponse(content="写入成功")
            arguments = json.dumps({"path": "产物/报告.html", "content": f"<h1>{messages[-1].content}</h1>"})
            return ChatResponse(content="", tool_calls=[ToolCall("html-write", "fs_write", arguments)])

    with TestClient(app) as client:
        runtime = app.state.runtime
        session = runtime.sessions.get(None)
        session.harness.model = HtmlWriter()
        response = client.post("/api/chat/stream", json={"sessionId": session.id, "message": "生成报告"})
        done = json.loads(response.text.split("event: done\ndata: ", 1)[1].splitlines()[0])
        (artifact,) = done["artifacts"]
        assert artifact["path"] == "产物/报告.html"
        history = client.get("/api/history", params={"sessionId": session.id}).json()["history"]
        assert history[-1]["artifacts"] == done["artifacts"]
        url = f"/api/sessions/{session.id}/html/{artifact['id']}"
        preview = client.get(url)
        assert preview.text == "<h1>生成报告</h1>"
        assert "sandbox" in preview.headers["content-security-policy"]
        assert client.get(f"/api/sessions/unknown/html/{artifact['id']}").status_code == 404
        second = client.post("/api/chat", json={"sessionId": session.id, "message": "生成新版报告"}).json()
        (other,) = second["artifacts"]
        second_url = f"/api/sessions/{session.id}/html/{other['id']}"
        assert other["id"] != artifact["id"]
        assert client.get(url).text == "<h1>生成报告</h1>"
        assert client.get(second_url).text == "<h1>生成新版报告</h1>"

        session.harness.model = MockChatModel()
        for turn in range(3, 10):
            response = client.post(
                "/api/chat", json={"sessionId": session.id, "message": f"继续讨论第 {turn} 轮"}
            )
            assert response.status_code == 200
        state = response.json()["state"]
        assert state["lastCompact"]["before"] == 18
        assert state["historySize"] == 18
        assert state["contextHistorySize"] == 7

    with TestClient(app) as client:
        history = client.get("/api/history", params={"sessionId": session.id}).json()["history"]
        assert len(history) == 18
        assert history[0]["content"] == "生成报告"
        assert history[1]["artifacts"] == done["artifacts"]
        assert client.get(url).text == "<h1>生成报告</h1>"
        (tmp_path / session.id / "产物" / "报告.html").unlink()
        assert client.get(url).text == "<h1>生成报告</h1>"
        assert client.get(second_url).text == "<h1>生成新版报告</h1>"


def test_model_probe_distinguishes_mock_and_missing_provider_credentials(tmp_path, monkeypatch) -> None:
    """仅显式 Mock 可报告本地成功，编辑档案时使用该档案的密钥。"""
    monkeypatch.setattr("app.main.settings", replace(settings, data_dir=tmp_path))
    monkeypatch.setenv("MODEL_API_KEY", "")
    monkeypatch.setenv("MODEL_NAME", "mock")
    provider = {"baseUrl": "https://model.example.test/v1", "model": "fixture-model"}
    checks = []

    def probe_client(config):
        """用本地模型完成协议测试，记录探测选择的配置。"""
        checks.append(config)
        return MockChatModel()

    monkeypatch.setattr("app.application.runtime.create_model", probe_client)
    with TestClient(app) as client:
        response = client.post("/api/model/test", json=provider).json()
        assert response == {"ok": False, "mode": "provider", "reply": "请填写API Key。"}
        assert not checks
        response = client.post("/api/model/test", json={"model": "mock"}).json()
        assert response["ok"] and response["mode"] == "mock"
        profile = client.post("/api/model/profiles", json={**provider, "apiKey": "profile-fixture"}).json()[
            "profile"
        ]
        response = client.post("/api/model/test", json={**provider, "profileId": profile["id"]}).json()
        assert response["ok"] and response["mode"] == "provider"
        assert checks[-1].api_key == "profile-fixture"  # pragma: allowlist secret
        response = client.post(
            "/api/model/test",
            json={
                **provider,
                "baseUrl": "https://other.example.test/v1",
                "profileId": profile["id"],
            },
        ).json()
        assert not response["ok"] and len(checks) == 2


def test_plugin_connection_failure_identifies_plugin_and_allows_retry(tmp_path, monkeypatch) -> None:
    """失败的 MCP 握手不保存回合，去除该插件可重发原消息。"""
    monkeypatch.setattr("app.main.settings", replace(settings, data_dir=tmp_path))
    monkeypatch.setenv("MODEL_NAME", "mock")
    with TestClient(app) as client:
        runtime = app.state.runtime
        original_open = runtime.mcp._open

        async def fail_demo(name, profile):
            """模拟回显示例的连接失败。"""
            if name == "demo":
                raise TimeoutError()
            return await original_open(name, profile)

        monkeypatch.setattr(runtime.mcp, "_open", fail_demo)
        payload = {"message": "请计算 17 * 23", "pluginIds": ["demo"]}
        response = client.post("/api/chat", json=payload)
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["pluginId"] == "demo" and detail["pluginLabel"] == "回显示例"
        stream = client.post("/api/chat/stream", json=payload).text
        assert "event: error" in stream
        assert json.loads(stream.split("data: ", 1)[1].splitlines()[0]) == detail
        assert client.get("/api/history").json()["history"] == []
        retry = client.post("/api/chat", json={**payload, "pluginIds": []})
        assert "391" in retry.json()["answer"]


def test_history_and_state_reject_unknown_session_ids() -> None:
    """明确传入的会话编号必须存在，省略时仍使用最近会话。"""
    with TestClient(app) as client:
        for endpoint in ("/api/history", "/api/state"):
            assert client.get(endpoint).status_code == 200
            for invalid_id in ("unknown", ""):
                assert client.get(endpoint, params={"sessionId": invalid_id}).status_code == 404


@pytest.mark.asyncio
async def test_model_refresh_pins_active_turn_until_completion(tmp_path, monkeypatch) -> None:
    """切换模型时保留进行中的回合，并在结束后关闭旧客户端。"""
    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path))
    paused = asyncio.Event()
    resume = asyncio.Event()
    closed = asyncio.Event()

    class OldModel(MockChatModel):
        """先执行一个无副作用的工具，再由同一模型回答。"""

        @property
        def name(self) -> str:
            """区分测试中的旧模型。"""
            return "old"

        async def chat_stream(self, messages, tools, on_delta):
            """检查模型切换期间旧客户端仍能处理工具结果。"""
            assert not closed.is_set()
            if messages[-1].role == "tool":
                return ChatResponse(content="旧模型完成")
            return ChatResponse(
                content="", tool_calls=[ToolCall("calculator-1", "calculator", '{"expression":"2+3"}')]
            )

        async def close(self) -> None:
            """记录旧客户端被释放的时间。"""
            closed.set()

    async def emit(event, data):
        """在已收到工具结果、尚未再次请求模型的位置暂停。"""
        if event == "tool":
            paused.set()
            await resume.wait()

    runtime.current_model = OldModel()
    await runtime.start()
    task = None
    try:
        harness = runtime.sessions.get(None).harness
        task = asyncio.create_task(harness.chat("计算", emit))
        await asyncio.wait_for(paused.wait(), timeout=2)
        monkeypatch.setattr(runtime.models, "client", MockChatModel)
        await runtime.refresh_model()
        assert not closed.is_set()
        resume.set()
        assert await asyncio.wait_for(task, timeout=2) == "旧模型完成"
        assert closed.is_set()
        assert harness.history[-1].model == "old"
        await harness.chat("下一轮", emit)
        assert harness.history[-1].model == "mock"
    finally:
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


def test_session_manual_title_survives_reload_and_first_message(tmp_path, monkeypatch) -> None:
    """验证手动指定的默认名称也不会被首条消息覆盖。"""
    monkeypatch.setattr("app.main.settings", replace(settings, data_dir=tmp_path))
    monkeypatch.setenv("MODEL_NAME", "mock")
    with TestClient(app) as client:
        session_id = client.post("/api/sessions").json()["session"]["id"]
        payload = {"sessionId": session_id, "title": " 新对话 "}
        assert client.post("/api/sessions/rename", json=payload).json()["session"]["title"] == "新对话"
        assert client.post("/api/sessions/rename", json={**payload, "title": "  "}).status_code == 422
        assert (
            client.post("/api/sessions/rename", json={**payload, "sessionId": "unknown"}).status_code == 404
        )

    with TestClient(app) as client:
        assert (
            client.post("/api/chat", json={"sessionId": session_id, "message": "首条消息"}).status_code == 200
        )
        assert client.get("/api/sessions").json()["sessions"][0]["title"] == "新对话"


def test_mcp_demo_discovery_chat_and_disconnect() -> None:
    """确认内置 stdio 服务能发现工具、参与 Agent Loop，并在断开后移除。"""
    with TestClient(app) as client:
        assert client.get("/api/mcp").json()["servers"][0]["id"] == "demo"
        assert client.post("/api/mcp", json={"server": "unknown"}).status_code == 404
        connected = client.post("/api/mcp", json={"server": "demo"})
        assert connected.status_code == 200
        assert connected.json()["tools"] == ["echo"]
        assert "mcp__echo" in client.get("/api/state").json()["tools"]
        response = client.post("/api/chat", json={"message": "MCP 回显：你好"})
        assert response.status_code == 200
        turn = response.json()
        assert turn["answer"] == "工具执行完成：你好"
        result = next(event for event in turn["trace"] if event["kind"] == "tool_result")
        assert result["data"]["tool"] == "mcp__echo"
        assert client.post("/api/mcp/disconnect").json()["connected"] is False
        assert "mcp__echo" not in client.get("/api/state").json()["tools"]


@pytest.mark.asyncio
async def test_mcp_reload_custom_stdio_profile(tmp_path) -> None:
    """新配置在运行中生效，配置错误时保留现有选项。"""
    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path))
    await runtime.start()
    try:
        config = tmp_path / "mcp-servers.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local-echo": {
                            "name": "自定义回显",
                            "command": sys.executable,
                            "args": ["-m", "app.infrastructure.mcp.demo_server"],
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        await runtime.mcp.reload_profiles()
        await runtime.mcp.connect("local-echo")
        state = runtime.mcp.state()
        assert state["serverLabel"] == "自定义回显"
        assert state["tools"] == ["echo"]
        assert sys.executable not in json.dumps(state)
        config.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="mcpServers"):
            await runtime.mcp.reload_profiles()
        assert runtime.mcp.state() == state
    finally:
        await runtime.close()


def test_remote_mcp_uses_saved_header_only_for_selected_plugin(tmp_path, monkeypatch) -> None:
    """验证管理权限、Header 脱敏、HTTP 会话头和回合级插件隔离。"""
    endpoint = "https://mcp.example.test/mcp"
    import app.main as main

    monkeypatch.setattr(
        main,
        "settings",
        replace(
            settings,
            data_dir=tmp_path,
            mcp_http_urls=(endpoint,),
            mcp_admin_token="editor-fixture",
        ),
    )
    calls = []
    original_client = httpx.AsyncClient

    def upstream(request: httpx.Request) -> httpx.Response:
        """为测试会话返回 JSON 握手及 SSE 工具结果。"""
        assert str(request.url) == endpoint
        assert request.headers["Authorization"] == "Bearer fixture"
        if request.method == "DELETE":
            assert request.headers["Mcp-Session-Id"] == "fixture-session"
            return httpx.Response(204)
        body = json.loads(request.content)
        method = body["method"]
        calls.append(method)
        if method != "initialize":
            assert request.headers["Mcp-Session-Id"] == "fixture-session"
        if method == "notifications/initialized":
            return httpx.Response(202)
        headers = {}
        if method == "initialize":
            headers["Mcp-Session-Id"] = "fixture-session"
            result = {"protocolVersion": "2025-03-26"}
        elif method == "tools/list":
            result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        else:
            text = body["params"]["arguments"]["text"]
            event = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "isError": text == "上游未完成",
                    "content": [{"type": "text", "text": text}],
                },
            }
            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, text=f"data: {json.dumps(event)}\n\n"
            )
        return httpx.Response(
            200, headers=headers, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
        )

    def fixture_client(**kwargs):
        """把远程 MCP 的 HTTP 传输替换为可断言的联调夹具。"""
        return original_client(**kwargs, transport=httpx.MockTransport(upstream))

    monkeypatch.setattr(http_client.httpx, "AsyncClient", fixture_client)
    admin = {"X-MCP-Admin-Token": "editor-fixture"}
    data = {
        "id": "remote",
        "config": {"name": "示例", "url": endpoint, "headers": {"Authorization": "Bearer fixture"}},
    }
    with TestClient(app) as client:
        assert client.post("/api/mcp/profiles", json=data).status_code == 403
        saved = client.post("/api/mcp/profiles", json=data, headers=admin)
        assert saved.status_code == 200
        assert "Bearer fixture" not in saved.text
        assert not (tmp_path / "mcp-managed.json").exists()
        assert (tmp_path / "agent-harness.db").stat().st_mode & 0o777 == 0o600
        assert client.post("/api/mcp/profiles/test", json={"id": "remote"}, headers=admin).json() == {
            "tools": ["echo"]
        }
        no_plugin = client.post("/api/chat", json={"pluginIds": [], "message": "MCP 回显：隔离"})
        assert "Mock 模式" in no_plugin.json()["answer"]
        assert "tools/call" not in calls
        selected = client.post("/api/chat", json={"pluginIds": ["remote"], "message": "MCP 回显：已连接"})
        assert selected.json()["answer"] == "工具执行完成：已连接"
        assert calls.count("tools/call") == 1
        failed = client.post("/api/chat", json={"pluginIds": ["remote"], "message": "MCP 回显：上游未完成"})
        (result,) = [e["data"] for e in failed.json()["trace"] if e["kind"] == "tool_result"]
        assert result["status"] == 3
        assert result["observation"] == "[MCP 错误] 上游未完成"


def test_model_state_never_returns_api_key() -> None:
    """模型配置查询接口不得泄露 API Key。"""
    with TestClient(app) as client:
        payload = client.get("/api/model").json()
        assert "apiKey" not in payload
        assert "api_key" not in payload


def test_json_chat_and_clear_sessions() -> None:
    """验证普通对话落盘，以及批量清空后只恢复一个空白会话。"""
    with TestClient(app) as client:
        session_id = client.post("/api/sessions").json()["session"]["id"]
        response = client.post("/api/chat", json={"sessionId": session_id, "message": "请计算 8 * 9"})
        assert response.status_code == 200
        turn = response.json()
        assert "72" in turn["answer"]
        assert turn["trace"] == turn["state"]["trace"]
        assert turn["durationMs"] >= 0
        assert turn["usageTokens"] > 0
        client.post("/api/sessions")
        cleared = client.post("/api/sessions/clear")
        assert cleared.status_code == 200
        replacement = cleared.json()["session"]
        assert replacement["id"] != session_id
        assert replacement["historySize"] == 0
        assert (
            client.post("/api/chat", json={"sessionId": session_id, "message": "旧会话"}).status_code == 409
        )

    with TestClient(app) as client:
        assert client.get("/api/sessions").json()["sessions"] == [replacement]
        assert client.get("/api/history").json()["history"] == []


@pytest.mark.asyncio
async def test_json_chat_declines_pending_approval(tmp_path, monkeypatch) -> None:
    """JSON 模式应立即拒绝需要确认的调用，避免等待审批超时。"""
    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path))
    await runtime.start()
    try:
        session = runtime.sessions.get(None)

        async def approval_chat(message, emit):
            """模拟一轮需要用户批准才能继续的调用。"""
            decision = await runtime.approvals.request("test_tool", {}, "测试审批", emit)
            assert decision == {"allow": False, "trust": False}
            return "未批准"

        monkeypatch.setattr(session.harness, "chat", approval_chat)
        async with session.harness.lock:
            assert await runtime.sessions.clear_all() is None
        response = await asyncio.wait_for(chat(ChatRequest(message="审批测试"), runtime), timeout=1)
        assert response["answer"] == "未批准"
        assert not runtime.approvals.pending
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_disconnected_chat_cancels_turn_before_updating_session(tmp_path, monkeypatch) -> None:
    """客户端停止接收后取消后台任务，并保留会话原来的标题和历史。"""
    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path))
    await runtime.start()
    try:
        session = runtime.sessions.get(None)
        original_meta = session.meta()
        cancelled = asyncio.Event()

        async def delayed_chat(message, emit):
            """模拟先返回片段、再等待后续模型输出。"""
            try:
                await emit("delta", {"text": message})
                await asyncio.Future()
            finally:
                cancelled.set()

        monkeypatch.setattr(session.harness, "chat", delayed_chat)
        response = await chat_stream(ChatRequest(sessionId=session.id, message="停止测试"), runtime)
        events = response.body_iterator
        assert "event: delta" in await anext(events)
        await events.aclose()
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        assert session.meta() == original_meta
        assert session.harness.history == []
    finally:
        await runtime.close()
