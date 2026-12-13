"""
作者：AGI|林溪
时间：2026-12-09
描述：检查后端模块、类和方法的中文文档字符串。
"""

import ast
import re
from pathlib import Path


def test_source_docstrings() -> None:
    """在一次失败报告中列出所有缺失的文件头和中文职责说明。"""
    source = Path(__file__).resolve().parents[1] / "app"
    missing = []
    paths = sorted(source.rglob("*.py"))
    assert paths
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        header = ast.get_docstring(tree) or ""
        if not all(
            re.search(pattern, header)
            for pattern in (
                r"作者：AGI\|林溪",
                r"时间：\d{4}-\d{2}-\d{2}",
                r"描述：[^\s；]+",
            )
        ):
            missing.append(f"{path.relative_to(source)} 缺少作者、时间或描述")
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if not re.search(r"[\u4e00-\u9fff]", ast.get_docstring(node) or ""):
                    missing.append(f"{path.relative_to(source)}:{node.lineno} {node.name} 缺少中文说明")
    assert not missing, "\n".join(missing)
