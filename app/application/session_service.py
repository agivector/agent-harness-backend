"""作者：AGI|林溪；时间：2026-12-14；描述：按需加载会话，协调运行、保存和清理。"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import monotonic
from typing import Callable

from ..domain.repositories import HISTORY_WINDOW, SessionRepository
from .agent_service import AgentHarness

MAX_SESSIONS = 50  # 仅供独立旧版转换工具使用


@dataclass
class Session:
    """数字编号在 API 中以字符串传输，避免浏览器丢失精度。"""

    id: str
    title: str
    create_time: str
    update_time: str
    harness: AgentHarness
    title_manually_set: bool = False
    pinned: bool = False
    touched: float = field(default_factory=monotonic)
    pending_turns: int = 0
    turn: asyncio.Lock = field(default_factory=asyncio.Lock)

    def meta(self):
        """返回会话列表需要的字段。"""
        return {
            "id": self.id,
            "title": self.title,
            "createTime": self.create_time,
            "updateTime": self.update_time,
            "historySize": self.harness.history_size,
            "pinned": self.pinned,
        }

    def busy(self):
        """涵盖插件连接、模型调用和结果持久化。"""
        return self.pending_turns > 0 or self.turn.locked() or self.harness.lock.locked()


class SessionStore:
    """数据库负责会话列表，内存只保留使用过的执行环境。"""

    def __init__(self, repository: SessionRepository, factory: Callable[[str], AgentHarness]):
        """注入仓储与执行环境工厂。"""
        self.repository = repository
        self.factory = factory
        self.sessions: dict[str, Session] = {}
        self.cache_limit = 16
        self.idle_seconds = 1800
        self._restore_lock = asyncio.Lock()
        self._trusted: set[str] = set()

    async def load(self):
        """新库创建一个空会话，启动不加载消息。"""
        if not self.list(1):
            self.repository.create()

    def list(self, limit=-1, offset=0, query=""):
        """仅查询导航数据，避免创建会话执行环境。"""
        return self.repository.list_sessions(limit, offset, query)

    @asynccontextmanager
    async def running(self, session: Session):
        """将等待同一会话执行锁的回合也纳入保护，避免释放锁时被提前淘汰。"""
        session.pending_turns += 1
        try:
            async with session.turn:
                yield
        finally:
            session.pending_turns -= 1
            if self.sessions.get(session.id) is session:
                self.sessions.pop(session.id)
                session.touched = monotonic()
                self.sessions[session.id] = session
            self.trim()

    def trim(self, keep=None):
        """按最近使用顺序淘汰空闲会话。执行和审批期间允许临时超额。"""
        now = monotonic()
        for sid, session in list(self.sessions.items()):
            if sid == keep or session.busy():
                continue
            if len(self.sessions) > self.cache_limit or now - session.touched >= self.idle_seconds:
                if session.harness.trust_all_tools:
                    self._trusted.add(sid)
                self.sessions.pop(sid)

    def _activate(self, sid, result=None):
        """只在主事件循环中创建和移动实例，缓存淘汰不撤销同进程的会话授权。"""
        session = self.sessions.pop(sid, None)
        if session is None:
            if result is None:
                return None
            row, state = result
            harness = self.factory(sid)
            harness.restore(state)
            harness.trust_all_tools = sid in self._trusted
            self._trusted.discard(sid)
            session = Session(
                sid,
                row["title"],
                row["create_time"],
                row["update_time"],
                harness,
                bool(row["is_manual_title"]),
                bool(row["pinned"]),
            )
        session.touched = monotonic()
        self.sessions[sid] = session
        self.trim(keep=sid)
        return session

    def get(self, session_id):
        """同步入口供启动和本地调用使用，缺省时取最近创建的会话。"""
        sid = session_id if session_id is not None else self.repository.latest_id()
        session = self._activate(sid) or self._activate(sid, self.repository.load(sid))
        if session is None:
            raise KeyError(sid)
        return session

    async def get_for_chat(self, session_id):
        """冷加载交给工作线程，同一会话并发恢复共享一个执行环境。"""
        sid = session_id if session_id is not None else self.repository.latest_id()
        if sid in self.sessions:
            return self._activate(sid)
        async with self._restore_lock:
            if sid in self.sessions:
                return self._activate(sid)
            return self._activate(sid, await asyncio.to_thread(self.repository.load, sid))

    async def pin(self, sid, pinned):
        """保持置顶状态与正在使用的会话一致，不加载未打开的消息。"""
        async with self._restore_lock:
            if not self.repository.pin(sid, pinned):
                return False
            if sid in self.sessions:
                self.sessions[sid].pinned = pinned
            return True

    async def create(self):
        """立即持久化新会话，不淘汰历史。"""
        return self.get(self.repository.create())

    async def clear_all(self):
        """没有回合执行时清空所有会话。"""
        async with self._restore_lock:
            if any(s.busy() for s in self.sessions.values()):
                return None
            sid = self.repository.create(clear=True)
            self.sessions.clear()
            self._trusted.clear()
            return self.get(sid)

    async def delete(self, session_id):
        """删除成功后移除对应缓存。"""
        if session_id not in self.sessions or self.sessions[session_id].busy():
            return False
        deleted = self.repository.delete(session_id)
        self.sessions.pop(session_id, None)
        self._trusted.discard(session_id)
        return deleted

    async def rename(self, session_id, title):
        """人工标题不会被首轮消息覆盖。"""
        session = await self.get_for_chat(session_id)
        if session is None:
            return None
        session.update_time = self.repository.rename(session_id, title)
        session.title = title
        session.title_manually_set = True
        return session.meta()

    async def save(self, session, message, run_id, start, answer=None):
        """只提交本轮新增消息与当前会话的状态。"""
        title = session.title
        if not session.title_manually_set and title == "新对话" and message.strip():
            content = " ".join(message.split())
            title = content[:24] + ("…" if len(content) > 24 else "")
        harness = session.harness
        snapshot = harness.snapshot(start)
        snapshot["answer"] = answer
        session.update_time = self.repository.finish_run(
            session.id,
            run_id,
            title,
            snapshot["historyOffset"],
            snapshot,
            harness.last_duration_ms,
            harness.last_tokens,
        )
        harness.trim_history(HISTORY_WINDOW)
        session.title = title

    def harnesses(self):
        """只更新已加载的执行环境。"""
        return [session.harness for session in self.sessions.values()]
