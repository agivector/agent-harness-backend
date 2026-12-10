"""
作者：AGI|林溪
时间：2026-12-09
描述：定义持久化仓储端口，使应用层不依赖 JSON、数据库等具体存储技术。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List


class SessionRepository(ABC):
    """会话仓储抽象。

    Repository 模式把“业务如何使用会话”和“会话保存在哪里”分离。
    将来替换为 SQLite、PostgreSQL 时，应用服务无需修改。
    """

    @abstractmethod
    async def load_all(self) -> List[Dict[str, Any]]:
        """读取所有会话快照。"""

    @abstractmethod
    async def save_all(self, sessions: List[Dict[str, Any]]) -> None:
        """保存所有会话快照。"""

