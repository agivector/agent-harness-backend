"""
作者：AGI|林溪
时间：2026-12-10
描述：从会话轨迹提取成功写入的 HTML 产物及其原始版本。
"""

import re
from pathlib import PurePath
from typing import Any, Iterator


def html_artifacts(trace: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """只从执行成功的文件写入结果提取路径和工具调用编号。"""
    return [artifact for artifact, _ in html_artifact_versions(trace)]


def html_artifact_versions(trace: list[dict[str, Any]] | None) -> Iterator[tuple[dict[str, str], str | None]]:
    """关联同次写入的计划和结果，旧记录缺少写入内容时保留文件回退。"""
    sources: dict[str, str] = {}
    for event in trace or []:
        data = event.get("data") or {}
        tool_id = data.get("toolId")
        if data.get("tool") != "fs_write" or not tool_id:
            continue
        if event.get("kind") == "tool_plan":
            args = data.get("args") or {}
            if "content" in args:
                sources[tool_id] = str(args["content"])
        if event.get("kind") != "tool_result":
            continue
        written = re.fullmatch(r"已写入 (.+)（([0-9]+) 字符）", data.get("observation") or "")
        if written and PurePath(written[1]).suffix.lower() in {".html", ".htm"}:
            content = sources.pop(tool_id, None)
            if content is not None and str(len(content)) != written[2]:
                content = None
            yield {"id": data.get("artifactId") or tool_id, "path": written[1]}, content
