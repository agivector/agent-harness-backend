"""
作者：AGI|林溪
时间：2026-12-09
描述：SessionRepository 的 JSON 文件实现，使用临时文件和原子替换降低损坏风险。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Dict, List

from ...domain.repositories import SessionRepository


logger = logging.getLogger(__name__)


class JsonSessionRepository(SessionRepository):
    """适合单机演示和个人部署的轻量会话仓储。"""

    def __init__(self, path: Path) -> None:
        """绑定 JSON 文件路径并创建进程内写锁。"""
        self.path = path
        self._lock = asyncio.Lock()

    async def load_all(self) -> List[Dict[str, Any]]:
        """读取 JSON 文件；文件不存在或内容损坏时返回空列表。"""
        if not self.path.is_file():
            logger.info("session_store_missing path=%s", self.path)
            return []
        try:
            root = json.loads(await asyncio.to_thread(self.path.read_text, encoding="utf-8"))
            sessions = root.get("sessions") or []
            logger.info("session_store_loaded path=%s count=%d", self.path, len(sessions))
            return sessions if isinstance(sessions, list) else []
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("session_store_load_failed path=%s error=%s", self.path, type(exc).__name__)
            return []

    async def save_all(self, sessions: List[Dict[str, Any]]) -> None:
        """先写临时文件，再原子替换正式文件。"""
        async with self._lock:
            payload = json.dumps({"sessions": sessions}, ensure_ascii=False, indent=2)
            temp = self.path.with_suffix(".tmp")
            await asyncio.to_thread(temp.write_text, payload, encoding="utf-8")
            await asyncio.to_thread(temp.replace, self.path)
            logger.debug("session_store_saved path=%s count=%d", self.path, len(sessions))

