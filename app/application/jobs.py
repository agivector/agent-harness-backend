"""作者：AGI|林溪；时间：2026-12-20；描述：后台任务生命周期、检查点恢复及审批关联。"""

import asyncio
import logging

from .checkpoint import Checkpoint, Paused, execution_identity
from ..infrastructure.observability import trace_turn

logger = logging.getLogger(__name__)


class Jobs:
    """后台生成独占新会话，任务由运行时持有，和 SSE 连接生命周期分离。"""

    def __init__(self, sessions, store, langfuse, capture_mode):
        """只在进程内持有运行中的任务及当前审批请求。"""
        self.sessions = sessions
        self.store = store
        self.langfuse = langfuse
        self.capture_mode = capture_mode
        self.live = {}
        self.approvals = {}

    def detail(self, run_id):
        """返回可回放的轨迹及当前进程内仍有效的审批。"""
        row = self.store.runs(run_id)
        if row:
            row["approval"] = self.approvals.get(run_id)
            row["running"] = run_id in self.live
            row["resumable"] = bool(
                row["nextAction"] and row["latest"] and not row["running"] and row["status"] in (0, 3, 4, 5)
            )
        return row

    async def start(self, message, single):
        """立即登记任务，返回编号供后续查询。"""
        session = await self.sessions.create()
        run_id = self.sessions.repository.start_run(session.id, session.harness.model.name, message, True)
        await self._launch(session, run_id, message, single, None)
        return str(run_id)

    async def resume(self, run_id, single):
        """拒绝不同模型、会话已变更或重复提交的恢复请求。"""
        row = self.detail(run_id)
        if not row or not row["resumable"]:
            raise ValueError("没有可安全继续的检查点，可能已有新回合或工具结果尚未确认。")
        session = await self.sessions.get_for_chat(row["sessionId"])
        if not session or session.busy() or session.harness.model.name != row["model"]:
            raise ValueError("会话繁忙、已删除或当前模型与任务不一致。")
        identity = execution_identity(session.harness.model, session.harness.settings)
        saved = self.store.claim(run_id, identity)
        if not saved:
            raise ValueError("检查点已失效，或模型连接、工作区和命令环境已变化。")
        await self._launch(session, run_id, row["input"], single, saved)

    async def _launch(self, session, run_id, message, single, saved):
        """先启动协程再响应，避免取消请求早于任务获得执行锁。"""
        self.live[run_id] = asyncio.create_task(self._work(session, run_id, message, single, saved))
        await asyncio.sleep(0)

    async def _work(self, session, run_id, message, single, saved):
        """每次推进共享原回合编号。暂停时丢弃未提交对象，恢复以数据库为准。"""
        repo = self.sessions.repository

        async def emit(event, data):
            """仅保存结构化执行事件，审批凭据不落库。"""
            if event == "trace":
                repo.record_step(run_id, data)
                if data["kind"] == "approval_result":
                    self.approvals.pop(run_id, None)
            elif event == "approval":
                self.approvals[run_id] = data

        try:
            async with self.sessions.running(session):
                h = session.harness
                start = len(h.history)
                point = Checkpoint(self.store, run_id, single, saved)
                with trace_turn(self.langfuse, session.id, "background", self.capture_mode) as turn:
                    async with h.selected_plugins([]):
                        try:
                            answer = await h.chat(message, emit, point)
                        except Paused:
                            turn.outcome = "paused"
                            self.sessions.sessions.pop(session.id, None)
                            return
                    await self.sessions.save(session, message, run_id, start, answer)
        except (Exception, asyncio.CancelledError) as exc:
            self.sessions.sessions.pop(session.id, None)
            repo.fail_run(run_id, isinstance(exc, asyncio.CancelledError), type(exc).__name__)
            logger.warning("job_stopped run_id=%s reason=%s", run_id, type(exc).__name__)
        finally:
            self.approvals.pop(run_id, None)
            self.live.pop(run_id, None)

    async def cancel(self, run_id):
        """取消后台执行，已经产生的工具副作用不会撤销。"""
        task = self.live.get(run_id)
        if task is None:
            return self.store.cancel_paused(run_id)
        task.cancel()
        await task
        return True

    async def close(self):
        """关闭运行时前结束所有后台任务并保存可恢复状态。"""
        tasks = list(self.live.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
