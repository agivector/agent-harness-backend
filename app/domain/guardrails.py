"""
作者：AGI|林溪
时间：2026-12-09
描述：实现输入、工具和输出三层确定性安全检查，避免把强约束只交给 Prompt。
"""

from __future__ import annotations

import re
from threading import RLock
from typing import Any, Dict, List, Optional


class Guardrails:
    """三层护栏领域服务。

    Guardrails 不负责执行工具，只负责给出“允许”或“拒绝原因”，保持职责单一。
    """

    def __init__(self, max_input_length: int = 4000) -> None:
        """初始化长度限制、敏感规则和动态禁用工具集合。"""
        self.max_input_length = max_input_length
        self._sensitive = re.compile(
            r"rm\s+-rf|删除所有|drop\s+database|格式化|爆破|破解密码",
            re.IGNORECASE,
        )
        self._denied_tools: List[str] = []
        self._lock = RLock()

    def check_input(self, value: str) -> Optional[str]:
        """模型调用前检查用户输入；返回 None 代表允许。"""
        if not value or not value.strip():
            return "请输入内容。"
        if len(value) > self.max_input_length:
            return "输入过长（{} > {}），请精简后重试。".format(len(value), self.max_input_length)
        match = self._sensitive.search(value)
        if match:
            return "该请求命中敏感规则「{}」，已被输入守卫拦截。".format(match.group(0))
        return None

    def check_tool(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        """工具执行前检查工具权限与危险参数。"""
        with self._lock:
            if name in self._denied_tools:
                return "工具 {} 已被管理员禁用。".format(name)
        if name == "run_command":
            match = self._sensitive.search(str(args.get("command", "")))
            if match:
                return "命令命中敏感规则「{}」，已被工具守卫拦截。".format(match.group(0))
        return None

    def check_output(self, value: str) -> str:
        """模型文本进入页面和历史记录前执行最后一道检查。"""
        if self._sensitive.search(value or ""):
            return "(输出守卫) 该内容命中敏感规则，已替换处理。"
        return value or ""

    def deny(self, name: str) -> None:
        """动态禁用一个工具；重复禁用不会产生重复项。"""
        with self._lock:
            if name not in self._denied_tools:
                self._denied_tools.append(name)

    def allow(self, name: str) -> None:
        """恢复一个此前被动态禁用的工具。"""
        with self._lock:
            if name in self._denied_tools:
                self._denied_tools.remove(name)

    def snapshot(self) -> Dict[str, Any]:
        """返回可展示的护栏状态快照。"""
        with self._lock:
            denied = list(self._denied_tools)
        return {"maxInputLength": self.max_input_length, "deniedTools": denied}
