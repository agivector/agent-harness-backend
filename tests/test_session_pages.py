"""作者：AGI|林溪；时间：2026-12-20；描述：验证会话分页、运行缓存及旧库升级。"""

import asyncio
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.application.runtime import ApplicationRuntime
from app.infrastructure.persistence.database import timestamp


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    settings = replace(main.settings, data_dir=tmp_path, workspace_root=tmp_path / "work")
    monkeypatch.setattr(main, "settings", settings)
    return settings


def test_upgrade_pin_search_and_pages(isolated):
    path = isolated.data_dir / "agent-harness.db"
    sql = (Path(main.__file__).parent / "infrastructure/persistence/migrations/001_init.sql").read_text(
        encoding="utf-8"
    )
    now = timestamp()
    with sqlite3.connect(path) as db:
        db.executescript(sql)
        db.executemany(
            "INSERT INTO agent_session(title,create_time,update_time) VALUES(?,?,?)",
            [(f"会议 {n}", now, now) for n in range(60)] + [("A%_B", now, now)],
        )
    db.close()
    with TestClient(main.app) as client:
        first = client.get("/api/sessions").json()
        assert len(first["sessions"]) == 30 and first["hasMore"]
        assert client.get("/api/sessions?offset=60").json()["hasMore"] is False
        assert len(client.get("/api/sessions", params={"q": "%_"}).json()["sessions"]) == 1
        assert client.post("/api/sessions/pin", json={"sessionId": "1", "pinned": True}).is_success
        assert client.post("/api/sessions/pin", json={"sessionId": "01", "pinned": True}).status_code == 404
        assert client.get("/api/sessions/1").json()["session"]["pinned"]
        assert client.get("/api/sessions/100").status_code == 404
        assert not main.app.state.runtime.sessions.sessions
    with TestClient(main.app) as client:
        page = client.get("/api/sessions", params={"q": "会议", "limit": 2}).json()
        assert [item["id"] for item in page["sessions"]] == ["1", "60"]
        assert client.post("/api/sessions/pin", json={"sessionId": "1", "pinned": False}).is_success
        assert client.get("/api/sessions").json()["sessions"][0]["id"] == "61"


def test_history_cursor_and_append_after_restart(isolated):
    with TestClient(main.app) as client:
        sid = client.get("/api/sessions").json()["sessions"][0]["id"]
        for i in range(23):
            client.post("/api/chat", json={"sessionId": sid, "message": f"第{i}轮"}).raise_for_status()
    with TestClient(main.app) as client:
        store = main.app.state.runtime.sessions
        latest = client.get("/api/history", params={"sessionId": sid}).json()
        assert len(latest["history"]) == 40 and latest["nextBefore"] == 6
        assert not store.sessions
        assert client.get("/api/state", params={"sessionId": sid}).json()["historySize"] == 46
        assert len(store.get(sid).harness.history) <= 40
        assert (
            client.post("/api/chat", json={"sessionId": sid, "message": "继续"}).json()["state"][
                "historySize"
            ]
            == 48
        )
        earlier = client.get("/api/history", params={"sessionId": sid, "before": latest["nextBefore"]}).json()
        assert earlier["nextBefore"] is None
        assert [m["seq"] for m in earlier["history"] + latest["history"]] == list(range(46))
        assert client.get("/api/history?before=-1").status_code == 422
        assert client.get("/api/history?limit=0").status_code == 422
        assert client.post("/api/reset", json={"sessionId": sid}).is_success
        assert client.get("/api/history").json()["history"] == []
        assert client.post("/api/chat", json={"message": "重置后"}).json()["state"]["historySize"] == 2


async def test_eviction_preserves_busy_session_and_restores_state(isolated):
    runtime = ApplicationRuntime(isolated)
    await runtime.start()
    try:
        store = runtime.sessions
        store.cache_limit = 2
        first = store.get(None)
        second = await store.create()
        async with first.turn:
            for _ in range(6):
                await store.create()
            assert store.get(first.id) is first and second.id not in store.sessions
            assert len(store.sessions) <= 2
        a, b = await asyncio.gather(store.get_for_chat(second.id), store.get_for_chat(second.id))
        assert a is b and a.id == second.id
        assert len(store.list()) == 8
    finally:
        await runtime.close()


async def test_idle_eviction_and_approval_while_switching(isolated):
    """审批等待期间制造缓存压力，审批完成后能续写同一会话。"""
    from app.api.routes.chat import chat_stream
    from app.api.schemas import ChatRequest
    from app.domain.models import ChatResponse, ToolCall
    from app.infrastructure.llm.client import MockChatModel

    class ApprovalModel(MockChatModel):
        async def chat_stream(self, messages, tools, on_delta):
            if messages[-1].role == "tool":
                return ChatResponse("完成")
            return ChatResponse("", [ToolCall("c", "run_command", '{"command":"printf test"}')])

    runtime = ApplicationRuntime(isolated)
    await runtime.start()
    try:
        store = runtime.sessions
        store.cache_limit = 2
        first = store.get(None)
        first.harness.model = ApprovalModel()
        stream = await chat_stream(ChatRequest(sessionId=first.id, message="等待审批"), runtime)
        events = []
        async for frame in stream.body_iterator:
            events.append(frame.splitlines()[0])
            if frame.startswith("event: approval"):
                for _ in range(5):
                    await store.create()
                assert first.busy() and first is store.sessions[first.id]
                (request_id,) = runtime.approvals.pending
                await runtime.approvals.resolve(request_id, False)
        assert "event: approval" in events and events[-1] == "event: done"
        first.touched -= 1900
        await store.create()
        assert first.id not in store.sessions
        restored = await store.get_for_chat(first.id)
        assert restored.harness.history_size == 2
        assert restored.harness.history[-1].content == "完成"
    finally:
        await runtime.close()


def test_old_artifact_is_available_outside_history_window(isolated):
    """即使文件被重写且原消息不在缓存，仍能读取当时的 HTML。"""
    import json

    with TestClient(main.app) as client:
        store = main.app.state.runtime.sessions
        sid = store.list(1)[0]["id"]
        trace = [
            {"kind": "tool_plan", "data": {"toolId": "a", "tool": "fs_write", "args": {"content": "最初"}}},
            {
                "kind": "tool_result",
                "data": {
                    "toolId": "a",
                    "tool": "fs_write",
                    "artifactId": "v1",
                    "observation": "已写入 a.html（2 字符）",
                },
            },
        ]
        with store.repository.database.connect() as db:
            db.executemany(
                """INSERT INTO agent_message(session_id,seq,role,content,trace_json,create_time)
                              VALUES(?,?,2,'回复',?,?)""",
                [(sid, i, json.dumps(trace if i == 0 else []), timestamp()) for i in range(45)],
            )
        assert client.get(f"/api/sessions/{sid}/html/v1").text == "最初"
        assert client.get(f"/api/sessions/{sid}/html/missing").status_code == 404
        assert len(store.sessions[sid].harness.history) == 40


def test_ten_thousand_sessions_and_messages(isolated):
    """以实际数据量校验分页、查询边界、游标和缓存，不对 CI 主机耗时作假设。"""
    with TestClient(main.app) as client:
        store = main.app.state.runtime.sessions
        now = timestamp()
        with store.repository.database.connect() as db:
            db.executemany(
                "INSERT INTO agent_session(title,create_time,update_time) VALUES(?,?,?)",
                ((f"演示会话 {i}", now, now) for i in range(2, 10001)),
            )
            db.executemany(
                """INSERT INTO agent_message(session_id,seq,role,content,create_time)
                              VALUES(10000,?,?,?,?)""",
                ((i, 1 + i % 2, f"消息 {i}", now) for i in range(10000)),
            )
        first = client.get("/api/sessions").json()["sessions"]
        assert len(first) == 30 and first[0]["historySize"] == 10000
        assert client.get("/api/sessions?offset=9999").json()["sessions"][0]["id"] == "1"
        assert client.get("/api/sessions?q=1234").json()["sessions"][0]["id"] == "1234"
        newest = client.get("/api/history?sessionId=10000").json()
        assert newest["nextBefore"] == 9960 and newest["history"][-1]["seq"] == 9999
        assert not store.sessions
        assert client.get("/api/state?sessionId=10000").json()["historySize"] == 10000
        assert len(store.get("10000").harness.history) == 40


async def test_waiting_turns_keep_the_session_and_append_in_order(isolated):
    """切换其他会话造成缓存压力时，排队的执行仍共享原锁和消息序号。"""
    from app.api.routes.chat import chat
    from app.api.schemas import ChatRequest

    runtime = ApplicationRuntime(isolated)
    await runtime.start()
    try:
        store = runtime.sessions
        store.cache_limit = 2
        session = store.get(None)
        async with session.turn:
            queued = [
                asyncio.create_task(chat(ChatRequest(sessionId=session.id, message=f"计算 {i}+1"), runtime))
                for i in range(10)
            ]
            await asyncio.sleep(0)
            assert session.pending_turns == 10
            for _ in range(5):
                await store.create()
        results = await asyncio.gather(*queued)
        assert [r["state"]["historySize"] for r in results] == list(range(2, 21, 2))
        rows, _ = store.repository.history_page(session.id, 40, None)
        assert [row["seq"] for row in rows] == list(range(20))
        assert not session.busy() and len(store.sessions) <= 2
    finally:
        await runtime.close()
