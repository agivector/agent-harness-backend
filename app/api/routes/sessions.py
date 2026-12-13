"""
作者：AGI|林溪
时间：2026-12-09
描述：提供会话列表、历史、状态、创建、删除和重置接口。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response

from ...application.artifacts import html_artifacts, html_artifact_versions
from ...application.runtime import ApplicationRuntime
from ...application.session_service import Session
from ...infrastructure.tools.builtin import Workspace
from ..dependencies import get_runtime
from ..schemas import SessionRenameRequest, SessionRequest


router = APIRouter(prefix="/api", tags=["sessions"])
PREVIEW_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline' data:; img-src data: blob:; font-src data:; "
        "media-src data: blob:; base-uri 'none'; form-action 'none'"
    ),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


async def _get_readable_session(runtime: ApplicationRuntime, session_id: Optional[str]) -> Session:
    """仅对省略会话编号的请求使用最近会话。"""
    session = await runtime.sessions.get_for_chat(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话已删除或不存在。")
    return session


@router.get("/sessions")
async def list_sessions(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """列出全部会话。"""
    return {"sessions": runtime.sessions.list()}


@router.post("/sessions")
async def create_session(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """创建一个完全隔离的新 Agent 会话。"""
    session = await runtime.sessions.create()
    await runtime.sessions.save()
    return {"session": session.meta()}


@router.post("/sessions/delete")
async def delete_session(
    payload: SessionRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """删除指定会话，并保证系统至少保留一个会话。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session and session.harness.lock.locked():
        raise HTTPException(status_code=409, detail="此会话正在生成，请先停止或等待完成。")
    ok = await runtime.sessions.delete(payload.session_id)
    await runtime.sessions.save()
    return {"ok": ok, "sessions": runtime.sessions.list()}


@router.post("/sessions/rename")
async def rename_session(
    payload: SessionRenameRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """保存指定会话的人工标题，不对缺失 ID 回退到最近会话。"""
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="请输入会话名称。")
    session = await runtime.sessions.rename(payload.session_id, title)
    if session is None:
        raise HTTPException(status_code=404, detail="会话已删除或不存在。")
    return {"session": session}


@router.post("/sessions/clear")
async def clear_sessions(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """批量清空会话并返回一个新的空会话，供页面直接切换。"""
    session = await runtime.sessions.clear_all()
    if session is None:
        raise HTTPException(status_code=409, detail="还有对话正在运行，请结束后再清空。")
    return {"session": session.meta()}


@router.get("/history")
async def history(
    session_id: Optional[str] = Query(default=None, alias="sessionId"),
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """读取页面恢复所需的最终用户和助手消息。"""
    session = await _get_readable_session(runtime, session_id)
    return {
        "sessionId": session.id,
        "history": [
            {
                "role": item.role,
                "content": item.content,
                "model": item.model,
                "durationMs": item.duration_ms,
                "usageTokens": item.usage_tokens,
                "trace": item.trace,
                "artifacts": html_artifacts(item.trace),
            }
            for item in session.harness.history
        ],
    }


@router.get("/sessions/{session_id}/html/{artifact_id}", response_class=HTMLResponse)
async def preview_html(
    session_id: str,
    artifact_id: str,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Response:
    """按会话和写入记录预览当时的 HTML，兼容只保存了路径的旧会话。"""
    session = await runtime.sessions.get_for_chat(session_id)
    if session:
        artifact = next(
            (
                (item, source)
                for message in reversed(session.harness.history)
                for item, source in html_artifact_versions(message.trace)
                if item["id"] == artifact_id
            ),
            None,
        )
        if artifact:
            item, source = artifact
            if source is not None:
                return HTMLResponse(source, headers=PREVIEW_HEADERS)
            try:
                path = Workspace(runtime.settings.workspace_root).resolve(item["path"])
                if path.suffix.lower() in {".html", ".htm"} and path.is_file():
                    return FileResponse(path, media_type="text/html; charset=utf-8", headers=PREVIEW_HEADERS)
            except (ValueError, OSError, RuntimeError):
                pass
    return HTMLResponse(
        '<meta charset="utf-8"><title>预览不可用</title><p>找不到这个 HTML 文件。请确认文件仍在工作区。</p>',
        status_code=404,
        headers=PREVIEW_HEADERS,
    )


@router.get("/state")
async def state(
    session_id: Optional[str] = Query(default=None, alias="sessionId"),
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """返回执行轨迹、上下文、工具、记忆和 MCP 等观测数据。"""
    session = await _get_readable_session(runtime, session_id)
    return {"sessionId": session.id, **session.harness.state()}


@router.post("/reset")
async def reset(
    payload: SessionRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """清空指定会话，同时收回“本会话信任全部工具”授权。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session is None or session.harness.lock.locked():
        raise HTTPException(status_code=409, detail="会话已删除或仍在生成。")
    session.harness.reset()
    await runtime.sessions.save()
    return {"ok": True, "sessionId": session.id}
