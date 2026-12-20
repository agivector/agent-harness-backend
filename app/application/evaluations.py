"""作者：AGI|林溪；时间：2026-12-20；描述：隔离的样本执行、可复现评分与同集模型对比。"""

import asyncio
from dataclasses import replace
from time import perf_counter

from ..domain.guardrails import Guardrails
from ..domain.skills import Skills
from ..infrastructure.llm.client import ModelConfig, create_model
from ..infrastructure.mcp.stdio_client import McpManager
from .agent_service import AgentHarness, ApprovalManager
from .model_lifecycle import ModelLifecycle


class TrialGuard(Guardrails):
    """模型即使请求未公开的工具，也不能发起审批或触发外部副作用。"""

    allowed = {"calculator", "get_time"}

    def check_tool(self, name, args):
        """在正常工具策略之前检查实验工具范围。"""
        if name not in self.allowed:
            return "实验环境未开放该工具。"
        return super().check_tool(name, args)


def trial(settings, model):
    """为每条样本创建独立历史、权限和工具集，不注入用户技能或插件。"""
    harness = AgentHarness(
        replace(settings, max_agent_steps=6),
        model,
        TrialGuard(settings.max_input_length),
        Skills(),
        ApprovalManager(),
        McpManager(),
    )
    harness.tools = harness.tools.copy_without(set(harness.tools.names()) - TrialGuard.allowed)
    return harness


async def collect(event, data):
    """离线执行复用内存轨迹，无需发送 SSE 增量。"""


def tool_results(harness):
    """只统计真正返回的结果，计划调用不参与评分。"""
    return [
        {"name": e["data"]["tool"], "status": e["data"]["status"]}
        for e in harness.last_trace
        if e["kind"] == "tool_result"
    ]


async def evaluate_case(settings, model, case):
    """答案包含目标文本且指定工具至少成功一次，才判为通过。"""
    harness = trial(settings, model)
    started = perf_counter()
    answer, error = "", ""
    try:
        answer = await asyncio.wait_for(harness.chat(case["prompt"], collect), timeout=90)
    except Exception as exc:
        error = type(exc).__name__
    calls = tool_results(harness)
    matched = case["expected"] in answer
    tool_ok = not case["tool"] or {"name": case["tool"], "status": 2} in calls
    return dict(
        answer=answer,
        error=error,
        passed=not error and matched and tool_ok,
        matched=matched,
        toolOk=tool_ok,
        tools=calls,
        tokens=harness.last_tokens,
        durationMs=round((perf_counter() - started) * 1000),
    )


class Evaluations:
    """按批次冻结配置，不激活档案，不改变当前聊天模型。"""

    def __init__(self, settings, models, reports):
        """注入宿主策略、模型目录和报告仓储。"""
        self.settings = settings
        self.models = models
        self.reports = reports

    async def run(self, cases, ids):
        """先校验全部配置，再逐模型执行并独立释放客户端。"""
        if len(set(ids)) != len(ids):
            raise ValueError("请勿重复选择同一模型。")
        configs = {}
        for key in ids:
            config = (
                ModelConfig()
                if key == "mock"
                else self.models.probe_config(None if key == "current" else key)
            )
            if not config or not config.model or config.mock and config.model != "mock":
                raise ValueError("模型档案不存在或配置不完整，请检查配置。")
            configs[key] = replace(config)
        results = []
        for key, config in configs.items():
            model = create_model(config)
            try:
                items = [await evaluate_case(self.settings, model, case) for case in cases]
            finally:
                await ModelLifecycle().retire(model)
            known = [item["tokens"] for item in items if item["tokens"] is not None]
            results.append(
                dict(
                    profile=key,
                    model=config.model,
                    mock=config.mock,
                    items=items,
                    passed=sum(item["passed"] for item in items),
                    tokens=sum(known) if known else None,
                    known=len(known),
                    averageMs=round(sum(item["durationMs"] for item in items) / len(items)),
                )
            )
        report = dict(cases=cases, results=results)
        report["id"] = self.reports.save(report)
        return report
