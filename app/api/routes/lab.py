"""作者：AGI|林溪；时间：2026-12-20；描述：交互式隔离实验接口。"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from ...application.lab import experiment
from ..dependencies import get_runtime

router = APIRouter(prefix="/api/lab", tags=["lab"])


class Experiment(BaseModel):
    """用输入、轮次和计算器权限控制实际执行。"""

    model_config = ConfigDict(str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=500)
    turns: int = Field(default=1, ge=1, le=12)
    denyCalculator: bool = False


@router.post("")
async def run(payload: Experiment, runtime=Depends(get_runtime)):
    """独立运行，不向当前聊天写入任何内容。"""
    return await experiment(runtime.settings, payload.prompt, payload.turns, payload.denyCalculator)
