"""
作者：AGI|林溪
时间：2026-12-09
描述：集中配置 Python 标准日志格式，便于本地学习和容器平台采集。
"""

from __future__ import annotations

import logging


def configure_logging(level: str = "INFO") -> None:
    """初始化根日志器；重复调用时只更新级别，不重复添加 Handler。"""
    normalized = logging.getLevelNamesMapping().get(level.strip().upper(), logging.INFO)
    logging.basicConfig(
        level=normalized,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger().setLevel(normalized)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

