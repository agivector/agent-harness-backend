"""
作者：AGI|林溪
时间：2026-12-10
描述：验证 Java 版和 Python 版待办协议共用同一清单。
"""

import json

from app.domain.todo import handle_todo


def test_legacy_todo_action_with_ordinal_and_keyword():
    """兼容旧版完成序号、关键词和列表输出，同时保留新版参数。"""
    items = []
    assert handle_todo(items, {"action": "list"}) == "当前没有待办。"
    assert handle_todo(items, {"action": "add", "item": "准备测试"}) == "已添加待办 1: 准备测试"
    handle_todo(items, {"command": "add", "text": "核对样例"})
    assert handle_todo(items, {"action": "complete", "item": "1"}) == "已完成: 准备测试"
    assert handle_todo(items, {"action": "complete", "item": "样例"}) == "已完成: 核对样例"
    assert handle_todo(items, {"action": "list"}) == "当前计划:\n1. [x] 准备测试\n2. [x] 核对样例"
    assert all(item["done"] for item in json.loads(handle_todo(items, {"command": "list"})))
    assert handle_todo(items, {"command": "done", "index": "invalid"}) == "错误: index 无效"
