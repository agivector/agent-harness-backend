"""
作者：AGI|林溪
时间：2026-12-09
描述：读取后端部署者维护的 MCP stdio 服务配置。
"""

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class McpProfile:
    """保存界面显示名和后端启动服务所需的参数。"""

    label: str
    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    def public(self, profile_id: str) -> dict:
        """返回可回填表单的配置，敏感值保持为空。"""
        return {
            "id": profile_id,
            "label": self.label,
            "transport": "http" if self.url else "stdio",
            "url": self.url,
            "command": self.argv[0] if self.argv else "",
            "args": self.argv[1:],
            "env": dict.fromkeys(self.env, ""),
            "headers": dict.fromkeys(self.headers, ""),
        }


def load_profiles(path: Path) -> dict[str, McpProfile]:
    """读取 mcpServers 配置，缺少文件时返回空字典。"""
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        root = json.loads(source)
    except ValueError as exc:
        raise ValueError("MCP 配置文件不是有效的 JSON。") from exc
    entries = root.get("mcpServers") if isinstance(root, dict) else None
    if not isinstance(entries, dict):
        raise ValueError("配置文件需要包含 mcpServers 对象。")

    profiles = {}
    for name, entry in entries.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name in {"demo", "configured"}:
            raise ValueError("服务 ID 只能包含英文字母、数字、下划线或连字符，且须避开保留 ID。")
        if not isinstance(entry, dict):
            raise ValueError(f"服务 {name} 的配置应为对象。")
        profiles[name] = parse_profile(name, entry)
    return profiles


def parse_profile(name: str, entry: dict, previous: McpProfile | None = None) -> McpProfile:
    """校验表单与 JSON 共用的格式，编辑时保留留空的凭据。"""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) or name in {"demo", "configured"}:
        raise ValueError("插件 ID 只能包含字母、数字、下划线或连字符。")
    label = entry.get("name", name)
    if not isinstance(label, str) or not label.strip() or len(label) > 80:
        raise ValueError("显示名称应为 1 至 80 个字符。")
    if entry.get("url"):
        url = entry["url"]
        if not isinstance(url, str) or len(url) > 1000 or url != url.strip():
            raise ValueError("请填写有效的 MCP URL。")
        old_headers = previous.headers if previous and previous.url == url else {}
        headers = _fields(entry.get("headers", {}), old_headers)
        reserved = {
            "host",
            "connection",
            "content-length",
            "transfer-encoding",
            "content-type",
            "accept",
            "mcp-session-id",
            "mcp-protocol-version",
            "proxy-authorization",
        }
        if any(key.lower() in reserved for key in headers):
            raise ValueError("Header 包含由协议管理的字段。")
        if len({key.lower() for key in headers}) != len(headers):
            raise ValueError("Header 名称不可重复。")
        return McpProfile(label.strip(), [], url=url, headers=headers)
    command = entry.get("command")
    args = entry.get("args", [])
    if not isinstance(command, str) or not command.strip():
        raise ValueError("stdio 服务需要填写启动程序。")
    if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
        raise ValueError("args 应为字符串数组。")
    argv = [command.strip(), *args]
    old_env = previous.env if previous and previous.argv == argv else {}
    return McpProfile(label.strip(), argv, _fields(entry.get("env", {}), old_env))


def _fields(value: object, previous: dict[str, str]) -> dict[str, str]:
    """校验 Header 或环境变量键值，并按键恢复未修改的值。"""
    if not isinstance(value, dict) or len(value) > 32:
        raise ValueError("Header 和环境变量应为字符串键值对。")
    result = {}
    for key, item in value.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}", key) or not isinstance(item, str):
            raise ValueError("Header 或环境变量的名称或类型无效。")
        item = item or previous.get(key, "")
        if len(item) > 4096 or any(ord(char) < 32 or ord(char) > 126 for char in item):
            raise ValueError("Header 和环境变量包含不支持的字符。")
        result[key] = item
    return result


def save_profiles(path: Path, profiles: dict[str, McpProfile]) -> None:
    """用仅属主可读写的临时文件原子保存浏览器维护的配置。"""
    entries = {}
    for name, profile in profiles.items():
        entries[name] = {"name": profile.label}
        if profile.url:
            entries[name].update(url=profile.url, headers=profile.headers)
        else:
            entries[name].update(command=profile.argv[0], args=profile.argv[1:], env=profile.env)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(
            json.dumps({"mcpServers": entries}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
