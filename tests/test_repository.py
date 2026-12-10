"""
作者：AGI|林溪
时间：2026-12-09
描述：验证 JSON Repository 的保存、读取和空文件降级行为。
"""

from pathlib import Path

import pytest

from app.infrastructure.persistence.json_session_repository import JsonSessionRepository


@pytest.mark.asyncio
async def test_json_repository_round_trip(tmp_path: Path) -> None:
    """会话快照保存后应可以完整恢复。"""
    repository = JsonSessionRepository(tmp_path / "sessions.json")
    payload = [{"id": "s1", "title": "测试会话", "harness": {"history": []}}]
    await repository.save_all(payload)
    assert await repository.load_all() == payload


@pytest.mark.asyncio
async def test_json_repository_missing_file_returns_empty(tmp_path: Path) -> None:
    """首次启动没有文件时不应抛出异常。"""
    repository = JsonSessionRepository(tmp_path / "missing.json")
    assert await repository.load_all() == []

