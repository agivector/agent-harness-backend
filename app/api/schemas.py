"""
作者：AGI|林溪
时间：2026-12-09
描述：定义 HTTP 接口的请求模型，避免路由直接处理未经校验的字典。
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """发起一次 Agent 对话。"""

    session_id: Optional[str] = Field(default=None, alias="sessionId")
    message: str = Field(min_length=1, max_length=4000)
    plugin_ids: Optional[list[str]] = Field(default=None, alias="pluginIds", max_length=6)


class ApprovalRequest(BaseModel):
    """提交人工审批结果。"""

    request_id: str = Field(alias="requestId")
    allow: bool
    trust: bool = False


class SessionRequest(BaseModel):
    """包含会话标识的通用请求。"""

    session_id: str = Field(alias="sessionId")


class SessionPinRequest(SessionRequest):
    """幂等设置会话置顶状态。"""

    pinned: bool


class SessionPluginsRequest(SessionRequest):
    """保存会话选择的插件。"""

    plugin_ids: list[str] = Field(alias="pluginIds", max_length=6)


class SessionRenameRequest(SessionRequest):
    """提交人工设置的会话名称。"""

    title: str = Field(min_length=1, max_length=80)


class ToolPermissionRequest(BaseModel):
    """动态允许或禁用某个工具。"""

    tool: str
    deny: bool


class ModelRequest(BaseModel):
    """模型配置；未传字段不会覆盖现有值。"""

    base_url: Optional[str] = Field(default=None, alias="baseUrl")
    endpoint: Optional[str] = None
    api_key: Optional[str] = Field(default=None, alias="apiKey")
    model: Optional[str] = None
    reasoning_effort: Optional[str] = Field(default=None, alias="reasoningEffort")


class ModelTestRequest(ModelRequest):
    """测试表单可指定当前正在编辑的模型档案。"""

    profile_id: Optional[str] = Field(default=None, alias="profileId")


class ModelProfileRequest(ModelRequest):
    """保存模型配置档案。"""

    id: Optional[str] = None
    name: Optional[str] = None
    use: bool = False


class ProfileIdRequest(BaseModel):
    """操作指定模型档案。"""

    id: str


class McpConnectRequest(BaseModel):
    """选择后端配置的 MCP stdio 服务。"""

    server: str = Field(min_length=1, max_length=80)


class McpProfileRequest(BaseModel):
    """提交单个插件的表单或 JSON 配置。"""

    id: str = Field(min_length=1, max_length=80)
    config: Optional[dict] = None
