"""
作者：AGI|林溪
时间：2026-12-09
描述：应用运行时门面，集中组装模型、会话、审批、Skills、MCP 和持久化组件。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import asdict, replace
from typing import Any, Dict

from ..domain.guardrails import Guardrails
from ..domain.models import Message
from ..domain.ports import ChatModel
from ..domain.skills import Skills
from ..infrastructure.llm.client import ModelConfig, ModelRegistry, create_model
from ..infrastructure.mcp.stdio_client import McpManager
from ..infrastructure.observability import create_client
from ..infrastructure.persistence.database import Database
from ..infrastructure.persistence.executions import ExecutionStore
from ..infrastructure.persistence.reports import Reports
from ..infrastructure.persistence.sqlite_session_repository import SqliteSessionRepository
from ..shared.config import Settings
from .jobs import Jobs
from .evaluations import Evaluations
from .agent_service import AgentHarness, ApprovalManager
from .model_lifecycle import ModelLifecycle
from .session_service import SessionStore


logger = logging.getLogger(__name__)


class ApplicationRuntime:
    """应用服务总门面。

    FastAPI 路由只调用这个对象，不直接拼装基础设施组件。这样接口层保持轻量，
    单元测试也能替换其中的模型或仓储实现。
    """

    def __init__(self, settings: Settings) -> None:
        """创建共享宿主组件，并通过 Factory 为每个会话提供独立 Harness。"""
        self.settings = settings
        self.langfuse = create_client(settings.langfuse_enabled)
        self.guardrails = Guardrails(settings.max_input_length)
        self.skills = Skills.load(settings.skills_dir)
        self.approvals = ApprovalManager()
        database = Database(settings.data_dir)
        self.mcp = McpManager(
            settings.mcp_stdio_command,
            settings.data_dir / "mcp-servers.json",
            settings.mcp_http_urls,
            database,
        )
        self.models = ModelRegistry(database)
        self.current_model: ChatModel = self.models.client()
        self._model_lifecycle = ModelLifecycle()
        repository = SqliteSessionRepository(database)
        self.sessions = SessionStore(repository, self._create_harness)
        self.jobs = Jobs(
            self.sessions, ExecutionStore(database), self.langfuse, settings.langfuse_capture_mode
        )
        self.evaluations = Evaluations(settings, self.models, Reports(database))

    def _create_harness(self, session_id: str) -> AgentHarness:
        """Factory 方法：为每个会话创建独立 Harness，但共享宿主级组件。"""
        workspace = self.settings.workspace_root / session_id
        workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        if workspace.is_symlink():
            raise ValueError("会话目录不能是符号链接")
        return AgentHarness(
            settings=replace(self.settings, workspace_root=workspace),
            model=self.current_model,
            guardrails=self.guardrails,
            skills=self.skills,
            approvals=self.approvals,
            mcp=self.mcp,
            model_lifecycle=self._model_lifecycle,
        )

    async def start(self) -> None:
        """加载持久化会话。"""
        try:
            await self.mcp.reload_profiles()
        except (ValueError, OSError) as exc:
            logger.warning("mcp_profiles_load_failed error=%s", type(exc).__name__)
        await self.sessions.load()
        logger.info(
            "runtime_started sessions=%d skills=%d", len(self.sessions.sessions), len(self.skills.items)
        )

    async def close(self) -> None:
        """关闭外部连接和子进程。"""
        await self.jobs.close()
        await self.mcp.disconnect()
        await self._model_lifecycle.retire(self.current_model)
        if self.langfuse is not None:
            with suppress(Exception):
                await asyncio.to_thread(self.langfuse.shutdown)
        logger.info("runtime_closed")

    async def refresh_model(self) -> None:
        """根据最新配置创建模型 Adapter，并热替换所有存量会话。"""
        previous = self.current_model
        self.current_model = self.models.client()
        for harness in self.sessions.harnesses():
            harness.model = self.current_model
        if previous is not self.current_model:
            await self._model_lifecycle.retire(previous)
        logger.info(
            "model_refreshed model=%s sessions=%d", self.current_model.name, len(self.sessions.sessions)
        )

    async def test_model(self, values: Dict[str, Any], profile_id: str | None = None) -> Dict[str, Any]:
        """使用一次性配置探测模型，不修改全局运行状态。"""
        stored = self.models.probe_config(profile_id)
        if stored is None:
            return {"ok": False, "mode": "provider", "reply": "该模型档案已不存在。"}
        current = asdict(stored)
        mapping = {
            "baseUrl": "base_url",
            "endpoint": "endpoint",
            "apiKey": "api_key",  # pragma: allowlist secret
            "model": "model",
            "reasoningEffort": "reasoning_effort",
        }
        for external, internal in mapping.items():
            if external in values and values[external] is not None:
                current[internal] = str(values[external]).strip()
        config = ModelConfig(**current)
        if not values.get("apiKey") and config.url != stored.url:
            config.api_key = ""
        mode = "mock" if config.model == "mock" else "provider"
        if mode == "provider":
            missing = [
                label
                for label, value in (
                    ("服务地址", config.base_url),
                    ("模型名称", config.model),
                    ("API Key", config.api_key),
                )
                if not value
            ]
            if missing:
                return {"ok": False, "mode": mode, "reply": f"请填写{'、'.join(missing)}。"}
        probe = create_model(config)
        logger.info("model_probe_started model=%s", probe.name)
        try:
            response = await probe.chat([Message.user("用五个字回答：测试通过")], [])
            if not response.content.strip():
                logger.warning("model_probe_empty model=%s", probe.name)
                return {"ok": False, "mode": mode, "reply": "模型未返回文本，请检查模型与接口配置。"}
            logger.info("model_probe_succeeded model=%s", probe.name)
            return {"ok": True, "mode": mode, "reply": response.content}
        except Exception as exc:
            logger.warning("model_probe_failed model=%s error=%s", probe.name, type(exc).__name__)
            return {"ok": False, "mode": mode, "reply": "请求未完成，请检查服务地址、模型名称和 API Key。"}
        finally:
            await self._model_lifecycle.retire(probe)

    async def sync_mcp_tools(self) -> None:
        """MCP 连接状态变化后，让所有会话同步远端工具。"""
        for harness in self.sessions.harnesses():
            harness.sync_mcp_tools()
        logger.info(
            "mcp_tools_synchronized sessions=%d connected=%s",
            len(self.sessions.sessions),
            self.mcp.state()["connected"],
        )
