"""
作者：AGI|林溪
时间：2026-12-09
描述：FastAPI 依赖函数，从应用状态中取得 ApplicationRuntime。
"""

from fastapi import Request

from ..application.runtime import ApplicationRuntime


def get_runtime(request: Request) -> ApplicationRuntime:
    """返回在 lifespan 阶段创建的应用运行时。"""
    return request.app.state.runtime

