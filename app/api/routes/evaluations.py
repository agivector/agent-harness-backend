"""作者：AGI|林溪；时间：2026-12-20；描述：评测运行、模型对比及历史报告接口。"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from ..dependencies import get_runtime

router = APIRouter(prefix="/api/evaluations", tags=["evaluations"])


class Case(BaseModel):
    """一条可复用的目标文本和可选工具断言。"""

    model_config = ConfigDict(str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=2000)
    expected: str = Field(min_length=1, max_length=500)
    tool: Literal["", "calculator", "get_time"] = ""


class Batch(BaseModel):
    """限制每批的样本数及模型数量。"""

    cases: list[Case] = Field(min_length=1, max_length=20)
    models: list[str] = Field(min_length=1, max_length=4)


@router.post("")
async def evaluate(payload: Batch, runtime=Depends(get_runtime)):
    """同一数据集批量评测并返回持久化报告。"""
    try:
        return await runtime.evaluations.run([case.model_dump() for case in payload.cases], payload.models)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("")
def recent(runtime=Depends(get_runtime)):
    """获取最近三十份报告摘要。"""
    return runtime.evaluations.reports.recent()


@router.get("/{key}")
def read(key: int = Path(ge=1, le=9223372036854775807), runtime=Depends(get_runtime)):
    """按报告编号查看评分，不重复推理。"""
    report = runtime.evaluations.reports.get(key)
    if not report:
        raise HTTPException(404, "评测报告不存在。")
    return report
