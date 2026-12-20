"""作者：AGI|林溪；时间：2026-12-20；描述：用独立 Mock 会话复现实验，返回实际轨迹和上下文变化。"""

from ..infrastructure.llm.client import MockChatModel
from .evaluations import collect, tool_results, trial


async def experiment(settings, prompt, turns, deny_calculator):
    """重复输入时保留本次实验的上下文，实验结束后整组释放。"""
    harness = trial(settings, MockChatModel())
    if deny_calculator:
        harness.guardrails.deny("calculator")
    history = []
    for index in range(turns):
        answer = await harness.chat(prompt, collect)
        compact = harness.last_compact if any(e["kind"] == "compact" for e in harness.last_trace) else None
        history.append(
            dict(
                turn=index + 1,
                answer=answer,
                steps=harness.last_trace,
                tools=tool_results(harness),
                messages=len(harness.context_history),
                compact=compact,
                tokens=harness.last_tokens,
                summary=harness.context_history[0].content
                if compact and compact["mode"] == "summary"
                else "",
            )
        )
    return {"turns": history}
