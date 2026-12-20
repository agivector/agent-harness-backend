"""
作者：AGI|林溪
时间：2026-12-09
描述：实现内置工具策略和工具注册表，使用 Strategy 模式统一扩展 Agent 能力。
"""

from __future__ import annotations

import ast
import asyncio
import datetime as dt
import json
import operator
import re
import shlex
from tempfile import TemporaryDirectory
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

import httpx

from ...domain.models import ToolResult
from ...shared.config import Settings
from .sandbox import run_segment


ToolHandler = Callable[[Dict[str, Any]], Awaitable[str | ToolResult]]


@dataclass
class Tool:
    """一个可注册工具策略：元数据描述能力，handler 承担具体执行。"""

    name: str
    description: str
    parameters: Dict[str, Any]
    handler: ToolHandler

    def schema(self) -> Dict[str, Any]:
        """转换为 OpenAI Function Calling 工具结构。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class Toolbox:
    """工具注册表。

    Agent Loop 只依赖 Toolbox，不需要知道每个工具的具体实现，符合开闭原则。
    """

    def __init__(self) -> None:
        """创建空工具注册表。"""
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        """按名称注册或替换一个工具策略。"""
        self._tools[tool.name] = tool

    def remove(self, name: str) -> None:
        """移除指定工具；不存在时保持幂等。"""
        self._tools.pop(name, None)

    def names(self) -> List[str]:
        """返回当前工具名称列表。"""
        return list(self._tools)

    def schemas(self) -> List[Dict[str, Any]]:
        """返回发送给模型的全部工具 Schema。"""
        return [tool.schema() for tool in self._tools.values()]

    def manifest(self) -> str:
        """生成适合注入系统提示词的工具摘要。"""
        return "\n".join("- {}: {}".format(tool.name, tool.description) for tool in self._tools.values())

    async def invoke(self, name: str, args: Dict[str, Any]) -> str:
        """兼容只读取观察文本的直接调用方。"""
        return (await self.invoke_result(name, args)).text

    async def invoke_result(self, name: str, args: Dict[str, Any]) -> ToolResult:
        """统一包装普通文本和异常，显式结果保留调用方给出的状态。"""
        tool = self._tools.get(name)
        if not tool:
            return ToolResult("错误: 未知工具 {}".format(name), "failed")
        try:
            result = await tool.handler(args)
            return result if isinstance(result, ToolResult) else ToolResult(result)
        except Exception as exc:
            return ToolResult("工具执行失败: {}".format(exc), "failed")

    def copy_without(self, excluded: Iterable[str]) -> "Toolbox":
        """复制注册表，同时排除不允许交给子代理的工具。"""
        result = Toolbox()
        blocked = set(excluded)
        for tool in self._tools.values():
            if tool.name not in blocked:
                result.register(tool)
        return result


class Workspace:
    """文件工具的工作区沙箱，阻止路径逃逸到指定根目录之外。"""

    def __init__(self, root: Path) -> None:
        """记录规范化后的工作区根路径。"""
        self.root = root.resolve()

    def resolve(self, value: str) -> Path:
        """解析用户路径并验证结果仍位于工作区内。"""
        path = Path((value or ".").strip().strip("\"'"))
        resolved = path.expanduser().resolve() if path.is_absolute() else (self.root / path).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("路径超出工作区: {}".format(value)) from exc
        return resolved


def _clip(value: str, limit: int = 4000) -> str:
    """截断过长工具输出，避免无界占用模型上下文。"""
    return value if len(value) <= limit else value[:limit] + "\n…(已截断)"


def _json_schema(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    """生成重复使用的对象型 JSON Schema。"""
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _safe_calculate(expression: str) -> float:
    """只允许数字和基础运算符的 AST 计算，禁止执行任意代码。"""
    operators = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.truediv,
        ast.Mod: operator.mod,
        ast.Pow: operator.pow,
        ast.USub: operator.neg,
        ast.UAdd: operator.pos,
    }

    def visit(node: ast.AST) -> float:
        """递归计算白名单 AST 节点。"""
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in operators:
            return operators[type(node.op)](visit(node.left), visit(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in operators:
            return operators[type(node.op)](visit(node.operand))
        raise ValueError("表达式包含不允许的内容")

    return visit(ast.parse(expression, mode="eval"))


def build_base_tools(settings: Settings) -> Toolbox:
    """Factory 方法：创建一组会话级内置工具。"""
    tools = Toolbox()
    workspace = Workspace(settings.workspace_root)

    async def get_time(_: Dict[str, Any]) -> str:
        """返回带时区的当前本地时间。"""
        return dt.datetime.now().astimezone().isoformat(timespec="seconds")

    async def calculate(args: Dict[str, Any]) -> str:
        """安全计算数学表达式并格式化结果。"""
        value = _safe_calculate(str(args.get("expression", "")))
        return str(int(value)) if value.is_integer() else str(value)

    async def fs_read(args: Dict[str, Any]) -> str:
        """按行读取工作区文件，可指定偏移和最大行数。"""
        path = workspace.resolve(str(args.get("path", "")))
        offset = max(0, int(args.get("offset", 0)))
        limit = min(max(1, int(args.get("limit", 200))), 1000)
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        lines = text.splitlines()
        return _clip(
            "\n".join(
                "{}: {}".format(i + 1, line) for i, line in enumerate(lines[offset : offset + limit], offset)
            )
        )

    async def fs_write(args: Dict[str, Any]) -> str:
        """写入工作区文件，并按需创建父目录。"""
        path = workspace.resolve(str(args.get("path", "")))
        content = str(args.get("content", ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_text, content, encoding="utf-8")
        return "已写入 {}（{} 字符）".format(path.relative_to(workspace.root), len(content))

    async def fs_edit(args: Dict[str, Any]) -> str | ToolResult:
        """仅在 old 唯一出现时执行确定性文本替换。"""
        path = workspace.resolve(str(args.get("path", "")))
        old, new = str(args.get("old", "")), str(args.get("new", ""))
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        if not old or old not in text:
            return ToolResult("错误: 未找到待替换文本", "failed")
        if text.count(old) != 1:
            return ToolResult("错误: 待替换文本出现多次，请提供更精确内容", "failed")
        await asyncio.to_thread(path.write_text, text.replace(old, new, 1), encoding="utf-8")
        return "已更新 {}".format(path.relative_to(workspace.root))

    async def fs_glob(args: Dict[str, Any]) -> str:
        """按 Glob 模式列出工作区内的文件路径。"""
        pattern = str(args.get("pattern", "**/*"))
        matches = []
        for path in workspace.root.glob(pattern):
            if any(
                part.startswith(".") or part in {"node_modules", "target", "dist", "build"}
                for part in path.parts
            ):
                continue
            matches.append(str(path.relative_to(workspace.root)))
            if len(matches) >= 200:
                break
        return _clip("\n".join(sorted(matches)) or "（无匹配）")

    async def fs_grep(args: Dict[str, Any]) -> str:
        """在工作区文件中执行正则文本检索。"""
        query = str(args.get("query", ""))
        file_pattern = str(args.get("glob", "**/*"))
        regex = re.compile(query, re.IGNORECASE if args.get("ignoreCase") else 0)
        results: List[str] = []
        for path in workspace.root.glob(file_pattern):
            if (
                not path.resolve().is_relative_to(workspace.root)
                or not path.is_file()
                or path.stat().st_size > 2_000_000
            ):
                continue
            if any(
                part.startswith(".") or part in {"node_modules", "target", "dist", "build"}
                for part in path.parts
            ):
                continue
            try:
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if regex.search(line):
                        results.append(
                            "{}:{}:{}".format(path.relative_to(workspace.root), number, line.strip())
                        )
                        if len(results) >= 200:
                            return _clip("\n".join(results))
            except (UnicodeDecodeError, OSError):
                continue
        return _clip("\n".join(results) or "（无匹配）")

    async def web_fetch(args: Dict[str, Any]) -> str | ToolResult:
        """抓取 HTTP 文本内容，并限制响应长度。"""
        url = str(args.get("url", ""))
        if not url.startswith(("http://", "https://")):
            return ToolResult("错误: 仅支持 http/https URL", "failed")
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            response = await client.get(url, headers={"User-Agent": "AgentHarness/0.1"})
            response.raise_for_status()
            return _clip(response.text, 8000)

    async def get_weather(args: Dict[str, Any]) -> str:
        """查询指定城市的实时天气并整理关键字段。"""
        city = str(args.get("city", "广州")).strip() or "广州"
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get("https://wttr.in/{}".format(city), params={"format": "j1"})
            response.raise_for_status()
            data = response.json()
        current = (data.get("current_condition") or [{}])[0]
        return json.dumps(
            {
                "city": city,
                "temperatureC": current.get("temp_C"),
                "feelsLikeC": current.get("FeelsLikeC"),
                "humidity": current.get("humidity"),
                "description": ((current.get("weatherDesc") or [{}])[0]).get("value"),
            },
            ensure_ascii=False,
        )

    async def run_command(args: Dict[str, Any]) -> ToolResult:
        """在工作区执行命令，并应用超时、审批和输出截断。"""
        command = str(args.get("command", "")).strip()
        approved = bool(args.pop("__approved", False))
        timeout = min(max(int(args.get("timeout", 10)), 1), 120)
        if not command:
            return ToolResult("错误: 命令为空", "failed")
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
        segments = [shlex.split(segment.strip()) for segment in command.split("|") if segment.strip()]
        if not segments:
            return ToolResult("错误: 命令为空", "failed")
        if not approved and any(not segment or segment[0] not in readonly for segment in segments):
            return ToolResult("错误: 白名单外命令未获批准", "blocked")

        async def execute(temp_dir: str) -> ToolResult:
            """依次执行管道分段，并把上一段输出传给下一段。"""
            input_bytes: Optional[bytes] = None
            output = b""
            for argv in segments:
                output, code = await run_segment(settings, workspace.root, argv, temp_dir, input_bytes)
                input_bytes = output
                if code:
                    return ToolResult(
                        _clip(output.decode("utf-8", errors="replace") or f"命令失败，退出码 {code}"),
                        "failed",
                    )
            text = _clip(output.decode("utf-8", errors="replace") or "（无输出）", 4000)
            return ToolResult(text, "success")

        try:
            settings.temp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(dir=settings.temp_dir, prefix="command-") as temp_dir:
                return await asyncio.wait_for(execute(temp_dir), timeout=timeout)
        except asyncio.TimeoutError:
            return ToolResult("错误: 命令超时（{}s）".format(timeout), "failed")

    tools.register(Tool("get_time", "获取当前本地时间。", _json_schema({}), get_time))
    tools.register(
        Tool(
            "calculator",
            "安全计算数学表达式。",
            _json_schema({"expression": {"type": "string", "description": "数学表达式"}}, ["expression"]),
            calculate,
        )
    )
    tools.register(
        Tool(
            "get_weather",
            "查询指定城市天气。",
            _json_schema({"city": {"type": "string"}}, ["city"]),
            get_weather,
        )
    )
    tools.register(
        Tool(
            "web_fetch",
            "读取 HTTP/HTTPS 网页文本。",
            _json_schema({"url": {"type": "string"}}, ["url"]),
            web_fetch,
        )
    )
    tools.register(
        Tool(
            "fs_read",
            "读取工作区内的 UTF-8 文本文件。",
            _json_schema(
                {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
                ["path"],
            ),
            fs_read,
        )
    )
    tools.register(
        Tool(
            "fs_write",
            "写入工作区内的 UTF-8 文本文件。",
            _json_schema({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
            fs_write,
        )
    )
    tools.register(
        Tool(
            "fs_edit",
            "精确替换工作区文件中的唯一文本。",
            _json_schema(
                {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
                ["path", "old", "new"],
            ),
            fs_edit,
        )
    )
    tools.register(
        Tool(
            "fs_glob",
            "按 glob 模式列出工作区文件。",
            _json_schema({"pattern": {"type": "string"}}, ["pattern"]),
            fs_glob,
        )
    )
    tools.register(
        Tool(
            "fs_grep",
            "在工作区文本文件中搜索正则表达式。",
            _json_schema(
                {"query": {"type": "string"}, "glob": {"type": "string"}, "ignoreCase": {"type": "boolean"}},
                ["query"],
            ),
            fs_grep,
        )
    )
    tools.register(
        Tool(
            "run_command",
            "在工作区执行命令；只读白名单直接执行，其余需要人工批准。",
            _json_schema({"command": {"type": "string"}, "timeout": {"type": "integer"}}, ["command"]),
            run_command,
        )
    )
    return tools
