"""作者：AGI|林溪；时间：2026-12-20；描述：工作区与 Docker 执行边界回归。"""

from dataclasses import replace
import os

from fastapi.testclient import TestClient
import pytest

from app import main
from app.infrastructure.tools.builtin import build_base_tools
from app.infrastructure.tools.sandbox import docker_args


def test_files(tmp_path, monkeypatch):
    root = tmp_path / "work"
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, workspace_root=root))
    with TestClient(main.app) as client:
        sid = client.post("/api/sessions").json()["session"]["id"]
        url = f"/api/sessions/{sid}/files"
        folder = root / sid / "文档"
        folder.mkdir()
        (folder / "a.txt").write_text("验证" * 20000)
        (folder / "binary").write_bytes(b"\x00")
        (root / sid / "link").symlink_to(tmp_path)
        assert client.get(url).json()["entries"] == [{"name": "文档", "directory": True, "size": 0}]
        assert client.get(url, params={"path": "文档/a.txt"}).json()["truncated"]
        assert client.get(url, params={"path": "文档/binary"}).json()["text"] is None
        file = client.get(url, params={"path": "文档/a.txt", "download": True})
        assert file.text == "验证" * 20000 and "attachment" in file.headers["content-disposition"]
        for path in ["../../", "/etc", "link", "link/agent-harness.db", "missing"]:
            assert client.get(url, params={"path": path}).status_code == 404


async def test_docker_fail_closed(tmp_path, monkeypatch):
    args = docker_args("example", "alpine", tmp_path, ["pwd"])
    assert "--network=none" in args and "--read-only" in args and args[-2:] == ["alpine", "pwd"]
    monkeypatch.setenv("PATH", str(tmp_path))
    tools = build_base_tools(replace(main.settings, workspace_root=tmp_path, command_executor="docker"))
    result = await tools.invoke_result("run_command", {"command": "/bin/pwd", "__approved": True})
    assert result.outcome == "failed"


@pytest.mark.skipif(os.getenv("VERIFY_DOCKER") != "1", reason="需要本机 Docker 和 Alpine")
async def test_docker_real(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_PRIVATE_TEST", "hidden")
    tools = build_base_tools(replace(main.settings, workspace_root=tmp_path, command_executor="docker"))

    async def run(command, timeout=10):
        return await tools.invoke_result(
            "run_command", {"command": command, "__approved": True, "timeout": timeout}
        )

    assert (await run("pwd")).text.strip() == "/workspace"
    assert "HARNESS_PRIVATE_TEST" not in (await run("env")).text
    assert (await run("touch visible")).outcome == "success" and (tmp_path / "visible").exists()
    assert (await run("touch /outside")).outcome == "failed"
    assert (await run("cat /sys/class/net/eth0/address")).outcome == "failed"
    assert (await run("id -u")).text.strip() != "0"
    assert "超时" in (await run("sleep 15", 1)).text
