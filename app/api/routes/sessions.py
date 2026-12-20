"""
作者：AGI|林溪
时间：2026-12-09
描述：提供会话列表、历史、状态、创建、删除和重置接口。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, Response

from ...application.artifacts import html_artifacts, html_artifact_versions
from ...application.runtime import ApplicationRuntime
from ...application.session_service import Session
from ...domain.repositories import HISTORY_WINDOW
from ...infrastructure.tools.builtin import Workspace
from ...infrastructure.tools.files import inspect_file
from ..dependencies import get_runtime
from ..schemas import SessionPinRequest, SessionPluginsRequest, SessionRenameRequest, SessionRequest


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
async def list_sessions(
    limit: int = Query(30, ge=1, le=500),
    offset: int = Query(0, ge=0, le=9223372036854775807),
    q: str = Query("", max_length=80),
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """按置顶和创建顺序列出标题匹配的会话，不额外执行全表计数。"""
    items = await asyncio.to_thread(runtime.sessions.list, limit + 1, offset, q.strip())
    return {"sessions": items[:limit], "hasMore": len(items) > limit}


@router.get("/sessions/{session_id}")
async def session_meta(session_id: str, runtime: ApplicationRuntime = Depends(get_runtime)):
    """按编号确认页外会话是否存在，不加载其聊天记录。"""
    rows = await asyncio.to_thread(runtime.sessions.repository.list_sessions, sid=session_id)
    if not rows:
        raise HTTPException(status_code=404, detail="会话已删除或不存在。")
    return {"session": rows[0]}


@router.post("/sessions/pin")
async def pin_session(payload: SessionPinRequest, runtime: ApplicationRuntime = Depends(get_runtime)):
    """置顶及取消置顶均可重复提交。"""
    if not await runtime.sessions.pin(payload.session_id, payload.pinned):
        raise HTTPException(status_code=404, detail="会话已删除或不存在。")
    return {"ok": True}


@router.post("/sessions/plugins")
async def save_plugins(payload: SessionPluginsRequest, runtime: ApplicationRuntime = Depends(get_runtime)):
    """按会话保存插件选择，不改变插件权限。"""
    session = await _get_readable_session(runtime, payload.session_id)
    try:
        runtime.sessions.repository.set_plugins(session.id, payload.plugin_ids)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    return {"ok": True}


@router.post("/sessions")
async def create_session(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """创建一个完全隔离的新 Agent 会话。"""
    session = await runtime.sessions.create()
    return {"session": session.meta()}


@router.post("/sessions/delete")
async def delete_session(
    payload: SessionRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """删除指定会话，并保证系统至少保留一个会话。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session and session.busy():
        raise HTTPException(status_code=409, detail="此会话正在生成，请先停止或等待完成。")
    ok = await runtime.sessions.delete(payload.session_id)
    return {"ok": ok, "sessions": await asyncio.to_thread(runtime.sessions.list, 30)}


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
    limit: int = Query(HISTORY_WINDOW, ge=1, le=200),
    before: Optional[int] = Query(None, ge=0, le=9223372036854775807),
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """按消息序号向前翻页。新回合追加在末尾，不会移动历史游标。"""
    repository = runtime.sessions.repository
    sid = session_id if session_id is not None else await asyncio.to_thread(repository.latest_id)
    page = await asyncio.to_thread(repository.history_page, sid, limit, before)
    if page is None:
        raise HTTPException(status_code=404, detail="会话已删除或不存在。")
    rows, cursor = page
    return {
        "sessionId": sid,
        "nextBefore": cursor,
        "history": [
            {
                "seq": row["seq"],
                "role": row["role"],
                "content": row["content"],
                "model": row["model"],
                "durationMs": row["duration_ms"],
                "usageTokens": row["usage_tokens"],
                "trace": row["trace"],
                "artifacts": html_artifacts(row["trace"]),
            }
            for row in rows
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

        def find_version():
            """从数据库定位历史版本，避免在事件循环内扫描长会话。"""
            traces = runtime.sessions.repository.artifact_traces(session_id, artifact_id)
            return next(
                (
                    (item, source)
                    for trace in traces
                    for item, source in html_artifact_versions(trace)
                    if item["id"] == artifact_id
                ),
                None,
            )

        artifact = await asyncio.to_thread(find_version)
        if artifact:
            item, source = artifact
            if source is not None:
                return HTMLResponse(source, headers=PREVIEW_HEADERS)
            try:
                path = Workspace(session.harness.settings.workspace_root).resolve(item["path"])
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
    return {
        "sessionId": session.id,
        "pluginIds": runtime.sessions.repository.plugins(session.id),
        **session.harness.state(),
    }


@router.post("/reset")
async def reset(
    payload: SessionRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """清空指定会话，同时收回“本会话信任全部工具”授权。"""
    session = await runtime.sessions.get_for_chat(payload.session_id)
    if session is None or session.busy():
        raise HTTPException(status_code=409, detail="会话已删除或仍在生成。")
    session.update_time = runtime.sessions.repository.reset(session.id)
    session.harness.reset()
    return {"ok": True, "sessionId": session.id}


@router.get("/sessions/{session_id}/files")
async def files(
    session_id: str,
    path: str = Query("", max_length=2048),
    download: bool = False,
    runtime: ApplicationRuntime = Depends(get_runtime),
):
    """按会话列目录、预览文本或以附件形式下载，不解析文件中的 HTML。"""
    session = await _get_readable_session(runtime, session_id)
    settings = session.harness.settings
    try:
        data = await asyncio.to_thread(inspect_file, settings.workspace_root, path, download)
    except OverflowError as exc:
        raise HTTPException(413, "下载上限为 16 MiB。") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "文件不存在或不允许读取。") from exc
    if download:
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                **PREVIEW_HEADERS,
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(Path(path).name),
            },
        )
    return {**data, "executor": settings.command_executor}
