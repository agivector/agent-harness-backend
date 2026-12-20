"""
作者：AGI|林溪
时间：2026-12-09
描述：定义对话消息、工具调用和模型响应等核心领域对象，不依赖任何 Web 框架。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional


@dataclass
class ToolCall:
    """模型发起的一次结构化工具调用。"""

    id: str
    name: str
    arguments: str = "{}"


@dataclass(frozen=True)
class ToolResult:
    """模型读取观察文本，执行轨迹与观测系统共享独立的结果语义。"""

    text: str
    outcome: Literal["success", "failed", "step_limit", "blocked", "denied", "timeout"] = "success"

    @property
    def status(self) -> int:
        """沿用工具轨迹和 SQLite 的终态编号，审批未通过与执行失败分开。"""
        if self.outcome == "success":
            return 2
        if self.outcome in {"blocked", "denied", "timeout"}:
            return 4
        return 3


@dataclass
class Message:
    """Agent 内部统一使用的消息对象，可转换成 OpenAI 兼容协议格式。"""

    role: str
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    tool_call_id: Optional[str] = None
    model: Optional[str] = None
    duration_ms: Optional[int] = None
    usage_tokens: Optional[int] = None
    trace: Optional[List[Dict[str, Any]]] = None

    @classmethod
    def system(cls, content: str) -> "Message":
        """创建系统提示消息。"""
        return cls(role="system", content=content)

    @classmethod
    def user(cls, content: str) -> "Message":
        """创建用户消息。"""
        return cls(role="user", content=content)

    @classmethod
    def assistant(
        cls,
        content: str,
        tool_calls: Optional[List[ToolCall]] = None,
        model: Optional[str] = None,
    ) -> "Message":
        """创建助手消息，可同时携带结构化工具调用。"""
        return cls(role="assistant", content=content or "", tool_calls=tool_calls or [], model=model)

    @classmethod
    def tool(cls, tool_call_id: str, content: str) -> "Message":
        """创建与指定 tool_call 对应的工具观察消息。"""
        return cls(role="tool", content=content, tool_call_id=tool_call_id)

    def to_wire(self) -> Dict[str, Any]:
        """把领域消息转换为模型接口可以理解的字典。"""
        payload: Dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in self.tool_calls
            ]
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        return payload


@dataclass
class ChatResponse:
    """一次模型调用的完整结果，包含文本、工具调用和 Token 用量。"""

    content: str
    tool_calls: List[ToolCall] = field(default_factory=list)
    total_tokens: int = -1
    input_tokens: int = -1
    output_tokens: int = -1

    @property
    def has_tool_calls(self) -> bool:
        """判断模型响应是否要求宿主执行工具。"""
        return bool(self.tool_calls)
