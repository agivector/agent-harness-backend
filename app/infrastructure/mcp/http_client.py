"""
作者：AGI|林溪
时间：2026-12-09
描述：实现 MCP Streamable HTTP 请求、会话头处理及工具响应解析。
"""

import asyncio
import json
import logging

import httpx

from ...domain.models import ToolResult
from .profiles import McpProfile


logger = logging.getLogger(__name__)
PROTOCOL = "2025-03-26"


class HttpMcpClient:
    """用 Streamable HTTP 连接指定 MCP 端点。"""

    def __init__(self, profile: McpProfile) -> None:
        """保存自定义 Header，禁止跳转和系统代理。"""
        self.url = profile.url
        self._client = httpx.AsyncClient(
            headers={**profile.headers, "Accept": "application/json, text/event-stream"},
            timeout=12,
            follow_redirects=False,
            trust_env=False,
        )
        self._next_id = 0
        self._tools: list[dict] = []

    @property
    def alive(self) -> bool:
        """返回传输连接是否仍可使用。"""
        return not self._client.is_closed

    @classmethod
    async def connect(cls, profile: McpProfile) -> "HttpMcpClient":
        """协商协议，发出初始化通知并获取工具清单。"""
        client = cls(profile)
        try:
            protocol = await client._post(
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "Agent Harness", "version": "0.1.0"},
                },
            )
            version = protocol.get("protocolVersion")
            if version not in {PROTOCOL, "2025-06-18", "2025-11-25"}:
                raise ValueError("远程 MCP 返回了不支持的协议版本。")
            client._client.headers["MCP-Protocol-Version"] = version
            await client._post("notifications/initialized", {}, notify=True)
            result = await client._post("tools/list", {})
            if not isinstance(result.get("tools"), list):
                raise ValueError("远程 MCP 没有返回工具清单。")
            client._tools = result["tools"]
            return client
        except BaseException:
            await client.close()
            raise

    async def _post(self, method: str, params: dict, *, notify: bool = False) -> dict:
        """发出 JSON-RPC 请求，读取 JSON 或匹配请求编号的 SSE 帧。"""
        self._next_id += 1
        request_id = self._next_id
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            payload["id"] = request_id
        async with asyncio.timeout(15), self._client.stream("POST", self.url, json=payload) as response:
            response.raise_for_status()
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                self._client.headers["Mcp-Session-Id"] = session_id
            if notify:
                return {}
            if response.headers.get("Content-Type", "").startswith("text/event-stream"):
                result = await self._read_events(response, request_id)
            else:
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1_000_000:
                        raise ValueError("远程 MCP 响应过大。")
                result = json.loads(raw)
            if not isinstance(result, dict) or result.get("id") != request_id or "error" in result:
                raise ValueError("远程 MCP 返回了协议错误。")
            if not isinstance(result.get("result"), dict):
                raise ValueError("远程 MCP 响应格式错误。")
            return result["result"]

    async def _read_events(self, response: httpx.Response, request_id: int) -> dict:
        """逐帧读取 SSE，忽略通知帧并限制响应体大小。"""
        lines = []
        size = 0
        async for line in response.aiter_lines():
            size += len(line)
            if size > 1_000_000:
                raise ValueError("远程 MCP 响应过大。")
            if line.startswith("data:"):
                lines.append(line[5:].lstrip())
            elif not line and lines:
                event = json.loads("\n".join(lines))
                lines.clear()
                if isinstance(event, dict) and event.get("id") == request_id:
                    return event
        raise ValueError("远程 MCP 未返回本次请求的结果。")

    def schemas(self) -> list[dict]:
        """将远程工具描述转换成内部格式。"""
        return [
            {
                "name": item["name"],
                "description": item.get("description") or "",
                "parameters": item.get("inputSchema") or {"type": "object"},
            }
            for item in self._tools
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]

    async def call_tool(self, name: str, arguments: dict) -> ToolResult:
        """调用指定工具，将文本和结构化结果转换成观察信息。"""
        try:
            result = await self._post("tools/call", {"name": name, "arguments": arguments})
        except (ValueError, httpx.HTTPError, TimeoutError) as exc:
            logger.warning("mcp_http_tool_failed tool=%r error=%s", name, type(exc).__name__)
            return ToolResult("远程 MCP 工具调用失败。", "failed")
        text = "\n".join(
            str(item.get("text", ""))
            for item in result.get("content", [])
            if isinstance(item, dict) and item.get("type") == "text"
        )
        if not text and result.get("structuredContent") is not None:
            text = json.dumps(result["structuredContent"], ensure_ascii=False)
        text = text[:8000] or "(空结果)"
        return ToolResult("[MCP 错误] " + text, "failed") if result.get("isError") else ToolResult(text)

    async def close(self) -> None:
        """关闭 HTTP 客户端并尽力结束服务端会话。"""
        try:
            if "Mcp-Session-Id" in self._client.headers:
                async with asyncio.timeout(2):
                    await self._client.delete(self.url)
        except (httpx.HTTPError, TimeoutError):
            pass
        finally:
            await self._client.aclose()
