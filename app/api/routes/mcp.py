"""
作者：AGI|林溪
时间：2026-12-09
描述：提供 MCP Server 连接、状态查询和断开接口。
"""

from __future__ import annotations

import logging
import hmac
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request

from ...application.runtime import ApplicationRuntime
from ..dependencies import get_runtime
from ..schemas import McpConnectRequest, McpProfileRequest


router = APIRouter(prefix="/api/mcp", tags=["mcp"])
logger = logging.getLogger(__name__)


def _check_editor(request: Request, runtime: ApplicationRuntime) -> None:
    """本机开发可直接编辑，部署时以配置的管理令牌验证操作。"""
    token = runtime.settings.mcp_admin_token
    supplied = request.headers.get("X-MCP-Admin-Token", "")
    if token:
        if not hmac.compare_digest(token.encode(), supplied.encode()):
            raise HTTPException(status_code=403, detail="插件管理令牌无效。")
    elif not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="请在后端配置 MCP_ADMIN_TOKEN。")


@router.get("/catalog")
async def list_plugins(runtime: ApplicationRuntime = Depends(get_runtime)) -> dict:
    """返回输入框可选择的插件和管理模式。"""
    return {"plugins": runtime.mcp.catalog(), "requiresToken": bool(runtime.settings.mcp_admin_token)}


@router.get("/profiles")
async def edit_plugins(request: Request, runtime: ApplicationRuntime = Depends(get_runtime)) -> dict:
    """读取可编辑配置，隐藏已保存的凭据值。"""
    _check_editor(request, runtime)
    return {"plugins": runtime.mcp.catalog(editor=True)}


@router.post("/profiles")
async def save_plugin(payload: McpProfileRequest, request: Request,
                      runtime: ApplicationRuntime = Depends(get_runtime)) -> dict:
    """保存插件配置并返回脱敏后的管理列表。"""
    _check_editor(request, runtime)
    try:
        if payload.config is None:
            raise ValueError("缺少插件配置。")
        await runtime.mcp.save(payload.id, payload.config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"plugins": runtime.mcp.catalog(editor=True)}


@router.post("/profiles/test")
async def test_plugin(payload: McpProfileRequest, request: Request,
                      runtime: ApplicationRuntime = Depends(get_runtime)) -> dict:
    """测试保存前后的配置，返回发现的工具名称。"""
    _check_editor(request, runtime)
    try:
        return {"tools": await runtime.mcp.test(payload.id, payload.config)}
    except (ValueError, PermissionError) as exc:
        message = str(exc) if isinstance(exc, PermissionError) else "请检查配置字段和远端 MCP 协议。"
        raise HTTPException(status_code=400, detail=message) from exc
    except Exception as exc:
        logger.warning("mcp_profile_test_failed error=%s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="连接失败，请检查地址、凭据与服务状态。") from exc


@router.delete("/profiles/{profile_id}")
async def delete_plugin(profile_id: str, request: Request,
                        runtime: ApplicationRuntime = Depends(get_runtime)) -> dict:
    """删除网页管理的插件配置。"""
    _check_editor(request, runtime)
    try:
        await runtime.mcp.delete(profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"plugins": runtime.mcp.catalog(editor=True)}


@router.get("")
async def mcp_state(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """返回当前 MCP 连接和工具清单。"""
    return runtime.mcp.state()


@router.post("/reload")
async def reload_mcp_profiles(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """重新读取配置文件并返回可选服务。配置错误时保留原列表。"""
    try:
        await runtime.mcp.reload_profiles()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail="后端无法读取 MCP 配置文件。") from exc
    return runtime.mcp.state()


@router.post("")
async def connect_mcp(
    payload: McpConnectRequest,
    runtime: ApplicationRuntime = Depends(get_runtime),
) -> Dict[str, Any]:
    """连接已配置的 stdio 服务并把发现的工具同步到各会话。"""
    try:
        await runtime.mcp.connect(payload.server)
        await runtime.sync_mcp_tools()
        return runtime.mcp.state()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="此 MCP 服务未配置。") from exc
    except Exception as exc:
        logger.warning("mcp_connect_failed server=%s error=%s", payload.server, type(exc).__name__)
        raise HTTPException(status_code=502, detail="MCP 连接失败。请检查后端配置和服务协议。") from exc


@router.post("/disconnect")
async def disconnect_mcp(runtime: ApplicationRuntime = Depends(get_runtime)) -> Dict[str, Any]:
    """关闭 MCP 子进程并移除所有桥接工具。"""
    await runtime.mcp.disconnect()
    await runtime.sync_mcp_tools()
    return runtime.mcp.state()

