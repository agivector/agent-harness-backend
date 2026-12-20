"""作者：AGI|林溪；时间：2026-12-14；描述：验证 SQLite 建表、重启、事务和关联清理。"""

import sqlite3
from dataclasses import replace
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import main
from app.infrastructure.persistence.database import Database
from app.infrastructure.persistence.sqlite_session_repository import SqliteSessionRepository


def test_schema_and_constraints(tmp_path):
    database = Database(tmp_path)
    repo = SqliteSessionRepository(database)
    sid = repo.create()
    run = repo.start_run(sid, "mock")
    with database.connect() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        assert len(tables) == 13
        for (table,) in tables:
            for col in db.execute(f"PRAGMA table_info({table})"):
                if col["pk"]:
                    assert col["type"] == "INTEGER"
                if col["type"] == "DATETIME":
                    assert col["name"].endswith("_time")
                if col["name"] == "status":
                    assert col["type"] == "TINYINT"
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE agent_run SET status='done'")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE agent_run SET status=6")
    SqliteSessionRepository(Database(tmp_path))
    with database.connect() as db:
        assert db.execute("SELECT status FROM agent_run WHERE id=?", (run,)).fetchone()[0] == 5


def test_restart_and_cleanup(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, mcp_admin_token="test"))
    for name in ("sessions.json", "model-profiles.json", "mcp-managed.json"):
        (tmp_path / name).write_text("ignore", encoding="utf-8")
    with TestClient(main.app) as client:
        (first,) = client.get("/api/sessions").json()["sessions"]
        sid = first["id"]
        assert sid.isdecimal()
        datetime.strptime(first["createTime"], "%Y-%m-%d %H:%M:%S")
        profile = client.post(
            "/api/model/profiles",
            json={
                "model": "mock",
                "name": "测试",
                "use": True,
                "apiKey": "fixture",  # pragma: allowlist secret
            },
        ).json()["profile"]
        assert profile["id"].isdecimal()
        assert client.post(
            "/api/mcp/profiles",
            headers={"X-MCP-Admin-Token": "test"},
            json={"id": "remote", "config": {"url": "https://example.test/mcp"}},
        ).is_success
        assert client.post(
            "/api/sessions/plugins", json={"sessionId": sid, "pluginIds": ["remote"]}
        ).is_success
        harness = main.app.state.runtime.sessions.get(sid).harness
        harness.memory["语言"] = "中文"
        harness.todos.append({"text": "验收", "done": True})
        assert client.post("/api/chat", json={"message": "计算 23+18"}).is_success
        client.post("/api/sessions")
        assert client.get("/api/sessions?limit=1&offset=1").json()["sessions"][0]["id"] == sid
    with TestClient(main.app) as client:
        runtime = main.app.state.runtime
        assert not runtime.sessions.sessions
        assert runtime.models.active_id == profile["id"] and runtime.models.config.api_key == "fixture"
        assert "fixture" not in client.get("/api/model").text
        assert client.get("/api/state", params={"sessionId": sid}).json()["pluginIds"] == ["remote"]
        harness = runtime.sessions.get(sid).harness
        assert len(harness.history) == len(harness.context_history) == 2
        assert harness.memory["语言"] == "中文" and harness.todos[0]["done"]
        db = runtime.sessions.repository.database
        with db.connect() as conn:
            assert conn.execute("SELECT status FROM agent_tool_call").fetchone()[0] == 2
            assert conn.execute("SELECT count(*) FROM agent_message").fetchone()[0] == 2
        assert client.post("/api/sessions/delete", json={"sessionId": sid}).json()["ok"]
        with db.connect() as conn:
            for table in (
                "agent_message",
                "agent_run",
                "agent_tool_call",
                "agent_memory",
                "agent_todo",
                "agent_context",
                "session_plugin",
            ):
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    assert all(p.read_text(encoding="utf-8") == "ignore" for p in tmp_path.glob("*.json"))


def test_turn_rollback(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:
        store = main.app.state.runtime.sessions
        with store.repository.database.connect() as db:
            db.execute("""CREATE TRIGGER fail_save BEFORE INSERT ON agent_context
                          BEGIN SELECT RAISE(ABORT, 'rollback'); END""")
        assert client.post("/api/chat", json={"message": "写入失败"}).status_code == 502
        assert client.get("/api/history").json()["history"] == []
        assert store.list()[0]["title"] == "新对话"
        with store.repository.database.connect() as db:
            assert db.execute("SELECT status FROM agent_run").fetchone()[0] == 3
