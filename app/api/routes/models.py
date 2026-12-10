"""
作者：AGI|林溪
时间：2026-12-09
描述：提供模型配置、连通测试和多档案管理接口。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends

from ...application.runtime import ApplicationRuntime
from ..dependencies import get_runtime
from ..schemas import ModelProfileRequest, ModelRequest, ModelTestRequest, ProfileIdRequest


router = APIRouter(prefix="/api/model", tags=["models"])


@router.get("")
async def get_model(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """返回脱敏后的当前模型配置。"""
    return runtime.models.state()


@router.post("")
async def update_model(
    payload: ModelRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """保存模型配置并热替换所有已有会话。"""
    values = payload.model_dump(by_alias=True, exclude_unset=True)
    await runtime.models.update(values)
    await runtime.refresh_model()
    return runtime.models.state()


@router.post("/test")
async def test_model(
    payload: ModelTestRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """使用一次性配置测试模型，不影响当前会话。"""
    values = payload.model_dump(by_alias=True, exclude_unset=True, exclude={"profile_id"})
    return await runtime.test_model(values, payload.profile_id)


@router.get("/profiles")
async def list_profiles(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """列出模型配置档案。"""
    return runtime.models.state()


@router.post("/profiles")
async def save_profile(
    payload: ModelProfileRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """新增或更新模型档案，可选择立即启用。"""
    values = payload.model_dump(by_alias=True, exclude_unset=True)
    profile = await runtime.models.save_profile(values)
    if payload.use:
        await runtime.refresh_model()
    return {"ok": True, "profile": profile, **runtime.models.state()}


@router.post("/profiles/activate")
async def activate_profile(
    payload: ProfileIdRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """启用指定模型档案并热替换已有会话。"""
    ok = await runtime.models.activate(payload.id)
    if ok:
        await runtime.refresh_model()
    return {"ok": ok, **runtime.models.state()}


@router.post("/profiles/delete")
async def delete_profile(
    payload: ProfileIdRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """删除指定模型档案。"""
    await runtime.models.delete(payload.id)
    return runtime.models.state()

