"""
作者：AGI|林溪
时间：2026-12-09
描述：提供流式与 JSON 对话、审批和 Guardrails 控制接口。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import AsyncIterator, Dict, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from ...application.agent_service import Emit
from ...application.artifacts import html_artifacts
from ...application.runtime import ApplicationRuntime
from ...application.session_service import Session
from ...infrastructure.mcp.stdio_client import PluginUnavailableError
from ...infrastructure.observability import observe, trace_turn
from ..dependencies import get_runtime
from ..schemas import ApprovalRequest, ChatRequest, ToolPermissionRequest


router = APIRouter(prefix="/api", tags=["chat"])
logger = logging.getLogger(__name__)


def _sse(event: str, data: Dict[str, Any]) -> str:
    """把事件编码为标准 SSE 文本帧。"""
    return "event: {}\ndata: {}\n\n".format(event, json.dumps(data, ensure_ascii=False))


def _plugin_error(error: PluginUnavailableError) -> Dict[str, str]:
    """为流式和普通聊天提供相同的插件重试信息。"""
    return {"message": str(error), "pluginId": error.plugin_id, "pluginLabel": error.label}


async def _run_chat(session: Session, payload: ChatRequest, emit: Emit) -> str:
    """两种对话入口共用同一个按回合选择插件的流程。"""
    if payload.plugin_ids is None or session.harness.guardrails.check_input(payload.message):
        return await session.harness.chat(payload.message, emit)
    async with session.harness.selected_plugins(payload.plugin_ids):
        return await session.harness.chat(payload.message, emit)


async def _execute(runtime, session, payload, emit):
    """一次只执行一个回合，异常时丢弃未提交的内存修改。"""
    async with runtime.sessions.running(session):
        if runtime.sessions.sessions.get(session.id) is not session:
            raise HTTPException(status_code=409, detail="会话已失效，请刷新。")
        repository = runtime.sessions.repository
        start = len(session.harness.history)
        run_id = repository.start_run(session.id, session.harness.model.name, payload.message)

        async def record(event, data):
            """工具事件单独记录，使异常中断可追踪。"""
            if event == "trace":
                repository.record_step(run_id, data)
            await emit(event, data)

        try:
            answer = await _run_chat(session, payload, record)
            return await _finish_turn(runtime, session, payload.message, answer, run_id, start)
        except (Exception, asyncio.CancelledError) as exc:
            runtime.sessions.sessions.pop(session.id, None)
            repository.fail_run(run_id, isinstance(exc, asyncio.CancelledError), type(exc).__name__)
            raise


async def _finish_turn(
    runtime: ApplicationRuntime,
    session: Session,
    message: str,
    answer: str,
    run_id: int,
    start: int,
) -> Dict[str, Any]:
    """生成两种协议共用的回合结果，并将已完成的对话保存到仓储。"""
    state = session.harness.state()
    result = {
        "answer": answer,
        "runId": str(run_id),
        "sessionId": session.id,
        "model": session.harness.last_model,
        "durationMs": session.harness.last_duration_ms,
        "usageTokens": session.harness.last_tokens,
        "trace": state["trace"],
        "artifacts": html_artifacts(state["trace"]),
        "state": state,
    }
    with observe("session.save"):
        await runtime.sessions.save(session, message, run_id, start, answer)
    logger.info(
        "chat_finished session_id=%s answer_chars=%d duration_ms=%d",
        session.id,
        len(answer),
        result["durationMs"],
    )
    return result


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """等待回合结束再返回 JSON。无法交付给用户的新审批请求会立即拒绝。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session is None:
        raise HTTPException(status_code=409, detail="会话已删除，请刷新会话列表。")

    async def decline_approval(event: str, data: Dict[str, Any]) -> None:
        """普通 JSON 客户端无法在回合中审批，使用已有协调器立即拒绝。"""
        if event == "approval":
            await runtime.approvals.resolve(data["requestId"], allow=False)

    logger.info("chat_started session_id=%s mode=json input_chars=%d", session.id, len(payload.message))
    try:
        with trace_turn(runtime.langfuse, session.id, "json", runtime.settings.langfuse_capture_mode) as turn:
            turn.capture(input=payload.message)
            result = await _execute(runtime, session, payload, decline_approval)
            turn.capture(output=result["answer"])
            return result
    except PluginUnavailableError as exc:
        raise HTTPException(status_code=502, detail=_plugin_error(exc)) from exc
    except (PermissionError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, PermissionError) else "插件配置或模型响应无效。"
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        logger.error("chat_failed session_id=%s mode=json error=%s", session.id, type(exc).__name__)
        raise HTTPException(status_code=502, detail="对话执行失败，请查看后端日志。") from exc


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> StreamingResponse:
    """启动 Agent 对话，并实时返回 delta、trace、tool、approval 和 done 事件。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session is None:
        raise HTTPException(status_code=409, detail="会话已删除，请刷新会话列表。")
    queue: asyncio.Queue = asyncio.Queue()
    turn_completed = False

    async def emit(event: str, data: Dict[str, Any]) -> None:
        """把应用层事件放入当前请求专属队列。"""
        await queue.put((event, data))

    disconnected = False

    async def worker() -> None:
        """后台执行 Agent，并把最终状态或异常转成 SSE 事件。"""
        nonlocal turn_completed
        try:
            active = await runtime.sessions.get_for_chat(session.id)
            if active is None:
                await emit("error", {"message": "会话已删除，请刷新会话列表。"})
                return
            logger.info("chat_started session_id=%s input_chars=%d", session.id, len(payload.message))
            with trace_turn(
                runtime.langfuse, session.id, "sse", runtime.settings.langfuse_capture_mode
            ) as turn:
                turn.capture(input=payload.message)
                try:
                    result = await _execute(runtime, active, payload, emit)
                except asyncio.CancelledError:
                    if disconnected:
                        turn.outcome = "disconnected"
                    raise
                turn.capture(output=result["answer"])
                turn_completed = True
                await emit("done", result)
        except asyncio.CancelledError:
            logger.info("chat_cancelled session_id=%s", session.id)
            raise
        except PluginUnavailableError as exc:
            await emit("error", _plugin_error(exc))
        except Exception as exc:
            logger.error("chat_failed session_id=%s error=%s", session.id, type(exc).__name__)
            detail = str(exc) if isinstance(exc, PermissionError) else "对话执行失败，请检查模型或插件连接。"
            await emit("error", {"message": detail})
        finally:
            await queue.put(None)

    async def events() -> AsyncIterator[str]:
        """逐条读取队列并编码为浏览器可消费的 SSE 文本帧。"""
        nonlocal disconnected
        task = asyncio.create_task(worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                event, data = item
                yield _sse(event, data)
        finally:
            if not turn_completed and not task.done():
                disconnected = True
                task.cancel()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/approve")
async def approve(
    payload: ApprovalRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, bool]:
    """解除正在等待的人工审批 Future。"""
    ok = await runtime.approvals.resolve(payload.request_id, payload.allow, payload.trust)
    logger.info(
        "approval_resolved request_id=%s allow=%s trust=%s found=%s",
        payload.request_id,
        payload.allow,
        payload.trust,
        ok,
    )
    return {"ok": ok}


@router.post("/deny")
async def deny_tool(
    payload: ToolPermissionRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """演示宿主如何动态收紧或恢复工具权限。"""
    if payload.deny:
        runtime.guardrails.deny(payload.tool)
    else:
        runtime.guardrails.allow(payload.tool)
    logger.info("tool_permission_changed tool=%s denied=%s", payload.tool, payload.deny)
    return runtime.guardrails.snapshot()
