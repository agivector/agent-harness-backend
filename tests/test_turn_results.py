"""作者：AGI|林溪；时间：2026-12-20；描述：校验一次回合跨模型、协议及存储的结果一致性。"""

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.domain.models import ChatResponse, ToolCall
from app.domain.ports import ChatModel
from app.domain.todo import execute_todo


class ScriptedModel(ChatModel):
    """只替换模型，保留真实的工具调度、压缩、事件和数据库写入。"""

    name = "scripted"

    def __init__(self, *responses):
        self.responses = iter(responses)

    async def chat_stream(self, messages, tools, on_delta):
        return next(self.responses)


@pytest.mark.parametrize("limited", [False, True])
def test_delegated_usage_and_result_survive_restart(tmp_path, monkeypatch, limited):
    """主代理、子代理、摘要各计一次，工具失败与回合完成可以同时成立。"""
    monkeypatch.setattr(
        main,
        "settings",
        replace(
            main.settings, data_dir=tmp_path, max_subagent_steps=1, compact_threshold=1, compact_keep_recent=1
        ),
    )
    with TestClient(main.app) as client:
        store = main.app.state.runtime.sessions
        session = store.get(None)
        child_calls = [ToolCall("calc", "calculator", '{"expression":"1+1"}')] if limited else []
        session.harness.model = ScriptedModel(
            ChatResponse("", [ToolCall("sub", "subagent", '{"task":"计算"}')], total_tokens=10),
            ChatResponse("" if limited else "达到 2 是正常结果", child_calls, total_tokens=20),
            ChatResponse("已返回", total_tokens=30),
            ChatResponse("摘要", total_tokens=5),
        )
        response = client.post("/api/chat/stream", json={"message": "委派任务", "sessionId": session.id})
        events = [
            (frame.splitlines()[0][7:], json.loads(frame.splitlines()[1][6:]))
            for frame in response.text.strip().split("\n\n")
        ]
        event, done = events[-1]
        assert event == "done"
        assert done["usageTokens"] == 65
        (result,) = [
            e["data"] for e in done["trace"] if e["kind"] == "tool_result" and e["data"]["toolId"] == "sub"
        ]
        (live,) = [data for kind, data in events if kind == "tool" and data["name"] == "subagent"]
        assert live["status"] == result["status"] == (3 if limited else 2)
        with store.repository.database.connect() as db:
            assert db.execute("SELECT usage_tokens FROM agent_run").fetchone()[0] == 65
            assert (
                db.execute("SELECT status FROM agent_tool_call WHERE call_id='sub'").fetchone()[0]
                == result["status"]
            )
    with TestClient(main.app) as client:
        answer = client.get("/api/history", params={"sessionId": session.id}).json()["history"][-1]
        assert answer["usageTokens"] == 65
        assert answer["trace"] == done["trace"]


def test_known_zero_and_missing_usage_are_distinct():
    """新回合不沿用上一回合的计数，部分已知时只累计已知项。"""
    with TestClient(main.app) as client:
        sid = client.post("/api/sessions").json()["session"]["id"]
        harness = main.app.state.runtime.sessions.get(sid).harness
        harness.model = ScriptedModel(
            ChatResponse("", [ToolCall("sub", "subagent", '{"task":"计算"}')]),
            ChatResponse("结果", total_tokens=12),
            ChatResponse("完成"),
            ChatResponse("未知"),
            ChatResponse("零", total_tokens=0),
        )
        for expected in (12, None, 0):
            result = client.post("/api/chat", json={"sessionId": sid, "message": "验证用量"}).json()
            assert result["usageTokens"] == expected


def test_mock_compaction_is_bounded_and_preserves_recent_history():
    """普通消息和带算式的旧消息都只能触发摘要，不能回显全文或调用工具。"""
    with TestClient(main.app) as client:
        sid = client.post("/api/sessions").json()["session"]["id"]
        harness = main.app.state.runtime.sessions.get(sid).harness
        for i in range(1, 15):
            text = f"第{i}轮 普通消息" if i <= 9 else "计算 17 * 23" + "补充内容" * 200
            client.post("/api/chat", json={"message": text, "sessionId": sid}).raise_for_status()
            if i in (9, 14):
                context = harness.context_history
                assert len(harness.history) == 2 * i
                assert len(context) == 7 and context[1:] == harness.history[-6:]
                assert context[0].content.startswith("[对话摘要]\n")
                assert len(context[0].content) <= 256
                assert sum(len(m.content) for m in context) < sum(len(m.content) for m in harness.history)
                assert "Mock 模式已收到" not in context[0].content


def test_successful_echo_with_error_prefix_is_not_a_failure():
    """使用内置 stdio 服务回显原文，执行状态应取自协议。"""
    with TestClient(main.app) as client:
        sid = client.post("/api/sessions").json()["session"]["id"]
        turn = client.post(
            "/api/chat",
            json={
                "sessionId": sid,
                "pluginIds": ["demo"],
                "message": "MCP 回显：错误: 示例文本",
            },
        ).json()
        (result,) = [item["data"] for item in turn["trace"] if item["kind"] == "tool_result"]
        assert result["observation"] == "错误: 示例文本"
        assert result["status"] == 2


def test_todo_result_does_not_depend_on_error_prefix():
    """新旧待办参数的失败文本不同，但都映射到失败终态。"""
    assert execute_todo([], {"action": "complete", "item": "不存在"}).status == 3
    assert execute_todo([], {"command": "done", "index": 1}).status == 3
    assert execute_todo([], {"command": "list"}).status == 2
