"""
作者：AGI|林溪
时间：2026-12-10
描述：验证旧数据转换、预览、重复导入和凭据处理。
"""

import json

import pytest

from app.import_legacy import import_data


def test_import_keeps_current_data_and_restores_trace(tmp_path):
    """导入只追加新记录，保留目标内容，并转换旧工具与上下文数据。"""
    source = tmp_path / "legacy.json"
    source.write_text(
        json.dumps(
            {
                "counter": 2,
                "sessions": [
                    {
                        "id": "s2",
                        "title": "旧会话",
                        "createdAt": 1000,
                        "updatedAt": 2000,
                        "history": [
                            {"role": "user", "content": "问题"},
                            {"role": "assistant", "content": "回答", "model": "example"},
                        ],
                        "memory": [{"key": "偏好", "value": "中文"}],
                        "trace": [
                            {
                                "type": "tool_call",
                                "label": "工具调用",
                                "detail": "calculator {expression=2 + 2}",
                            },
                            {"type": "tool_result", "label": "观察", "detail": "4"},
                        ],
                        "context": {"user": {"tokens": 5}, "assistant": {"tokens": 2}, "total": 7},
                        "ctxTimeline": [{"turn": 1, "tokens": 7, "msgs": 3, "compact": True}],
                        "lastCompact": {"before": 17, "after": 7, "mode": "summary"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    destination = tmp_path / "data"
    destination.mkdir()
    existing = {"id": "s2", "harness": {"history": []}}
    target = destination / "sessions.json"
    baseline = json.dumps({"sessions": [existing]})
    target.write_text(baseline, encoding="utf-8")

    assert import_data(destination, sessions=source)["sessions_added"] == 1
    assert target.read_text(encoding="utf-8") == baseline
    assert import_data(destination, sessions=source, apply=True)["sessions_added"] == 1
    original, imported = json.loads(target.read_text(encoding="utf-8"))["sessions"]
    assert original == existing
    assert imported["id"] != existing["id"]
    assert imported["historySize"] == 2
    harness = imported["harness"]
    assert harness["memory"] == {"偏好": "中文"}
    assert harness["context"]["history"] == 7
    assert harness["ctxTimeline"] == [{"turn": 1, "tokens": 7, "messages": 3, "compacted": True}]
    assert harness["trace"][-1]["data"]["observation"] == "4"
    assert harness["history"][-1]["trace"] == harness["trace"]
    assert import_data(destination, sessions=source, apply=True)["sessions_skipped"] == 1
    backups = list(destination.glob("sessions.json.*.bak"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == baseline
    assert backups[0].stat().st_mode & 0o777 == 0o600


def test_import_does_not_activate_profiles_or_copy_keys_by_default(tmp_path):
    """保留当前模型，只有显式选择时才复制旧档案的凭据。"""
    source = tmp_path / "legacy-models.json"
    source.write_text(
        json.dumps(
            {
                "activeId": "old",
                "profiles": [
                    {
                        "id": "old",
                        "baseUrl": "https://example.test",
                        "model": "example",
                        "apiKey": "test-only",  # pragma: allowlist secret
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    destination = tmp_path / "current"
    destination.mkdir()
    target = destination / "model-profiles.json"
    target.write_text(
        json.dumps({"current": {"model": "mock"}, "active_id": "existing", "profiles": [{"id": "existing"}]}),
        encoding="utf-8",
    )
    import_data(destination, profiles=source, apply=True)
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["active_id"] == "existing" and data["current"] == {"model": "mock"}
    assert data["profiles"][-1]["api_key"] == ""
    alternate = tmp_path / "alternate"
    import_data(alternate, profiles=source, include_keys=True, apply=True)
    saved = alternate / "model-profiles.json"
    saved_profile = json.loads(saved.read_text(encoding="utf-8"))["profiles"][0]
    assert saved_profile["api_key"] == "test-only"  # pragma: allowlist secret
    assert saved.stat().st_mode & 0o777 == 0o600


def test_import_refuses_invalid_destination(tmp_path):
    """损坏的目标文件保持原样，避免显式导入时丢失历史。"""
    source = tmp_path / "legacy.json"
    source.write_text('{"sessions":[]}', encoding="utf-8")
    target = tmp_path / "sessions.json"
    target.write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        import_data(tmp_path, sessions=source, apply=True)
    assert target.read_text(encoding="utf-8") == "broken"
