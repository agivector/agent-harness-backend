"""作者：AGI|林溪；时间：2026-12-20；描述：主循环在模型调用与工具调用之间建立可恢复边界。"""

import hashlib
import json
from dataclasses import asdict
from time import perf_counter

from ..domain.models import Message, ToolCall


def execution_identity(model, settings):
    """校验服务地址、推理参数和执行环境，检查点不保存连接凭据。"""
    config = getattr(model, "config", None)
    values = [
        model.name,
        getattr(config, "base_url", ""),
        getattr(config, "endpoint", ""),
        getattr(config, "reasoning_effort", ""),
        settings.command_executor,
        settings.sandbox_image if settings.command_executor == "docker" else "",
        str(settings.workspace_root),
    ]
    return hashlib.sha256(json.dumps(values).encode("utf-8")).hexdigest()


class Paused(Exception):
    """主动暂停，仅在检查点已经提交后触发。"""


class Checkpoint:
    """每次启动或继续只允许推进指定数量的主循环操作。"""

    def __init__(self, store, run_id, single, saved=None):
        """不持久化授权、客户端、环境变量或模型连接配置。"""
        self.store = store
        self.run_id = run_id
        self.single = single
        self.saved = saved
        self.started = perf_counter()
        self.elapsed = saved["duration"] if saved else 0

    def restore(self, harness, messages, model):
        """基于原始消息恢复工具关联，不使用截断后的工具展示文本。"""
        self.identity = execution_identity(model, harness.settings)
        data = self.saved
        if not data:
            return 1, []
        messages[:] = [
            Message(m["role"], m["content"], [ToolCall(**c) for c in m["calls"]], m["callId"])
            for m in data["messages"]
        ]
        harness.last_trace = data["trace"]
        harness.last_tokens = data["tokens"]
        harness.memory = data["memory"]
        harness.todos = data["todos"]
        return data["step"], [ToolCall(**c) for c in data["pending"]]

    def save(self, harness, messages, step, pending, *, initial=False):
        """单步调试在一次模型调用或一个完整工具返回后停下。"""
        pause = self.single and not initial
        data = {
            "identity": self.identity,
            "messages": [
                {
                    "role": m.role,
                    "content": m.content,
                    "calls": [asdict(c) for c in m.tool_calls],
                    "callId": m.tool_call_id,
                }
                for m in messages
            ],
            "step": step,
            "pending": [asdict(call) for call in pending],
            "trace": harness.last_trace,
            "tokens": harness.last_tokens,
            "memory": harness.memory,
            "todos": harness.todos,
            "duration": self.elapsed + round((perf_counter() - self.started) * 1000),
        }
        self.store.save_point(self.run_id, data, pending[0].name if pending else "模型调用", pause)
        if pause:
            raise Paused()

    def before_tool(self):
        """未确认结果的工具不可自动重试，包括含嵌套调用的子代理。"""
        self.store.invalidate(self.run_id)
