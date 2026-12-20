"""作者：AGI|林溪；时间：2026-12-14；描述：验证运行数据位置、会话产物和命令临时目录。"""

from dataclasses import replace
from pathlib import Path

import pytest

from app.application.runtime import ApplicationRuntime
from app.shared.config import load_settings


def test_default_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("DATA_DIR", "WORKSPACE_ROOT", "TEMP_DIR"):
        monkeypatch.delenv(key, raising=False)
    config = load_settings()
    root = tmp_path / ".agent-harness"
    assert config.data_dir == root / "data"
    assert config.workspace_root == root / "workspace"
    assert config.temp_dir == root / "temp"


@pytest.mark.asyncio
async def test_session_files_and_command_temp(tmp_path):
    config = replace(
        load_settings(),
        data_dir=tmp_path / "data",
        workspace_root=tmp_path / "workspace",
        temp_dir=tmp_path / "temp",
    )
    runtime = ApplicationRuntime(config)
    await runtime.start()
    try:
        first = runtime.sessions.get(None)
        second = await runtime.sessions.create()
        for session in (first, second):
            tools = session.harness.tools
            await tools.invoke("fs_write", {"path": "报告.html", "content": session.id})
            directory = config.workspace_root / session.id
            assert (directory / "报告.html").read_text(encoding="utf-8") == session.id
            assert Path((await tools.invoke("run_command", {"command": "pwd"})).strip()) == directory
            result = await tools.invoke("run_command", {"command": "mktemp", "__approved": True})
            temporary = Path(result.strip())
            assert temporary.parent.parent == config.temp_dir
            assert not temporary.parent.exists()
        assert "路径超出工作区" in await first.harness.tools.invoke(
            "fs_read", {"path": f"../{second.id}/报告.html"}
        )
    finally:
        await runtime.close()
    runtime = ApplicationRuntime(config)
    await runtime.start()
    try:
        for session in (first, second):
            restored = runtime.sessions.get(session.id)
            assert await restored.harness.tools.invoke("fs_read", {"path": "报告.html"}) == "1: " + session.id
    finally:
        await runtime.close()
