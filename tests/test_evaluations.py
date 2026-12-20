"""作者：AGI|林溪；时间：2026-12-20；描述：评测评分、模型隔离和持久化。"""

from dataclasses import replace

from fastapi.testclient import TestClient

from app import main
from app.application import evaluations
from app.domain.models import ChatResponse, ToolCall
from app.infrastructure.llm.client import MockChatModel


def test_comparison_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    url = "/api/evaluations"
    with TestClient(main.app) as client:
        client.post("/api/model/profiles", json=dict(name="对照", model="mock", use=False))
        before = client.get("/api/model").json()
        key = before["profiles"][0]["id"]
        payload = dict(
            models=["mock", key],
            cases=[
                dict(prompt="计算 17 * 23", expected="391", tool="calculator"),
                dict(prompt="计算 1 / 0", expected="工具", tool="calculator"),
                dict(prompt="时间", expected="不可能", tool="get_time"),
            ],
        )
        result = client.post(url, json=payload).json()
        assert client.get("/api/model").json() == before
        assert len(result["results"]) == 2
        for group in result["results"]:
            assert group["passed"] == 1 and group["known"] == 3
            assert group["items"][1]["matched"] and not group["items"][1]["toolOk"]
        assert client.post(url, json=dict(payload, models=["missing"])).status_code == 422
        assert client.post(url, json=dict(payload, models=["mock", "mock"])).status_code == 422
        assert client.get("/api/runs").json()["runs"] == []
    with TestClient(main.app) as client:
        assert client.get(url).json()[0]["id"] == result["id"]
        assert client.get(url + "/" + result["id"]).json() == result


def test_trial_restricts_tools_and_hides_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))

    class Other(MockChatModel):
        async def chat_stream(self, messages, tools, emit):
            if messages[-1].role == "tool":
                return ChatResponse("blocked")
            if messages[-1].content == "error":
                raise RuntimeError("secret-marker")
            return ChatResponse("", [ToolCall("id", "run_command", '{"command":"printf test"}')])

    monkeypatch.setattr(evaluations, "create_model", lambda cfg: Other())
    with TestClient(main.app) as client:
        out = client.post(
            "/api/evaluations",
            json=dict(
                models=["mock"],
                cases=[dict(prompt="error", expected="secret"), dict(prompt="test", expected="blocked")],
            ),
        )
        assert "secret-marker" not in out.text
        items = out.json()["results"][0]["items"]
        assert items[0]["error"] == "RuntimeError" and not items[0]["passed"]
        assert items[1]["tools"][0]["status"] == 4


def test_two_provider_profiles_receive_same_samples(tmp_path, monkeypatch):
    import httpx
    import json

    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    calls = []
    original = httpx.AsyncClient

    def upstream(request):
        payload = json.loads(request.content)
        calls.append((request.url.host, payload["model"], payload["messages"][-1]["content"]))
        value = "391" if payload["model"] == "alpha" else "390"
        data = {"choices": [{"delta": {"content": value}}], "usage": {"total_tokens": 21}}
        return httpx.Response(200, text="data: " + json.dumps(data) + "\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **opts: original(**opts, transport=httpx.MockTransport(upstream))
    )
    with TestClient(main.app) as client:
        for name in ("alpha", "beta"):
            profile = dict(
                name=name,
                model=name,
                baseUrl=f"https://{name}.invalid",
                apiKey="private-test-key",  # pragma: allowlist secret
            )
            assert client.post("/api/model/profiles", json=profile).is_success
        profiles = client.get("/api/model").json()["profiles"]
        payload = dict(models=[p["id"] for p in profiles], cases=[dict(prompt="17 * 23", expected="391")])
        result = client.post("/api/evaluations", json=payload)
        assert calls == [(f"{name}.invalid", name, "17 * 23") for name in ("alpha", "beta")]
        assert [r["passed"] for r in result.json()["results"]] == [1, 0]
        assert all(r["tokens"] == 21 and not r["mock"] for r in result.json()["results"])
        assert "private-test-key" not in result.text
        assert client.get("/api/model").json()["mock"]
