"""
作者：AGI|林溪
时间：2026-12-10
描述：离线联调用的 Streamable HTTP MCP 服务，验证自定义 Header 和会话头。
"""

import asyncio
import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response


app = FastAPI()


@app.post("/mcp")
async def mcp(request: Request):
    """处理初始化、工具列表和只读回显，工具结果使用 SSE。"""
    if request.headers.get("Authorization") != "Bearer fixture-token":
        raise HTTPException(status_code=401)
    payload = await request.json()
    method = payload["method"]
    if method != "initialize" and request.headers.get("Mcp-Session-Id") != "fixture-session":
        raise HTTPException(status_code=400)
    if method == "notifications/initialized":
        return Response(status_code=202)
    if method == "initialize":
        return Response(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fixture", "version": "1"},
                    },
                }
            ),
            media_type="application/json",
            headers={"Mcp-Session-Id": "fixture-session"},
        )
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "tools": [
                    {
                        "name": "echo",
                        "description": "只读回显",
                        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
                    }
                ]
            },
        }
    if method == "tools/call":
        value = payload["params"]["arguments"]["text"]
        if value == "后台会话":
            await asyncio.sleep(2.5)
        result = {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "content": [{"type": "text", "text": value}],
            },
        }
        return Response("data: " + json.dumps(result) + "\n\n", media_type="text/event-stream")
    raise HTTPException(status_code=400)


@app.delete("/mcp")
async def close_session():
    """允许客户端完成测试后终止会话。"""
    return Response(status_code=204)
