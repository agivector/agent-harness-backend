"""
作者：AGI|林溪
时间：2026-12-13
描述：验证可选依赖降级，以及真实 Langfuse SDK 在内存中导出的回合结构。
"""

import asyncio
import json
import sys
import uuid
from dataclasses import replace

import httpx
import pytest
from fastapi import HTTPException

from app.api.routes.chat import chat, chat_stream
from app.api.schemas import ChatRequest
from app.application.runtime import ApplicationRuntime
from app.domain.models import ChatResponse, ToolCall
from app.infrastructure.llm.client import OpenAIChatModel
from app.infrastructure.observability import Observation, create_client
from app.main import settings


async def test_optional_sdk_and_export_failure(tmp_path, monkeypatch):
    """未安装、配置缺失和 SDK 创建节点失败都不能改变聊天结果。"""
    assert create_client(False) is None
    assert create_client(True) is None
    for key in ("BASE_URL", "PUBLIC_KEY", "SECRET_KEY"):
        monkeypatch.setenv("LANGFUSE_" + key, "dummy")
    monkeypatch.setitem(sys.modules, "langfuse", None)
    assert create_client(True) is None

    class Offline:
        def start_as_current_observation(self, **kwargs):
            raise ConnectionError("offline")

        def shutdown(self):
            raise ConnectionError("offline")

    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path))
    runtime.langfuse = Offline()
    await runtime.start()
    try:
        result = await chat(ChatRequest(message="计算 8 * 9"), runtime)
        assert "72" in result["answer"]
    finally:
        await runtime.close()


async def test_usage_without_choices():
    """兼容最后一帧没有 choices、零用量和缺失用量。"""

    async def emit(text):
        pass

    observation = Observation()
    observation.record_usage(ChatResponse(""))
    assert observation.usage is None
    frame = 'data: {"usage":{"prompt_tokens":7,"completion_tokens":0,"total_tokens":7}}\n\ndata: [DONE]\n'
    response = await OpenAIChatModel._consume_stream(None, httpx.Response(200, text=frame), emit)
    observation.record_usage(response)
    assert observation.usage == {"input": 7, "output": 0, "total": 7}


@pytest.fixture
async def traced(tmp_path):
    """仅使用本地内存导出器，密钥随机生成以隔离 SDK 单例。"""
    langfuse = pytest.importorskip("langfuse")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    runtime = ApplicationRuntime(replace(settings, data_dir=tmp_path, workspace_root=tmp_path))
    runtime.langfuse = langfuse.Langfuse(
        base_url="http://127.0.0.1:1",
        public_key="pk-lf-" + uuid.uuid4().hex,
        secret_key="sk-lf-fake",  # pragma: allowlist secret
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
    )
    await runtime.start()
    try:
        yield runtime, exporter
    finally:
        await runtime.close()


def finished(runtime, exporter):
    """检查真实导出字段，确认无异常堆栈或业务正文。"""
    runtime.langfuse.flush()
    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        assert span.end_time >= span.start_time
        assert not span.events
        assert "PRIVATE" not in span.to_json()
        assert not any(key.endswith((".input", ".output")) for key in span.attributes)
    return spans


def status(span):
    return span.attributes["langfuse.observation.status_message"]


async def test_json_sse_and_tool_failure(traced):
    runtime, exporter = traced
    first = await chat(ChatRequest(message="PRIVATE 8 * 9"), runtime)
    stream = await chat_stream(ChatRequest(sessionId=first["sessionId"], message="PRIVATE 8 / 0"), runtime)
    assert "event: done" in "".join([chunk async for chunk in stream.body_iterator])
    spans = finished(runtime, exporter)
    assert {s.attributes["session.id"] for s in spans} == {first["sessionId"]}
    assert len({s.context.trace_id for s in spans}) == 2
    assert [s.name for s in spans if s.parent is None] == ["agent.chat"] * 2
    assert [status(s) for s in spans if s.name == "tool.calculator"] == ["success", "failed"]
    assert sum(s.name == "session.save" for s in spans) == 2
    assert sum(s.name == "model.chat" for s in spans) == 4
    assert not any("langfuse.observation.usage_details" in s.attributes for s in spans)
    assert "division by zero" not in str([s.attributes for s in spans])


@pytest.mark.parametrize("failure", ["plugin.connect", "session.save", "model.chat"])
async def test_failure_does_not_capture_exception(traced, monkeypatch, failure):
    runtime, exporter = traced

    async def fail(*args):
        raise ValueError("PRIVATE")

    if failure == "session.save":
        monkeypatch.setattr(runtime.sessions, "save", fail)
    if failure == "model.chat":
        monkeypatch.setattr(runtime.current_model, "chat_stream", fail)
    with pytest.raises(HTTPException):
        await chat(
            ChatRequest(message="PRIVATE", pluginIds=["PRIVATE"] if failure == "plugin.connect" else []),
            runtime,
        )
    spans = finished(runtime, exporter)
    expected = {failure, "agent.chat"}
    if failure == "model.chat":
        expected.add("agent.loop")
    assert {s.name for s in spans if status(s) == "failed"} == expected


async def test_disconnect_and_cancel(traced, monkeypatch):
    runtime, exporter = traced
    started = asyncio.Event()

    async def slow(messages, tools, emit):
        started.set()
        await asyncio.Future()

    monkeypatch.setattr(runtime.current_model, "chat_stream", slow)
    payload = ChatRequest(message="PRIVATE")
    response = await chat_stream(payload, runtime)
    await anext(response.body_iterator)
    await asyncio.wait_for(started.wait(), 1)
    await response.body_iterator.aclose()
    started.clear()
    task = asyncio.create_task(chat(payload, runtime))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    spans = finished(runtime, exporter)
    assert [status(s) for s in spans if s.name == "agent.chat"] == ["disconnected", "cancelled"]
    assert all(s.name != "session.save" for s in spans)


@pytest.mark.parametrize("decision", ["denied", "timeout", "success"])
async def test_subagent_approval(traced, monkeypatch, decision):
    runtime, exporter = traced
    replies = iter(
        [
            ChatResponse("", [ToolCall("1", "subagent", '{"task":"PRIVATE"}')]),
            ChatResponse("", [ToolCall("2", "run_command", '{"command":"printf PRIVATE"}')]),
            ChatResponse("PRIVATE", total_tokens=9, input_tokens=6, output_tokens=3),
            ChatResponse("ok"),
        ]
    )

    async def model(*args):
        return next(replies)

    monkeypatch.setattr(type(runtime.current_model), "name", property(lambda self: "test-model"))
    monkeypatch.setattr(runtime.current_model, "chat_stream", model)
    request = runtime.approvals.request

    async def timeout(*args):
        return await request(*args, timeout=0)

    if decision == "timeout":
        monkeypatch.setattr(runtime.approvals, "request", timeout)
    response = await chat_stream(ChatRequest(message="PRIVATE"), runtime)
    async for chunk in response.body_iterator:
        if chunk.startswith("event: approval") and decision != "timeout":
            data = json.loads(chunk.split("data: ", 1)[1])
            await runtime.approvals.resolve(data["requestId"], decision == "success")
    spans = finished(runtime, exporter)
    by_name = {s.name: s for s in spans}
    assert status(by_name["approval.wait"]) == decision
    assert by_name["approval.wait"].parent.span_id == by_name["tool.run_command"].context.span_id
    assert ("tool.execute" in by_name) == (decision == "success")
    generation = by_name["model.subagent"]
    assert generation.parent.span_id == by_name["subagent"].context.span_id
    assert json.loads(generation.attributes["langfuse.observation.usage_details"])["input"] == 6


async def test_concurrent_turns(traced):
    runtime, exporter = traced
    sessions = [runtime.sessions.get(None), await runtime.sessions.create()]
    await asyncio.gather(*(chat(ChatRequest(sessionId=s.id, message="PRIVATE"), runtime) for s in sessions))
    spans = finished(runtime, exporter)
    links = {(s.attributes["session.id"], s.context.trace_id) for s in spans}
    assert len(links) == len({trace for _, trace in links}) == 2
    assert {sid for sid, _ in links} == {s.id for s in sessions}


async def test_mcp_and_compaction(traced):
    """用真实本地 stdio 回显插件验证连接计时和上下文摘要。"""
    runtime, exporter = traced
    harness = runtime.sessions.get(None).harness
    harness.settings = replace(harness.settings, compact_threshold=1, compact_keep_recent=1)
    result = await chat(ChatRequest(message="MCP 回显：PRIVATE", pluginIds=["demo"]), runtime)
    assert "PRIVATE" in result["answer"]
    spans = finished(runtime, exporter)
    by_name = {s.name: s for s in spans}
    assert by_name["plugin.connect"].end_time <= by_name["agent.loop"].start_time
    assert status(by_name["tool.mcp"]) == status(by_name["model.compact"]) == "success"
    assert len({s.context.trace_id for s in spans}) == 1


async def test_step_limit(traced):
    runtime, exporter = traced
    harness = runtime.sessions.get(None).harness
    harness.settings = replace(harness.settings, max_agent_steps=1)
    await chat(ChatRequest(message="8 * 9"), runtime)
    spans = finished(runtime, exporter)
    assert [status(s) for s in spans if s.name == "agent.loop"] == ["step_limit"]


async def test_subprocess_environment(tmp_path, monkeypatch):
    """进程启动参数不应继承宿主的 Langfuse 环境。"""
    from app.infrastructure.mcp.stdio_client import McpClient, McpProfile
    from app.infrastructure.tools.builtin import build_base_tools

    checked = []

    async def intercept(*args, **kwargs):
        env = kwargs.get("env")
        checked.append(env is not None and not any(k.startswith("LANGFUSE_") for k in env))
        raise OSError("test stub")

    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "PRIVATE")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", intercept)
    tools = build_base_tools(replace(settings, workspace_root=tmp_path))
    await tools.invoke("run_command", {"command": "pwd"})
    with pytest.raises(OSError):
        await McpClient.connect("demo", McpProfile("demo", ["demo"]))
    assert checked == [True, True]


def test_debug_redaction_and_limits():
    """同时覆盖 JSON 参数、自由文本与截断，不能改变真实业务对象。"""
    original = {
        "apiKey": "PRIVATE",  # pragma: allowlist secret
        "headers": {"X-Test": "PRIVATE"},
        "args": [{"arguments": '{"password":"PRIVATE","number":42}'}],  # pragma: allowlist secret
        "text": "Authorization: Bearer PRIVATE",
        "nested": {"Cookie": "PRIVATE"},
        "token": "PRIVATE",  # pragma: allowlist secret
        "key": "sk-PRIVATE",
        "message": "密钥：PRIVATE",
        "long": "测" * 20000,
    }
    state = Observation(debug=True)
    state.capture(input=original, output={"result": "72"})
    assert "PRIVATE" not in state.content["input"]
    assert "42" in state.content["input"]
    assert state.content["input"].endswith("[已截断]")
    assert state.content["output"] == {"result": "72"}
    assert original["apiKey"] == "PRIVATE"  # pragma: allowlist secret
    state.capture(output=object())
    assert state.content["output"] == {"result": "72"}


@pytest.mark.parametrize("mode,expected", [("debug", "debug"), ("other", "metadata"), ("", "metadata")])
def test_config_mode(monkeypatch, mode, expected):
    from app.shared.config import load_settings

    monkeypatch.setenv("LANGFUSE_CAPTURE_MODE", mode)
    assert load_settings().langfuse_capture_mode == expected


async def test_debug_json_and_sse(traced):
    runtime, exporter = traced
    runtime.settings = replace(runtime.settings, langfuse_capture_mode="debug")
    first = await chat(ChatRequest(message="请计算 8 * 9"), runtime)
    stream = await chat_stream(ChatRequest(sessionId=first["sessionId"], message="请计算 8 / 0"), runtime)
    assert "event: done" in "".join([chunk async for chunk in stream.body_iterator])
    runtime.langfuse.flush()
    spans = exporter.get_finished_spans()
    inputs = [s.attributes["langfuse.observation.input"] for s in spans if s.name == "agent.chat"]
    assert inputs == ["请计算 8 * 9", "请计算 8 / 0"]
    by_name = {s.name: s.attributes for s in spans}
    assert "division by zero" in by_name["tool.calculator"]["langfuse.observation.output"]
    assert "expression" in by_name["tool.execute"]["langfuse.observation.input"]
    assert "system" in by_name["model.chat"]["langfuse.observation.input"]
    assert "tools" in by_name["model.chat"]["langfuse.observation.input"]
    assert "division by zero" in by_name["agent.chat"]["langfuse.observation.output"]


async def test_debug_provider_payload_and_exception(traced, monkeypatch):
    """用 HTTP 模拟服务检查真实适配器请求体和报错，排除请求头及原始响应。"""
    from app.infrastructure.llm.client import ModelConfig

    runtime, exporter = traced
    runtime.settings = replace(runtime.settings, langfuse_capture_mode="debug")
    model = OpenAIChatModel(ModelConfig(base_url="https://example.invalid", api_key="PRIVATE", model="test"))
    runtime.sessions.get(None).harness.model = model

    def upstream(request):
        assert request.headers["Authorization"] == "Bearer PRIVATE"
        return httpx.Response(400, text="PRIVATE")

    await model._client.aclose()
    model._client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    try:
        with pytest.raises(HTTPException):
            await chat(ChatRequest(message="password=PRIVATE"), runtime)
    finally:
        await model.close()
    runtime.langfuse.flush()
    spans = exporter.get_finished_spans()
    assert all("PRIVATE" not in s.to_json() and not s.events for s in spans)
    attrs = next(s.attributes for s in spans if s.name == "model.chat")
    assert "stream_options" in attrs["langfuse.observation.input"]
    assert "RuntimeError" in attrs["langfuse.observation.output"]


async def test_debug_does_not_leak_to_parallel_metadata(traced):
    """同进程不同任务独立选择采集模式，异常退出后也不能残留调试状态。"""
    from app.infrastructure.observability import observe, trace_turn

    runtime, exporter = traced

    async def run(mode):
        with trace_turn(runtime.langfuse, mode, "json", mode):
            await asyncio.sleep(0)
            with observe("example") as step:
                step.capture(input={"task": "demo", "password": "PRIVATE"})  # pragma: allowlist secret

    await asyncio.gather(run("debug"), run("metadata"))
    runtime.langfuse.flush()
    items = {
        s.attributes["session.id"]: s.attributes for s in exporter.get_finished_spans() if s.name == "example"
    }
    assert "demo" in items["debug"]["langfuse.observation.input"]
    assert "PRIVATE" not in str(items)
    assert "langfuse.observation.input" not in items["metadata"]
