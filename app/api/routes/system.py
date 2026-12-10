"""
作者：AGI|林溪
时间：2026-12-09
描述：提供健康检查和基础服务信息接口。
"""

from typing import Dict

from fastapi import APIRouter


router = APIRouter(tags=["system"])


@router.get("/health")
async def health() -> Dict[str, str]:
    """供容器平台和负载均衡器判断进程是否存活。"""
    return {"status": "ok", "service": "agent-harness-backend"}

