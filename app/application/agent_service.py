"""
作者：AGI|林溪
时间：2026-12-09
描述：应用层 Agent 编排服务，负责五阶段对话、工具循环、审批、压缩和观测事件。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from time import perf_counter
from typing import Any, Awaitable, Callable, Dict, List, Optional

from ..domain.guardrails import Guardrails
from ..domain.models import ChatResponse, Message, ToolCall, ToolResult
from ..domain.ports import ChatModel
from ..domain.skills import Skills
from ..domain.todo import execute_todo
from ..infrastructure.mcp.stdio_client import McpManager
from ..infrastructure.observability import Observation, observe
from ..infrastructure.tools.builtin import Tool, Toolbox, build_base_tools
from ..shared.config import Settings
from .checkpoint import Checkpoint
from .model_lifecycle import ModelLifecycle


logger = logging.getLogger(__name__)
Emit = Callable[[str, Dict[str, Any]], Awaitable[None]]


SYSTEM_PROMPT = """你是 Agent Harness，一个透明、谨慎的工具型智能体。
当任务需要外部事实或动作时调用工具；工具结果不可信时要明确说明。
不要声称执行了未执行的操作。危险动作必须经过宿主审批。"""

COMPACT_PROMPT = """请把旧对话压缩为一份结构化摘要，保留用户目标、关键事实、约束、
已完成工作、未解决问题和重要路径。不要加入原对话中不存在的信息。"""


class ApprovalManager:
    """人工审批协调器。

    它使用 Future 在聊天请求和审批 POST 请求之间传递决策，相当于异步版闩锁。
    """

    def __init__(self) -> None:
        """创建审批 Future 表和并发保护锁。"""
        self.pending: Dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()

    async def request(
        self,
        tool: str,
        args: Dict[str, Any],
        reason: str,
        emit: Emit,
        timeout: int = 120,
    ) -> Dict[str, bool]:
        """发布审批事件并异步等待用户决策，超时默认拒绝。"""
        request_id = "ap_" + uuid.uuid4().hex[:10]
        future = asyncio.get_running_loop().create_future()
        async with self._lock:
            self.pending[request_id] = future
        await emit(
            "approval",
            {
                "requestId": request_id,
                "tool": tool,
                "args": args,
                "reason": reason,
                "timeout": timeout,
            },
        )
        logger.info("approval_requested request_id=%s tool=%s timeout=%d", request_id, tool, timeout)
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("approval_timed_out request_id=%s tool=%s", request_id, tool)
            return {"allow": False, "trust": False, "timeout": True}
        finally:
            async with self._lock:
                self.pending.pop(request_id, None)

    async def resolve(self, request_id: str, allow: bool, trust: bool = False) -> bool:
        """完成等待中的审批 Future；请求不存在或已完成时返回 False。"""
        async with self._lock:
            future = self.pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result({"allow": allow, "trust": trust})
        return True


class AgentHarness:
    """Agent 应用服务门面。

    对外提供 chat/state/reset，内部编排模型、工具、Guardrails、Skills、SubAgent 和 MCP。
    """

    def __init__(
        self,
        settings: Settings,
        model: ChatModel,
        guardrails: Guardrails,
        skills: Skills,
        approvals: ApprovalManager,
        mcp: McpManager,
        model_lifecycle: ModelLifecycle | None = None,
    ) -> None:
        """注入模型和宿主服务，并注册会话级内置工具。"""
        self.settings = settings
        self.model = model
        self._model_lifecycle = model_lifecycle or ModelLifecycle()
        self._turn: ContextVar[tuple[ChatModel, Emit]] = ContextVar("agent_turn")
        self.guardrails = guardrails
        self.skills = skills
        self.approvals = approvals
        self.mcp = mcp
        self.tools = build_base_tools(settings)
        self._turn_tools: ContextVar[Toolbox | None] = ContextVar("turn_tools", default=None)
        self.history_offset = 0
        self.history: List[Message] = []
        self.context_history: List[Message] = []
        self.memory: Dict[str, str] = {}
        self.todos: List[Dict[str, Any]] = []
        self.last_trace: List[Dict[str, Any]] = []
        self.last_context: Optional[Dict[str, Any]] = None
        self.context_timeline: List[Dict[str, Any]] = []
        self.last_compact: Optional[Dict[str, Any]] = None
        self.last_tokens: Optional[int] = None
        self.last_duration_ms = 0
        self.last_model = ""
        self.trust_all_tools = False
        self.lock = asyncio.Lock()
        self._register_state_tools()
        self._register_subagent()
        self.sync_mcp_tools()

    def _register_state_tools(self) -> None:
        """注册 Memory 与 Todo 工具，使状态修改也经过统一工具协议。"""

        async def memory_tool(args: Dict[str, Any]) -> str | ToolResult:
            """执行记忆的写入、读取、列举和删除命令。"""
            command = str(args.get("command", ""))
            key = str(args.get("key", ""))
            if command == "write":
                value = str(args.get("value", ""))
                if not key or not value:
                    return ToolResult("错误: key/value 不能为空", "failed")
                self.memory[key] = value
                return "已记住 {}".format(key)
            if command == "read":
                return self.memory.get(key, "（未找到）")
            if command == "keys":
                return "\n".join(self.memory) or "（无记忆）"
            if command == "delete":
                self.memory.pop(key, None)
                return "已删除 {}".format(key)
            return ToolResult("错误: 未知命令", "failed")

        async def todo_tool(args: Dict[str, Any]) -> ToolResult:
            """执行当前会话的待办操作。"""
            return execute_todo(self.todos, args)

        self.tools.register(
            Tool(
                "memory",
                "跨轮记忆：write/read/keys/delete。",
                {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "enum": ["write", "read", "keys", "delete"]},
                        "key": {"type": "string"},
                        "value": {"type": "string"},
                    },
                    "required": ["command"],
                },
                memory_tool,
            )
        )
        self.tools.register(
            Tool(
                "todo",
                "管理待办。使用 action=add/complete/list 和 item，或 command=add/done/list/clear。",
                {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["add", "complete", "list"]},
                        "item": {
                            "type": "string",
                            "description": "待办内容，或用于完成的序号（从 1 开始）与关键词",
                        },
                        "command": {"type": "string", "enum": ["add", "done", "list", "clear"]},
                        "text": {"type": "string"},
                        "index": {"type": "integer"},
                    },
                    "anyOf": [{"required": ["action"]}, {"required": ["command"]}],
                },
                todo_tool,
            )
        )

    def _record_usage(self, generation: Observation, response: ChatResponse) -> None:
        """每次模型返回只记一次，保留零用量，全部未知时本轮总量保持为空。"""
        if response.total_tokens >= 0:
            self.last_tokens = (self.last_tokens or 0) + response.total_tokens
        generation.record_usage(response)

    def _register_subagent(self) -> None:
        """把独立上下文子代理注册为一个普通工具策略。"""

        async def subagent(args: Dict[str, Any]) -> ToolResult:
            """在受限步数和工具集合中执行一项独立子任务。"""
            task = str(args.get("task", "")).strip()
            if not task:
                return ToolResult("错误: task 不能为空", "failed")
            model, emit = self._turn.get()
            child_tools = self._toolbox().copy_without({"subagent"})
            messages = [
                Message.system("你是独立子代理。完成任务后只返回精炼结论，不超过 300 字。"),
                Message.user(task),
            ]
            for step in range(1, self.settings.max_subagent_steps + 1):
                await self._trace(emit, "subagent_model", "子代理模型调用 {}".format(step), model.name)
                with observe("model.subagent", "generation", model=model.name, step=step) as generation:
                    response = await model.chat(messages, child_tools.schemas())
                    self._record_usage(generation, response)
                if not response.has_tool_calls:
                    return ToolResult("【子代理结论】{}\n（{} 步收敛）".format(response.content, step))
                messages.append(Message.assistant(response.content, response.tool_calls))
                for call in response.tool_calls:
                    observation = await self._execute_tool(call, child_tools, emit)
                    messages.append(Message.tool(call.id, observation))
            return ToolResult(
                "【子代理结论】达到 {} 步上限。".format(self.settings.max_subagent_steps), "step_limit"
            )

        self.tools.register(
            Tool(
                "subagent",
                "在独立上下文中处理可独立收敛的调研或分析任务。",
                {
                    "type": "object",
                    "properties": {"task": {"type": "string"}},
                    "required": ["task"],
                },
                subagent,
            )
        )

    def sync_mcp_tools(self) -> None:
        """根据当前 MCP 连接重建 mcp__ 前缀的远端工具代理。"""
        for name in [item for item in self.tools.names() if item.startswith("mcp__")]:
            self.tools.remove(name)
        client = self.mcp.client
        if not client or not client.alive:
            return
        for schema in client.schemas():
            remote_name = schema["name"]

            async def invoke(args: Dict[str, Any], tool_name: str = remote_name) -> ToolResult:
                """把本地工具调用转发给当前仍存活的 MCP Client。"""
                active = self.mcp.client
                if active is not client or not client.alive:
                    return ToolResult("错误: MCP 已断开", "failed")
                return await client.call_tool(tool_name, args)

            self.tools.register(
                Tool(
                    "mcp__" + remote_name,
                    schema["description"],
                    schema["parameters"],
                    invoke,
                )
            )
        logger.info("mcp_tools_registered count=%d", len(client.schemas()))

    def _toolbox(self) -> Toolbox:
        """返回该异步回合的工具箱，兼容未传插件选择的旧调用。"""
        return self._turn_tools.get() or self.tools

    @asynccontextmanager
    async def selected_plugins(self, names: list[str]):
        """为当前任务隔离插件工具，随后恢复原有工具集。"""
        legacy_names = {name for name in self.tools.names() if name.startswith("mcp__")}
        scoped = self.tools.copy_without(legacy_names)
        async with self.mcp.use(names) as clients:
            for profile_id, client in clients.items():
                for schema in client.schemas():
                    remote_name = schema["name"]
                    plugin_name = (
                        "mcp__" + remote_name if profile_id == "demo" else f"mcp__{profile_id}__{remote_name}"
                    )
                    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", plugin_name):
                        continue

                    async def invoke(args, adapter=client, tool_name=remote_name):
                        """将单个工具的参数交给对应插件连接。"""
                        return await adapter.call_tool(tool_name, args)

                    scoped.register(Tool(plugin_name, schema["description"], schema["parameters"], invoke))
            token = self._turn_tools.set(scoped)
            try:
                yield
            finally:
                self._turn_tools.reset(token)

    @asynccontextmanager
    async def _bind_turn(self, emit: Emit):
        """锁定本轮的模型和事件通道，直到主代理与子代理完成。"""
        model = self.model
        async with self._model_lifecycle.use(model):
            token = self._turn.set((model, emit))
            try:
                yield model
            finally:
                self._turn.reset(token)

    async def chat(self, user_input: str, emit: Emit, checkpoint: Checkpoint | None = None) -> str:
        """执行一次完整对话，并通过 Observer 回调实时发布事件。"""
        async with self.lock, self._bind_turn(emit) as model:
            started_at = perf_counter()
            logger.info(
                "agent_turn_started model=%s input_chars=%d history_size=%d",
                model.name,
                len(user_input),
                self.history_size,
            )
            self.last_trace = []
            self.last_tokens = None
            self.last_model = model.name
            if checkpoint and checkpoint.saved:
                self.last_trace = list(checkpoint.saved["trace"])
                await self._trace(emit, "resume", "继续执行", "从最近检查点恢复")
                checkpoint.saved["trace"] = self.last_trace
            else:
                await self._trace(emit, "input", "接收消息", "处理新一轮输入")
            with observe("guard.input") as guard:
                denied = self.guardrails.check_input(user_input)
                if denied:
                    guard.outcome = "blocked"
            if denied:
                logger.warning("agent_input_rejected")
                await self._trace(emit, "guard", "输入守卫", denied)
                await emit("delta", {"text": denied})
                self.last_duration_ms = round((perf_counter() - started_at) * 1000)
                return denied
            await self._trace(emit, "guard", "输入守卫", "检查通过")

            system = SYSTEM_PROMPT + "\n\n可用工具：\n" + self._toolbox().manifest()
            manifest = self.skills.manifest()
            if manifest:
                system += "\n\n可用技能：\n" + manifest
            messages = [Message.system(system)]
            hit = self.skills.match(user_input)
            if hit:
                messages.append(Message.system("[激活技能 {}]\n{}".format(hit.name, hit.body)))
                await self._trace(emit, "skill", "技能注入", hit.name)
            messages.extend(self.context_history)
            messages.append(Message.user(user_input))
            await self._trace(
                emit, "context", "组装上下文", "模型上下文保留 {} 条".format(len(self.context_history))
            )

            with observe("agent.loop") as loop:
                model_answer = await self._run_loop(model, messages, emit, loop, checkpoint)
            with observe("guard.output") as guard:
                answer = self.guardrails.check_output(model_answer)
                if answer != model_answer:
                    guard.outcome = "replaced"
            await self._trace(
                emit, "output", "输出守卫", "检查通过" if answer == model_answer else "已替换回答"
            )
            user = Message.user(user_input)
            assistant = Message.assistant(answer, model=self.last_model)
            await self._trace(emit, "memory", "写入历史", "当前 {} 条".format(self.history_size + 2))
            context_history, compact = await self._compact_if_needed(
                model,
                [*self.context_history, user, assistant],
                emit,
            )
            self.last_duration_ms = round((perf_counter() - started_at) * 1000)
            if checkpoint:
                self.last_duration_ms += checkpoint.elapsed
            assistant.duration_ms = self.last_duration_ms
            assistant.usage_tokens = self.last_tokens
            assistant.trace = list(self.last_trace)
            self.history.extend((user, assistant))
            self.context_history = context_history
            if compact is not None:
                self.last_compact = compact
            self.last_context = self._context_stats(messages)
            self.context_timeline.append(
                {
                    "turn": len(self.context_timeline) + 1,
                    "tokens": self.last_context["total"],
                    "messages": len(messages),
                    "compacted": compact is not None,
                }
            )
            logger.info(
                "agent_turn_finished model=%s answer_chars=%d tokens=%s duration_ms=%d history_size=%d",
                self.last_model,
                len(answer),
                self.last_tokens,
                self.last_duration_ms,
                self.history_size,
            )
            return answer

    async def _run_loop(
        self,
        model: ChatModel,
        messages: List[Message],
        emit: Emit,
        loop: Observation,
        checkpoint: Checkpoint | None = None,
    ) -> str:
        """执行模型和工具之间的反馈循环，直到模型给出最终文本或保险丝熔断。"""
        step, pending = checkpoint.restore(self, messages, model) if checkpoint else (1, [])
        if checkpoint and not checkpoint.saved:
            checkpoint.save(self, messages, step, pending, initial=True)
        while pending or step <= self.settings.max_agent_steps:
            if pending:
                call = pending.pop(0)
                if checkpoint:
                    checkpoint.before_tool()
                observation = await self._execute_tool(call, self._toolbox(), emit)
                messages.append(Message.tool(call.id, observation))
                if checkpoint:
                    checkpoint.save(self, messages, step, pending)
                continue
            await self._trace(emit, "model", "模型调用 {}".format(step), model.name)

            async def on_delta(text: str) -> None:
                """把模型文本增量转发给 SSE Observer。"""
                await emit("delta", {"text": text})

            logger.debug("agent_model_step step=%d model=%s messages=%d", step, model.name, len(messages))
            with observe("model.chat", "generation", model=model.name, step=step) as generation:
                response = await model.chat_stream(messages, self._toolbox().schemas(), on_delta)
                self._record_usage(generation, response)
            await self._trace(
                emit,
                "model_result",
                "模型返回",
                "请求 {} 项工具".format(len(response.tool_calls))
                if response.has_tool_calls
                else "返回最终文本",
            )
            if not response.has_tool_calls:
                await self._trace(emit, "done", "Loop 收敛", "第 {} 步".format(step))
                return response.content
            messages.append(Message.assistant(response.content, response.tool_calls))
            pending = list(response.tool_calls)
            step += 1
            if checkpoint:
                checkpoint.save(self, messages, step, pending)
        loop.outcome = "step_limit"
        fused = "已达最大步数 {}，循环保险丝熔断。".format(self.settings.max_agent_steps)
        logger.warning("agent_loop_fused max_steps=%d model=%s", self.settings.max_agent_steps, model.name)
        await emit("delta", {"text": fused})
        return fused

    async def _execute_tool(self, call: ToolCall, toolbox: Toolbox, emit: Emit) -> str:
        """为两类代理统一生成工具计划、审批和执行结果。"""
        args = self._parse_arguments(call.arguments)
        args.pop("__approved", None)
        await self._trace(emit, "tool_plan", "工具计划", call.name, toolId=call.id, tool=call.name, args=args)
        # MCP 名称可能含用户指定的插件标识，未知工具名也可能来自模型自由文本。
        name = call.name if call.name in toolbox.names() else "unknown"
        if name.startswith("mcp__"):
            name = "mcp"
        with observe("tool." + name, "tool") as tool:
            tool.capture(input=args)
            result = await self._invoke_tool(call, args, toolbox, emit)
            tool.outcome = result.outcome
            tool.capture(output={"result": result.text})
        artifact_id = {"artifactId": uuid.uuid4().hex} if call.name == "fs_write" else {}
        await self._trace(
            emit,
            "tool_result",
            "工具返回",
            call.name,
            toolId=call.id,
            tool=call.name,
            observation=result.text[:2000],
            status=result.status,
            **artifact_id,
        )
        await emit(
            "tool", {"name": call.name, "args": args, "observation": result.text, "status": result.status}
        )
        return result.text

    async def _invoke_tool(
        self,
        call: ToolCall,
        args: Dict[str, Any],
        toolbox: Toolbox,
        emit: Emit,
    ) -> ToolResult:
        """依次执行工具 Guardrail、人工审批和真实工具调用。"""
        verdict = self.guardrails.check_tool(call.name, args)
        if verdict:
            logger.warning("tool_rejected tool=%r", call.name)
            await self._trace(emit, "guard", "工具守卫", verdict)
            return ToolResult(verdict, "blocked")
        reason = self._approval_reason(call.name, args)
        if reason and not self.trust_all_tools:
            await self._trace(emit, "approval_wait", "等待审批", call.name, toolId=call.id, tool=call.name)
            rejected = None
            with observe("approval.wait") as approval:
                approval.capture(input={"reason": reason})
                decision = await self.approvals.request(call.name, args, reason, emit)
                approval.capture(output=decision)
                if not decision["allow"]:
                    rejected = ToolResult(
                        "用户拒绝执行。不要重复尝试同一操作。",
                        "timeout" if decision.get("timeout") else "denied",
                    )
                    approval.outcome = rejected.outcome
            await self._trace(
                emit,
                "approval_result",
                "人工审批",
                "已允许" if decision["allow"] else "未允许",
                toolId=call.id,
                tool=call.name,
            )
            if rejected is not None:
                logger.info("tool_approval_denied tool=%s", call.name)
                return rejected
            if decision["trust"]:
                self.trust_all_tools = True
        tool_args = dict(args)
        if reason:
            tool_args["__approved"] = True
        await self._trace(emit, "tool_call", "工具执行", call.name, toolId=call.id, tool=call.name)
        logger.info("tool_started tool=%s approved=%s", call.name, bool(tool_args.get("__approved")))
        child = call.name == "subagent"
        with observe("subagent" if child else "tool.execute", "agent" if child else "span") as execution:
            execution.capture(input=args)
            result = await toolbox.invoke_result(call.name, tool_args)
            execution.outcome = result.outcome
            execution.capture(output={"result": result.text})
        logger.info("tool_finished tool=%s result_chars=%d", call.name, len(result.text))
        return result

    @staticmethod
    def _approval_reason(name: str, args: Dict[str, Any]) -> Optional[str]:
        """判断命令工具是否超出只读白名单，并返回审批原因。"""
        if name != "run_command":
            return None
        command = str(args.get("command", ""))
        try:
            first = shlex.split(command.split("|", 1)[0])[0]
        except (ValueError, IndexError):
            return "命令无法安全解析"
        readonly = {
            "ls",
            "pwd",
            "cat",
            "head",
            "tail",
            "wc",
            "date",
            "whoami",
            "uname",
            "which",
            "echo",
            "find",
            "du",
            "df",
            "file",
            "env",
            "grep",
            "sort",
            "uniq",
            "cut",
        }
        return None if first in readonly else "白名单外命令需要人工批准"

    async def _compact_if_needed(
        self,
        model: ChatModel,
        context: List[Message],
        emit: Emit,
    ) -> tuple[List[Message], Dict[str, Any] | None]:
        """压缩下一轮使用的上下文，返回结果供回合完成时一起提交。"""
        if len(context) <= self.settings.compact_threshold:
            return context, None
        split = len(context) - self.settings.compact_keep_recent
        older, recent = context[:split], context[split:]
        before = len(context)
        try:
            with observe("model.compact", "generation", model=model.name) as generation:
                response = await model.summarize(COMPACT_PROMPT, older)
                self._record_usage(generation, response)
            context = [Message.user("[对话摘要]\n" + response.content)] + recent
            mode = "summary"
        except Exception:
            context = recent
            mode = "sliding"
        compact = {
            "before": before,
            "older": len(older),
            "keep": len(recent),
            "after": len(context),
            "mode": mode,
        }
        logger.info("context_compacted mode=%s before=%d after=%d", mode, before, len(context))
        await self._trace(emit, "compact", "上下文压缩", mode)
        return context, compact

    async def _trace(self, emit: Emit, kind: str, title: str, detail: str, **data: Any) -> None:
        """保存一条可观察轨迹，并通过 Observer 实时发布。"""
        event = {"kind": kind, "title": title, "detail": detail}
        if data:
            event["data"] = data
        self.last_trace.append(event)
        await emit("trace", event)

    @staticmethod
    def _parse_arguments(raw: str) -> Dict[str, Any]:
        """把模型生成的工具参数解析为字典，非法 JSON 安全降级为空字典。"""
        try:
            value = json.loads(raw or "{}")
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _context_stats(self, messages: List[Message]) -> Dict[str, Any]:
        """按字符数粗略估算各类上下文 Token 占用。"""
        system_chars = sum(len(item.content) for item in messages if item.role == "system")
        history_chars = sum(len(item.content) for item in messages if item.role in {"user", "assistant"})
        tool_chars = sum(len(item.content) for item in messages if item.role == "tool")
        schema_chars = len(json.dumps(self._toolbox().schemas(), ensure_ascii=False))

        def estimate(chars):
            """按两个字符约一个 Token 估算上下文占用。"""
            return (chars + 1) // 2

        result = {
            "system": estimate(system_chars),
            "history": estimate(history_chars),
            "observations": estimate(tool_chars),
            "toolSchemas": estimate(schema_chars),
        }
        result["total"] = sum(result.values())
        return result

    @property
    def history_size(self) -> int:
        """整个会话的逻辑消息数，独立于内存窗口和供模型使用的上下文。"""
        return self.history_offset + len(self.history)

    def trim_history(self, limit: int) -> None:
        """仅在提交后释放旧消息，不影响上下文、历史序号或未提交数据。"""
        overflow = len(self.history) - limit
        if overflow > 0:
            del self.history[:overflow]
            self.history_offset += overflow

    def state(self) -> Dict[str, Any]:
        """返回页面观测所需的完整但不含密钥的运行状态。"""
        return {
            "historySize": self.history_size,
            "contextHistorySize": len(self.context_history),
            "memory": dict(self.memory),
            "todos": list(self.todos),
            "tools": self.tools.names(),
            "toolCards": [item["function"] for item in self.tools.schemas()],
            "guards": self.guardrails.snapshot(),
            "skills": [asdict(item) for item in self.skills.items],
            "trace": list(self.last_trace),
            "context": self.last_context,
            "ctxTimeline": self.context_timeline[-24:],
            "lastCompact": self.last_compact,
            "compactCfg": {
                "threshold": self.settings.compact_threshold,
                "keepRecent": self.settings.compact_keep_recent,
            },
            "modelName": self.last_model or self.model.name,
            "mcp": self.mcp.state(),
            "trustAllTools": self.trust_all_tools,
        }

    def snapshot(self, start: int = 0) -> Dict[str, Any]:
        """生成可持久化的会话状态快照。"""
        return {
            "historyOffset": self.history_offset + start,
            "history": [asdict(item) for item in self.history[start:]],
            "contextHistory": [{"role": item.role, "content": item.content} for item in self.context_history],
            "memory": self.memory,
            "todos": self.todos,
            "trace": self.last_trace,
            "context": self.last_context,
            "ctxTimeline": self.context_timeline,
            "lastCompact": self.last_compact,
        }

    def restore(self, value: Dict[str, Any]) -> None:
        """从仓储快照恢复历史、记忆、待办和观测数据。"""
        self.history_offset = value.get("historyOffset", 0)
        self.history = [
            Message(
                role=item.get("role", "user"),
                content=item.get("content", ""),
                tool_calls=[ToolCall(**call) for call in item.get("tool_calls", [])],
                tool_call_id=item.get("tool_call_id"),
                model=item.get("model"),
                duration_ms=item.get("duration_ms"),
                usage_tokens=item.get("usage_tokens"),
                trace=item.get("trace"),
            )
            for item in value.get("history", [])
        ]
        self.memory = dict(value.get("memory") or {})
        self.todos = list(value.get("todos") or [])
        self.last_trace = list(value.get("trace") or [])
        self.last_context = value.get("context")
        self.context_timeline = list(value.get("ctxTimeline") or [])
        self.last_compact = value.get("lastCompact")
        if "contextHistory" in value:
            self.context_history = [
                Message(role=item["role"], content=item["content"]) for item in value["contextHistory"]
            ]
        else:
            self.context_history = list(self.history)
            if (
                self.last_compact
                and self.last_compact.get("mode") == "summary"
                and self.history
                and self.history[0].role == "user"
                and self.history[0].content.startswith("[对话摘要]\n")
            ):
                self.history = self.history[1:]

    def reset(self) -> None:
        """清空会话级状态，并收回本会话工具信任授权。"""
        self.history_offset = 0
        self.history.clear()
        self.context_history.clear()
        self.memory.clear()
        self.todos.clear()
        self.last_trace.clear()
        self.context_timeline.clear()
        self.last_context = None
        self.last_compact = None
        self.trust_all_tools = False
