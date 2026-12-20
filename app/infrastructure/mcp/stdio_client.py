"""
作者：AGI|林溪
时间：2026-12-09
描述：实现 MCP stdio JSON-RPC 适配器，把远端工具桥接为本地 Tool 策略。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import urlsplit

from ...domain.models import ToolResult
from ...shared.config import tool_environment
from ..observability import observe
from .http_client import HttpMcpClient
from .profiles import McpProfile, load_profiles, parse_profile
from ..persistence.database import Database

logger = logging.getLogger(__name__)
PROTOCOL_VERSION = "2024-11-05"


class PluginUnavailableError(RuntimeError):
    """标识本轮连接失败或已被移除的 MCP 插件。"""

    def __init__(self, plugin_id: str, label: str, message: str) -> None:
        """保存可安全呈现给用户的插件标识和失败信息。"""
        super().__init__(message)
        self.plugin_id = plugin_id
        self.label = label


class McpClient:
    """单个 MCP Server 的异步客户端适配器。"""

    def __init__(self, name: str, process: asyncio.subprocess.Process) -> None:
        """保存子进程和 JSON-RPC 请求序号。"""
        self.name = name
        self.process = process
        self._next_id = 1
        self._lock = asyncio.Lock()
        self.remote_tools: List[Dict[str, Any]] = []

    @classmethod
    async def connect(cls, name: str, profile: McpProfile) -> "McpClient":
        """启动 MCP 子进程并完成 initialize、initialized、tools/list 握手。"""
        if not profile.argv:
            raise ValueError("MCP 命令不能为空")
        env = tool_environment()
        env.pop("MODEL_API_KEY", None)
        process = await asyncio.create_subprocess_exec(
            *profile.argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={**env, **profile.env},
        )
        client = cls(name, process)
        try:
            async with asyncio.timeout(12):
                initialized = await client.request(
                    "initialize",
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "Agent Harness", "version": "0.1.0"},
                    },
                )
                if not initialized or initialized.get("protocolVersion") != PROTOCOL_VERSION:
                    raise ValueError("MCP 服务未接受当前协议版本")
                await client.notify("notifications/initialized", {})
                listed = await client.request("tools/list", {})
                if not isinstance(listed, dict) or not isinstance(listed.get("tools"), list):
                    raise ValueError("MCP 服务未返回有效的工具清单")
                client.remote_tools = [
                    item
                    for item in listed["tools"]
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
                ]
        except BaseException:
            await client.close()
            raise
        logger.info("mcp_connected name=%s pid=%s tools=%d", name, process.pid, len(client.remote_tools))
        return client

    @property
    def alive(self) -> bool:
        """判断 MCP 子进程是否仍在运行。"""
        return self.process.returncode is None

    def schemas(self) -> List[Dict[str, Any]]:
        """把 MCP inputSchema 转换为本地 Tool 使用的参数结构。"""
        result = []
        for item in self.remote_tools:
            result.append(
                {
                    "name": str(item.get("name", "")),
                    "description": str(item.get("description", "")),
                    "parameters": item.get("inputSchema") or {"type": "object", "properties": {}},
                }
            )
        return result

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> ToolResult:
        """调用远端 MCP 工具，并合并文本类型结果。"""
        logger.info("mcp_tool_started tool=%s", name)
        result = await self.request("tools/call", {"name": name, "arguments": arguments})
        if result is None:
            return ToolResult("错误: MCP 服务器无响应", "failed")
        parts = []
        for item in result.get("content", []):
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        text = "\n".join(parts) or "(空结果)"
        logger.info(
            "mcp_tool_finished tool=%s result_chars=%d error=%s", name, len(text), bool(result.get("isError"))
        )
        return ToolResult("[MCP 错误] " + text, "failed") if result.get("isError") else ToolResult(text)

    async def request(
        self, method: str, params: Dict[str, Any], timeout: float = 30.0
    ) -> Optional[Dict[str, Any]]:
        """发送一个 JSON-RPC 请求，并等待相同 id 的响应。"""
        async with self._lock, asyncio.timeout(timeout):
            request_id = self._next_id
            self._next_id += 1
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params,
                }
            )
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    return None
                try:
                    payload = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict) or payload.get("id") != request_id:
                    continue
                if payload.get("error") is not None:
                    return {
                        "content": [{"type": "text", "text": str(payload["error"])}],
                        "isError": True,
                    }
                result = payload.get("result")
                return result if isinstance(result, dict) else {}

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        """发送不需要响应的 JSON-RPC Notification。"""
        async with self._lock:
            await self._write({"jsonrpc": "2.0", "method": method, "params": params})

    async def _write(self, payload: Dict[str, Any]) -> None:
        """把一条 JSON-RPC 消息写入子进程标准输入。"""
        if self.process.stdin is None:
            raise RuntimeError("MCP stdin 已关闭")
        self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    async def close(self) -> None:
        """优雅终止子进程，超时后强制结束。"""
        if self.process.returncode is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                await self.process.wait()
        logger.info("mcp_client_closed name=%s", self.name)


class McpManager:
    """应用级 MCP 门面，同一时间管理一个外部 MCP Server。"""

    def __init__(
        self,
        configured_command: str = "",
        profile_path: Optional[Path] = None,
        allowed_http_urls: tuple[str, ...] = (),
        database: Database | None = None,
    ) -> None:
        """注册演示服务，外部服务由部署者配置文件提供。"""
        self.client: McpClient | HttpMcpClient | None = None
        self._active_id = ""
        self._active_profile: Optional[McpProfile] = None
        self._lock = asyncio.Lock()
        self._profile_path = profile_path
        self._database = database
        self._allowed_http_urls = frozenset(allowed_http_urls)
        self._defaults = {
            "demo": McpProfile("回显示例", [sys.executable, "-m", "app.infrastructure.mcp.demo_server"]),
        }
        if configured_command.strip():
            self._defaults["configured"] = McpProfile("环境变量服务", shlex.split(configured_command))
        self._operator = self._defaults.copy()
        self._managed: dict[str, McpProfile] = {}
        self._connection_status: dict[str, tuple[McpProfile, str]] = {}

    def _catalog(self) -> dict[str, McpProfile]:
        """合并后台预配和网页维护的插件，保留部署者配置的优先级。"""
        return {**self._managed, **self._operator}

    async def reload_profiles(self) -> None:
        """读取并校验完整配置，全部有效时才替换可选服务列表。"""
        if self._profile_path is None:
            return
        async with self._lock:
            profiles = await asyncio.to_thread(load_profiles, self._profile_path)
            managed = await asyncio.to_thread(self._database.servers, profiles, self._defaults)
            self._operator = {**self._defaults, **profiles}
            self._managed = managed
        logger.info("mcp_profiles_loaded count=%d", len(profiles))

    def _check_target(self, profile: McpProfile) -> None:
        """仅连接部署者放行的端点或本机程序。"""
        if profile.url:
            parts = urlsplit(profile.url)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
                or profile.url not in self._allowed_http_urls
            ):
                raise PermissionError("此 URL 未在后端 MCP_HTTP_URLS 中放行。")
        elif not any(
            profile.argv == item.argv and profile.env == item.env
            for item in self._operator.values()
            if not item.url
        ):
            raise PermissionError("请先在后端 mcp-servers.json 中登记该 stdio 启动程序、参数与环境。")

    async def _open(self, name: str, profile: McpProfile) -> McpClient | HttpMcpClient:
        """按传输方式创建连接，并在创建前校验目标。"""
        try:
            self._check_target(profile)
            client = (
                await HttpMcpClient.connect(profile)
                if profile.url
                else await McpClient.connect(name, profile)
            )
        except Exception:
            if self._catalog().get(name) == profile:
                self._connection_status[name] = (profile, "failed")
            raise
        if self._catalog().get(name) == profile:
            self._connection_status[name] = (profile, "ready")
        return client

    def catalog(self, *, editor: bool = False) -> list[dict]:
        """列出会话可选的插件，管理模式附带脱敏编辑字段。"""
        return [
            {
                **(
                    profile.public(name)
                    if editor
                    else {
                        "id": name,
                        "label": profile.label,
                        "transport": "http" if profile.url else "stdio",
                    }
                ),
                "editable": name in self._managed and name not in self._operator,
                "status": self._status(name, profile),
            }
            for name, profile in self._catalog().items()
        ]

    def _status(self, name: str, profile: McpProfile) -> str:
        """仅对未改动的档案复用上次连接结果。"""
        previous = self._connection_status.get(name)
        return previous[1] if previous and previous[0] == profile else "unchecked"

    async def save(self, name: str, entry: dict) -> None:
        """校验并保存网页编辑的配置，保留部署者配置。"""
        async with self._lock:
            if name in self._operator:
                raise ValueError("此插件由后端配置管理。")
            profile = parse_profile(name, entry, self._managed.get(name))
            updated = {**self._managed, name: profile}
            await asyncio.to_thread(self._database.save_servers, updated)
            self._managed = updated
        logger.info("mcp_profile_saved id=%s", name)

    async def delete(self, name: str) -> None:
        """删除网页保存的配置，已开始的回合继续使用自己的连接。"""
        async with self._lock:
            if name in self._operator or name not in self._managed:
                raise ValueError("此插件无法从网页删除。")
            updated = self._managed.copy()
            del updated[name]
            await asyncio.to_thread(self._database.save_servers, updated)
            self._managed = updated
            self._connection_status.pop(name, None)

    async def test(self, name: str, entry: dict | None = None) -> list[str]:
        """使用已保存配置或临时表单测试连接，结束后释放资源。"""
        profile = (
            self._catalog()[name] if entry is None else parse_profile(name, entry, self._managed.get(name))
        )
        client = await self._open(name, profile)
        try:
            return [item["name"] for item in client.schemas()]
        finally:
            await client.close()

    @asynccontextmanager
    async def use(self, names: list[str]) -> AsyncIterator[dict[str, McpClient | HttpMcpClient]]:
        """为单个对话回合打开所选连接，成功或取消后统一关闭。"""
        catalog = self._catalog()
        clients = {}
        try:
            for index, name in enumerate(dict.fromkeys(names), 1):
                with observe("plugin.connect", index=index):
                    profile = catalog.get(name)
                    if profile is None:
                        raise PluginUnavailableError(name, name, f"插件「{name}」已移除。")
                    try:
                        clients[name] = await self._open(name, profile)
                    except Exception as exc:
                        logger.warning(
                            "mcp_turn_connect_failed plugin_id=%s error=%s", name, type(exc).__name__
                        )
                        raise PluginUnavailableError(
                            name, profile.label, f"插件「{profile.label}」连接失败。"
                        ) from exc
            yield clients
        finally:
            await asyncio.gather(*(client.close() for client in clients.values()), return_exceptions=True)

    async def connect(self, server: str) -> None:
        """握手成功后替换旧连接，切换失败时继续保留旧服务。"""
        async with self._lock:
            profile = self._catalog()[server]
            if (
                self.client
                and self.client.alive
                and self._active_id == server
                and self._active_profile == profile
            ):
                return
            replacement = await self._open(server, profile)
            previous = self.client
            self.client = replacement
            self._active_profile = profile
            self._active_id = server
            if previous:
                await previous.close()

    async def disconnect(self) -> None:
        """关闭当前 MCP Server 并清空连接状态。"""
        async with self._lock:
            previous = self.client
            self.client = None
            self._active_profile = None
            self._active_id = ""
            if previous:
                await previous.close()

    def state(self) -> Dict[str, Any]:
        """返回页面展示所需的连接状态和工具名。"""
        client = self.client if self.client and self.client.alive else None
        return {
            "connected": client is not None,
            "server": self._active_id if client else "",
            "serverLabel": self._active_profile.label if client and self._active_profile else "",
            "tools": [item["name"] for item in client.schemas()] if client else [],
            "servers": [{"id": name, "label": profile.label} for name, profile in self._catalog().items()],
        }
