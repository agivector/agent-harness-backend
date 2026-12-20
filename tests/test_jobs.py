"""作者：AGI|林溪；时间：2026-12-20；描述：后台执行、回放、重启恢复与工具安全边界。"""

import asyncio
from dataclasses import replace
from time import sleep

import pytest
from fastapi.testclient import TestClient

from app import main
from app.application.runtime import ApplicationRuntime
from app.domain.models import ChatResponse, ToolCall


def settled(client, path):
    for _ in range(100):
        data = client.get(path).json()
        if not data["running"]:
            return data
        sleep(0.01)
    pytest.fail("任务未到达预期状态")


def test_step_restart_and_readonly_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:
        r = client.post("/api/runs", json={"message": "计算 17 * 23", "single": True})
        path = "/api/runs/" + r.json()["id"]
        data = settled(client, path)
        assert data["status"] == 0 and data["nextAction"] == "calculator"
        assert client.get(path).json() == data
        assert client.get("/api/runs").json()["runs"][0]["id"] == data["id"]
    with TestClient(main.app) as client:
        assert client.post(path + "/resume", json={"single": True}).status_code == 202
        data = settled(client, path)
        assert data["nextAction"] == "模型调用"
        assert client.get("/api/history").json()["history"] == []
    with TestClient(main.app) as client:
        assert client.post(path + "/resume", json={}).status_code == 202
        data = settled(client, path)
        assert data["status"] == 2 and "391" in data["answer"]
        assert sum(s["kind"] == "tool_call" for s in data["steps"]) == 1
        assert len(client.get("/api/history").json()["history"]) == 2
        assert not data["resumable"]
        assert client.post(path + "/resume", json={}).status_code == 409


async def test_cancel_during_tool_cannot_repeat(tmp_path, monkeypatch):
    runtime = ApplicationRuntime(replace(main.settings, data_dir=tmp_path))
    await runtime.start()
    try:

        async def command(*args):
            return ChatResponse("", [ToolCall("cmd", "run_command", '{"command":"printf test"}')])

        monkeypatch.setattr(runtime.current_model, "chat_stream", command)
        rid = int(await runtime.jobs.start("工具执行", False))
        assert runtime.jobs.detail(rid)["approval"]
        assert await runtime.jobs.cancel(rid)
        assert not runtime.jobs.detail(rid)["resumable"]
        with pytest.raises(ValueError):
            await runtime.jobs.resume(rid, False)
    finally:
        await runtime.close()


async def test_result_of_write_not_replayed(tmp_path, monkeypatch):
    runtime = ApplicationRuntime(replace(main.settings, data_dir=tmp_path, workspace_root=tmp_path / "work"))
    await runtime.start()
    try:

        async def writer(messages, tools, emit):
            if messages[-1].role == "tool":
                return ChatResponse("完成", total_tokens=7)
            return ChatResponse(
                "", [ToolCall("w", "fs_write", '{"path":"a.txt","content":"首次"}')], total_tokens=9
            )

        monkeypatch.setattr(runtime.current_model, "chat_stream", writer)
        rid = int(await runtime.jobs.start("写文件", True))
        await runtime.jobs.resume(rid, True)
        await asyncio.gather(*runtime.jobs.live.values())
        data = runtime.jobs.detail(rid)
        path = tmp_path / "work" / data["sessionId"] / "a.txt"
        assert path.read_text() == "首次"
        path.write_text("外部修改")
        await runtime.jobs.resume(rid, False)
        await asyncio.gather(*runtime.jobs.live.values())
        assert path.read_text() == "外部修改"
        assert runtime.jobs.detail(rid)["usageTokens"] == 16
    finally:
        await runtime.close()


async def test_changed_endpoint_and_paused_cancellation(tmp_path, monkeypatch):
    from app.infrastructure.llm.client import ModelConfig

    runtime = ApplicationRuntime(replace(main.settings, data_dir=tmp_path))
    await runtime.start()
    try:
        key = int(await runtime.jobs.start("计算 17 * 23", True))
        monkeypatch.setattr(
            runtime.current_model, "config", ModelConfig(base_url="https://other.invalid"), raising=False
        )
        with pytest.raises(ValueError):
            await runtime.jobs.resume(key, False)
        assert runtime.jobs.detail(key)["status"] == 0
        assert await runtime.jobs.cancel(key)
        assert not runtime.jobs.detail(key)["resumable"]
    finally:
        await runtime.close()


async def test_interrupted_model_and_duplicate_resume(tmp_path, monkeypatch):
    runtime = ApplicationRuntime(replace(main.settings, data_dir=tmp_path))
    await runtime.start()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow(messages, tools, emit):
        started.set()
        await release.wait()
        return ChatResponse("完成")

    try:
        monkeypatch.setattr(runtime.current_model, "chat_stream", slow)
        key = int(await runtime.jobs.start("等待模型", False))
        await asyncio.wait_for(started.wait(), 2)
        assert await runtime.jobs.cancel(key)
        assert runtime.jobs.detail(key)["resumable"]
        await runtime.jobs.resume(key, False)
        with pytest.raises(ValueError):
            await runtime.jobs.resume(key, False)
        release.set()
        await asyncio.gather(*runtime.jobs.live.values())
        assert runtime.jobs.detail(key)["answer"] == "完成"
    finally:
        await runtime.close()


def test_run_pagination_and_invalid_id(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:
        repo = main.app.state.runtime.sessions.repository
        sid = repo.create()
        for index in range(31):
            repo.fail_run(repo.start_run(sid, "mock", str(index)), True, "test")
        first = client.get("/api/runs").json()
        assert len(first["runs"]) == 30 and first["hasMore"]
        last = client.get("/api/runs", params={"before": first["runs"][-1]["id"]}).json()
        assert len(last["runs"]) == 1 and not last["hasMore"] and last["runs"][0]["input"] == "0"
        assert client.get("/api/runs/99999999999999999999").status_code == 422
