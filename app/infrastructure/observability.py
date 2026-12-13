"""
作者：AGI|林溪
时间：2026-12-13
描述：按对话轮次组织 Langfuse 观测，隔离 SDK 故障和业务数据。
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from ..domain.models import ChatResponse, Message
from .trace_content import safe_content


logger = logging.getLogger(__name__)
_client: ContextVar[Any] = ContextVar("turn_langfuse", default=None)


def create_client(enabled: bool) -> Any:
    """仅在显式启用且目标地址和两项凭据齐备时加载可选依赖。"""
    if not enabled:
        return None
    if not all(
        os.getenv(key, "").strip()
        for key in (
            "LANGFUSE_BASE_URL",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        )
    ):
        logger.warning("langfuse_disabled reason=incomplete_config")
        return None
    try:
        from langfuse import Langfuse
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider

        # 独立 provider 避免把宿主其他 HTTP、数据库等自动埋点发到 Langfuse。
        provider = TracerProvider(resource=Resource({"service.name": "agent-harness"}))
        return Langfuse(tracer_provider=provider, timeout=3)
    except Exception as exc:
        logger.warning("langfuse_disabled reason=%s", type(exc).__name__)
        return None


@dataclass
class Observation:
    """默认只记元数据，调试模式单独保存经过过滤的输入输出。"""

    outcome: str = "success"
    usage: dict[str, int] | None = None
    debug: bool = False
    content: dict[str, Any] = field(default_factory=dict)

    def capture(self, *, input: Any = None, output: Any = None) -> None:
        """采集失败时丢弃对应字段，不能影响业务或回退到原文。"""
        if not self.debug:
            return
        for key, value in (("input", input), ("output", output)):
            if value is not None:
                with suppress(Exception):
                    self.content[key] = safe_content(value)

    def record_usage(self, response: ChatResponse) -> None:
        """只记录提供方实际返回的计数，保留零值。"""
        if self.debug:
            with suppress(Exception):
                self.capture(output=Message.assistant(response.content, response.tool_calls).to_wire())
        counts = {
            "input": response.input_tokens,
            "output": response.output_tokens,
            "total": response.total_tokens,
        }
        self.usage = {
            key: value for key, value in counts.items() if type(value) is int and value >= 0
        } or None


_current: ContextVar[Observation | None] = ContextVar("debug_observation", default=None)


def capture_model_request(payload: dict, messages: list[Message] | None = None) -> None:
    """仅采集模型请求体，认证头和客户端配置不进入采集路径。"""
    observation = _current.get()
    if observation is not None:
        with suppress(Exception):
            if messages is not None:
                payload = {**payload, "messages": [item.to_wire() for item in messages]}
            observation.capture(input=payload)


@contextmanager
def observe(
    name: str,
    kind: str = "span",
    *,
    session_id: str | None = None,
    model: str | None = None,
    debug: bool = False,
    **metadata: str | int,
) -> Iterator[Observation]:
    """嵌套计时，显式关闭上下文，避免 SDK 自动采集业务异常和堆栈。"""
    state = Observation()
    client = _client.get()
    if client is None:
        yield state
        return

    stack = ExitStack()
    span = None
    try:
        # 模型标识只接受常见名称格式，避免上传误填的 URL 或凭据。
        options = {}
        if (
            model
            and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", model)
            and not model.startswith(("sk-", "pk-"))
            and "://" not in model
        ):
            options["model"] = model
        span = stack.enter_context(
            client.start_as_current_observation(
                name=name,
                as_type=kind,
                **options,
            )
        )
        if session_id is not None:
            from langfuse import propagate_attributes

            stack.enter_context(propagate_attributes(session_id=session_id))
            logger.info("langfuse_turn session_id=%s trace_id=%s", session_id, span.trace_id)
    except Exception as exc:
        logger.warning("langfuse_start_failed reason=%s", type(exc).__name__)

    # 父节点创建失败时停用其子树，避免一个回合产生多条孤立 Trace。
    token = _client.set(client if span is not None else None)
    state.debug = span is not None and (debug if session_id is not None else _current.get() is not None)
    current = _current.set(state if state.debug else None)
    try:
        yield state
    except asyncio.CancelledError:
        if state.outcome != "disconnected":
            state.outcome = "cancelled"
        raise
    except Exception as exc:
        # 异常正文可能携带服务端响应或认证信息，只导出分类。
        state.capture(output={"error": type(exc).__name__})
        state.outcome = "failed"
        raise
    finally:
        _current.reset(current)
        _client.reset(token)
        if span is not None:
            level = {"success": "DEFAULT", "failed": "ERROR"}.get(state.outcome, "WARNING")
            with suppress(Exception):
                # 教学模型的数字仅供本地 UI 演示，避免计入实际消耗。
                usage = {"usage_details": state.usage} if state.usage and model != "mock" else {}
                span.update(
                    level=level,
                    status_message=state.outcome,
                    metadata={**metadata, "outcome": state.outcome},
                    **usage,
                    **state.content,
                )
        with suppress(Exception):
            stack.close()


@contextmanager
def trace_turn(
    client: Any, session_id: str, mode: str, capture_mode: str = "metadata"
) -> Iterator[Observation]:
    """在实际执行回合的任务内绑定客户端，并在保存后结束根节点。"""
    token = _client.set(client)
    try:
        with observe(
            "agent.chat", "agent", session_id=session_id, mode=mode, debug=capture_mode == "debug"
        ) as turn:
            yield turn
    finally:
        _client.reset(token)
