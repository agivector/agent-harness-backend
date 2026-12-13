"""
作者：AGI|林溪
时间：2026-12-09
描述：应用层会话服务，负责会话隔离、标题生成、生命周期和持久化协调。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from ..domain.repositories import SessionRepository
from .agent_service import AgentHarness


logger = logging.getLogger(__name__)
MAX_SESSIONS = 50


@dataclass
class Session:
    """聚合一个会话的元数据和独立 AgentHarness。"""

    id: str
    title: str
    created_at: int
    updated_at: int
    harness: AgentHarness
    title_manually_set: bool = False

    def meta(self) -> Dict[str, Any]:
        """生成可安全返回给页面的会话摘要。"""
        return {
            "id": self.id,
            "title": self.title,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "historySize": len(self.harness.history),
        }

    def snapshot(self) -> Dict[str, Any]:
        """组装仓储所需的会话元数据和 Agent 状态。"""
        return {
            **self.meta(),
            "titleManuallySet": self.title_manually_set,
            "harness": self.harness.snapshot(),
        }


class SessionStore:
    """会话应用服务。

    当前使用 JSON 做轻量持久化；后续可以通过 Repository 接口替换为数据库。
    """

    def __init__(
        self,
        repository: SessionRepository,
        factory: Callable[[], AgentHarness],
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        """注入仓储和 Harness Factory，并初始化内存会话表。"""
        self.repository = repository
        self.factory = factory
        self.max_sessions = max_sessions
        self.sessions: Dict[str, Session] = {}
        self.lock = asyncio.Lock()

    async def load(self) -> None:
        """从磁盘恢复全部会话；文件不存在或损坏时创建默认会话。"""
        try:
            for item in await self.repository.load_all():
                harness = self.factory()
                harness.restore(item.get("harness") or {})
                session = Session(
                    id=str(item["id"]),
                    title=str(item.get("title") or "新对话"),
                    created_at=int(item.get("createdAt") or time.time() * 1000),
                    updated_at=int(item.get("updatedAt") or time.time() * 1000),
                    harness=harness,
                    title_manually_set=item.get("titleManuallySet") is True,
                )
                self.sessions[session.id] = session
        except (ValueError, KeyError, TypeError):
            self.sessions.clear()
        if not self.sessions:
            await self.create()
        logger.info("sessions_loaded count=%d", len(self.sessions))

    async def save(self) -> None:
        """使用临时文件加原子替换保存会话，降低进程中断造成的数据损坏。"""
        async with self.lock:
            snapshots = [session.snapshot() for session in self.sessions.values()]
            await self.repository.save_all(snapshots)
        logger.debug("sessions_saved count=%d", len(snapshots))

    def _new_session(self) -> Session:
        """创建空会话实例，调用方决定何时将它加入会话表。"""
        now = int(time.time() * 1000)
        return Session(
            id="s_" + uuid.uuid4().hex[:10],
            title="新对话",
            created_at=now,
            updated_at=now,
            harness=self.factory(),
        )

    async def create(self) -> Session:
        """创建新会话；达到上限时淘汰最早创建的会话。"""
        async with self.lock:
            if len(self.sessions) >= self.max_sessions:
                oldest = next(iter(self.sessions))
                self.sessions.pop(oldest, None)
            session = self._new_session()
            self.sessions[session.id] = session
            logger.info("session_created session_id=%s count=%d", session.id, len(self.sessions))
            return session

    def list(self) -> List[Dict[str, Any]]:
        """按最近创建优先返回全部会话摘要。"""
        return [session.meta() for session in reversed(list(self.sessions.values()))]

    def get(self, session_id: Optional[str]) -> Session:
        """按 ID 解析会话；未指定时返回最近会话。"""
        if session_id is not None:
            return self.sessions[session_id]
        if not self.sessions:
            raise RuntimeError("没有可用会话")
        return next(reversed(self.sessions.values()))

    async def get_for_chat(self, session_id: Optional[str]) -> Optional[Session]:
        """在批量清空落盘后解析聊天会话，避免将旧 ID 的请求发给新会话。"""
        async with self.lock:
            return self.sessions.get(session_id) if session_id is not None else self.get(None)

    async def clear_all(self) -> Optional[Session]:
        """无对话运行时原子写入一个空白会话，再替换内存中的列表。"""
        async with self.lock:
            if any(session.harness.lock.locked() for session in self.sessions.values()):
                return None
            removed = len(self.sessions)
            session = self._new_session()
            await self.repository.save_all([session.snapshot()])
            self.sessions = {session.id: session}
        logger.info("sessions_cleared removed=%d replacement_id=%s", removed, session.id)
        return session

    async def delete(self, session_id: str) -> bool:
        """删除指定会话，并确保系统始终保留至少一个会话。"""
        async with self.lock:
            existed = self.sessions.pop(session_id, None) is not None
            if not self.sessions:
                session = self._new_session()
                self.sessions[session.id] = session
        logger.info(
            "session_deleted session_id=%s existed=%s count=%d", session_id, existed, len(self.sessions)
        )
        return existed

    def touch(self, session: Session, user_message: str) -> None:
        """收到新消息时更新时间，并为首次输入生成简短标题。"""
        if not session.title_manually_set and session.title == "新对话" and user_message.strip():
            title = " ".join(user_message.split())
            session.title = title[:24] + ("…" if len(title) > 24 else "")
        session.updated_at = int(time.time() * 1000)

    async def rename(self, session_id: str, title: str) -> Optional[Dict[str, Any]]:
        """持久化人工标题，写盘成功后再更新内存。"""
        async with self.lock:
            session = self.sessions.get(session_id)
            if session is None:
                return None
            snapshots = {item.id: item.snapshot() for item in self.sessions.values()}
            snapshots[session_id].update(title=title, titleManuallySet=True)
            await self.repository.save_all(list(snapshots.values()))
            session.title = title
            session.title_manually_set = True
        logger.info("session_renamed session_id=%s", session_id)
        return session.meta()

    def harnesses(self) -> List[AgentHarness]:
        """返回所有会话的 Harness，供模型和 MCP 热更新使用。"""
        return [session.harness for session in self.sessions.values()]
