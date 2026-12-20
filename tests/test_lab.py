"""作者：AGI|林溪；时间：2026-12-20；描述：验证交互式实验的工具、权限、压缩与会话隔离。"""

from dataclasses import replace
from fastapi.testclient import TestClient
from app import main


def test_lab(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:

        def run(prompt, **options):
            return client.post("/api/lab", json=dict(prompt=prompt, **options)).json()["turns"][-1]

        denied = run("计算 17 * 23", denyCalculator=True)
        assert denied["tools"][0]["status"] == 4
        assert not any(e["kind"] == "tool_call" for e in denied["steps"])
        assert run("计算 17 * 23")["answer"].endswith("391")
        assert run("计算 17 / 0")["tools"][0]["status"] == 3
        assert run("查询时间")["tools"][0]["name"] == "get_time"
        compact = run("我的项目代号为蓝鲸", turns=9)
        assert "蓝鲸" in compact["summary"] and compact["messages"] == 7
        assert compact["compact"]["before"] == 18
        assert not client.get("/api/runs").json()["runs"]
        assert client.post("/api/lab", json=dict(prompt="test", turns=13)).status_code == 422
