"""
作者：AGI|林溪
时间：2026-12-09
描述：随应用部署的只读 MCP stdio 示例服务，提供回显工具。
"""

from __future__ import annotations

import json
import sys


def respond(request_id, result) -> None:
    """向 stdout 写出一行 JSON-RPC 响应。"""
    print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}, ensure_ascii=False), flush=True)


def main() -> None:
    """处理 initialize、tools/list 和 tools/call 三类 MCP 消息。"""
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" not in message:
            continue
        method = message.get("method")
        if method == "initialize":
            respond(
                message["id"],
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "echo-demo", "version": "0.1"},
                },
            )
        elif method == "tools/list":
            respond(
                message["id"],
                {
                    "tools": [
                        {
                            "name": "echo",
                            "description": "原样返回输入文本",
                            "inputSchema": {
                                "type": "object",
                                "properties": {"text": {"type": "string"}},
                                "required": ["text"],
                            },
                        }
                    ]
                },
            )
        elif method == "tools/call":
            text = str((message.get("params") or {}).get("arguments", {}).get("text", ""))
            respond(message["id"], {"content": [{"type": "text", "text": text}]})


if __name__ == "__main__":
    main()
