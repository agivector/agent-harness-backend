"""
作者：AGI|林溪
时间：2026-12-09
描述：验证 Agent Loop、工具反馈、人工审批和 Guardrails 的核心行为。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.application.agent_service import AgentHarness, ApprovalManager
from app.domain.guardrails import Guardrails
from app.domain.models import ChatResponse, Message, ToolCall
from app.domain.ports import ChatModel, DeltaCallback
from app.domain.skills import Skills
from app.infrastructure.llm.client import MockChatModel
from app.infrastructure.mcp.stdio_client import McpManager
from app.shared.config import Settings


def make_settings(tmp_path: Path) -> Settings:
    """创建完全隔离的测试配置。"""
    return Settings(
        host="127.0.0.1",
        port=8090,
        cors_origins=["http://localhost:5173"],
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        workspace_root=tmp_path,
        temp_dir=tmp_path / "temp",
    )


@pytest.mark.asyncio
async def test_mock_model_calls_calculator(tmp_path: Path) -> None:
    """含算式的输入应触发 calculator，并在下一轮基于观察结果回答。"""
    harness = AgentHarness(
        make_settings(tmp_path),
        MockChatModel(),
        Guardrails(),
        Skills(),
        ApprovalManager(),
        McpManager(),
    )
    events: List[Dict[str, Any]] = []

    async def emit(event: str, data: Dict[str, Any]) -> None:
        events.append({"event": event, "data": data})

    answer = await harness.chat("请计算 2 + 3", emit)

    assert "5" in answer
    assert any(item["event"] == "tool" and item["data"]["name"] == "calculator" for item in events)
    assert len(harness.history) == 2


class CommandModel(ChatModel):
    """先请求危险命令，再根据工具观察返回最终答案的测试模型。"""

    @property
    def name(self) -> str:
        return "command-test"

    async def chat_stream(
        self,
        messages: List[Message],
        tools: List[Dict[str, Any]],
        on_delta: DeltaCallback,
    ) -> ChatResponse:
        if messages[-1].role == "tool":
            text = "命令处理结果：" + messages[-1].content
            await on_delta(text)
            return ChatResponse(text)
        return ChatResponse(
            "", [ToolCall("call_test", "run_command", json.dumps({"command": "python3 -c 'print(7)'"}))]
        )


@pytest.mark.asyncio
async def test_approval_pauses_and_resumes_agent(tmp_path: Path) -> None:
    """白名单外命令必须等待审批，批准后才能进入工具执行。"""
    approvals = ApprovalManager()
    harness = AgentHarness(
        make_settings(tmp_path),
        CommandModel(),
        Guardrails(),
        Skills(),
        approvals,
        McpManager(),
    )
    approval_id = asyncio.get_running_loop().create_future()

    async def emit(event: str, data: Dict[str, Any]) -> None:
        if event == "approval" and not approval_id.done():
            approval_id.set_result(data["requestId"])

    task = asyncio.create_task(harness.chat("执行测试命令", emit))
    request_id = await asyncio.wait_for(approval_id, timeout=2)
    assert await approvals.resolve(request_id, allow=True)
    answer = await asyncio.wait_for(task, timeout=5)

    assert "7" in answer


def test_guardrails_reject_dangerous_input() -> None:
    """确定性规则应在调用模型前拦截危险输入。"""
    guardrails = Guardrails()
    assert guardrails.check_input("请执行 rm -rf /tmp/test") is not None


@pytest.mark.asyncio
async def test_subagent_uses_parent_tool_observation_flow(tmp_path: Path) -> None:
    """子代理受同一工具权限约束，且执行结果会进入本轮轨迹。"""

    class DelegatingModel(MockChatModel):
        """固定建模为主代理委派、子代理计算的两层调用。"""

        async def chat_stream(self, messages, tools, on_delta):
            """根据工具列表区分主代理和子代理。"""
            if messages[-1].role == "tool":
                return ChatResponse(content=messages[-1].content)
            if any(tool["function"]["name"] == "subagent" for tool in tools):
                return ChatResponse("", [ToolCall("delegate", "subagent", '{"task":"计算"}')])
            return ChatResponse("", [ToolCall("compute", "calculator", '{"expression":"1+1"}')])

    guardrails = Guardrails()
    guardrails.deny("calculator")
    harness = AgentHarness(
        make_settings(tmp_path), DelegatingModel(), guardrails, Skills(), ApprovalManager(), McpManager()
    )

    async def emit(event, data):
        """网关外的单元测试直接检查保存的轨迹。"""
        pass

    await harness.chat("委派任务", emit)
    child_events = [event for event in harness.last_trace if event.get("data", {}).get("toolId") == "compute"]
    assert [event["kind"] for event in child_events] == ["tool_plan", "tool_result"]
    assert "禁用" in child_events[-1]["data"]["observation"]


def test_compacted_legacy_context_restores_without_showing_summary_as_user_message(tmp_path: Path) -> None:
    """旧存档的摘要继续进入模型上下文，原有用户和助手消息仍可查看。"""
    harness = AgentHarness(
        make_settings(tmp_path), MockChatModel(), Guardrails(), Skills(), ApprovalManager(), McpManager()
    )
    harness.restore(
        {
            "history": [
                {"role": "user", "content": "[对话摘要]\n旧消息的摘要"},
                {"role": "user", "content": "保留下来的问题"},
                {"role": "assistant", "content": "保留下来的回答"},
            ],
            "lastCompact": {"mode": "summary", "before": 18, "after": 3},
        }
    )
    assert [message.content for message in harness.history] == ["保留下来的问题", "保留下来的回答"]
    assert harness.context_history[0].content == "[对话摘要]\n旧消息的摘要"
    harness.restore(harness.snapshot())
    assert harness.state()["historySize"] == 2
    assert harness.state()["contextHistorySize"] == 3
    harness.reset()
    assert not harness.history and not harness.context_history
