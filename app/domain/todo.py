"""
作者：AGI|林溪
时间：2026-12-10
描述：在同一份待办状态上兼容两种工具参数与返回格式。
"""

import json
from typing import Any

from .models import ToolResult


def handle_todo(items: list[dict[str, Any]], args: dict[str, Any]) -> str:
    """兼容只读取旧版文本或新版 JSON 的调用方。"""
    return execute_todo(items, args).text


def execute_todo(items: list[dict[str, Any]], args: dict[str, Any]) -> ToolResult:
    """两种参数格式共享待办状态，在校验位置直接返回失败原因。"""
    if "action" in args:
        return _legacy_action(items, args.get("action"), str(args.get("item") or ""))

    command = args.get("command")
    if command == "add":
        text = str(args.get("text") or "").strip()
        if not text:
            return ToolResult("错误: text 不能为空", "failed")
        items.append({"text": text, "done": False})
    elif command == "done":
        try:
            index = int(args.get("index", -1))
        except (TypeError, ValueError):
            return ToolResult("错误: index 无效", "failed")
        if not 0 <= index < len(items):
            return ToolResult("错误: index 无效", "failed")
        items[index]["done"] = True
    elif command == "clear":
        items.clear()
    return ToolResult(json.dumps(items, ensure_ascii=False))


def _legacy_action(items: list[dict[str, Any]], action: Any, item: str) -> ToolResult:
    """处理旧版 action 和 item，完成操作支持从 1 开始的序号与关键词。"""
    text = item.strip()
    if action == "add":
        if not text:
            return ToolResult("错误: 待办内容不能为空", "failed")
        items.append({"text": text, "done": False})
        return ToolResult(f"已添加待办 {len(items)}: {text}")
    if action == "complete":
        try:
            index = int(text) - 1
        except ValueError:
            index = -1
        if 0 <= index < len(items):
            target = items[index]
        else:
            target = next((entry for entry in items if not entry["done"] and text in entry["text"]), None)
        if target is None:
            return ToolResult(f"未找到待办: {item}", "failed")
        target["done"] = True
        return ToolResult(f"已完成: {target['text']}")
    if action == "list":
        if not items:
            return ToolResult("当前没有待办。")
        rows = [
            f"{index}. [{'x' if entry['done'] else ' '}] {entry['text']}"
            for index, entry in enumerate(items, start=1)
        ]
        return ToolResult("当前计划:\n" + "\n".join(rows))
    return ToolResult("未知 action，可用: add / complete / list", "failed")
