"""作者：AGI|林溪；时间：2026-12-20；描述：任务列表、只读回放、后台执行与单步调试接口。"""

import asyncio
from typing import Annotated

from fastapi import Path, APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from ..dependencies import get_runtime

router = APIRouter(prefix="/api/runs", tags=["runs"])


RunId = Annotated[int, Path(ge=1, le=9223372036854775807)]


class Advance(BaseModel):
    """单步模式每次推进一次模型调用或一个工具。"""

    single: bool = False


class Launch(Advance):
    """在独立会话提交任务。"""

    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=4000)


@router.get("")
async def list_runs(
    before: int | None = Query(None, ge=1, le=9223372036854775807), runtime=Depends(get_runtime)
):
    """按执行编号逆序翻页。"""
    rows = await asyncio.to_thread(runtime.jobs.store.runs, before=before)
    for row in rows:
        row["waiting"] = int(row["id"]) in runtime.jobs.approvals
    return {"runs": rows[:30], "hasMore": len(rows) > 30}


@router.post("", status_code=202)
async def start(payload: Launch, runtime=Depends(get_runtime)):
    """启动后台执行，不要求页面持续连接。"""
    return {"id": await runtime.jobs.start(payload.message, payload.single)}


@router.get("/{run_id}")
async def detail(run_id: RunId, runtime=Depends(get_runtime)):
    """只读查询不会触发任何模型或工具调用。"""
    data = runtime.jobs.detail(run_id)
    if data is None:
        raise HTTPException(404, "执行记录不存在。")
    return data


@router.post("/{run_id}/resume", status_code=202)
async def resume(run_id: RunId, payload: Advance, runtime=Depends(get_runtime)):
    """从最新安全边界推进一次或持续到终态。"""
    try:
        await runtime.jobs.resume(run_id, payload.single)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"id": str(run_id)}


@router.post("/{run_id}/cancel")
async def cancel(run_id: RunId, runtime=Depends(get_runtime)):
    """停止仍在本进程执行的后台任务。"""
    if not await runtime.jobs.cancel(run_id):
        raise HTTPException(409, "当前任务未在后台运行。")
    return {"ok": True}
