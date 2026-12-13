"""
作者：AGI|林溪
时间：2026-12-09
描述：集中读取环境变量并生成不可变配置对象，属于共享配置层。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List


def _load_env_file(path: Path) -> None:
    """读取简单的 KEY=VALUE 配置，但不覆盖操作系统中已经存在的环境变量。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


@dataclass(frozen=True)
class Settings:
    """应用不可变配置，统一承载运行环境和 Agent 行为参数。"""

    host: str
    port: int
    cors_origins: List[str]
    data_dir: Path
    skills_dir: Path
    workspace_root: Path
    log_level: str = "INFO"
    max_input_length: int = 4000
    max_agent_steps: int = 50
    max_subagent_steps: int = 16
    compact_threshold: int = 16
    compact_keep_recent: int = 6
    mcp_stdio_command: str = ""
    mcp_http_urls: tuple[str, ...] = ()
    mcp_admin_token: str = ""
    langfuse_enabled: bool = False
    langfuse_capture_mode: str = "metadata"

    @property
    def sessions_file(self) -> Path:
        """返回会话持久化文件路径。"""
        return self.data_dir / "sessions.json"

    @property
    def model_profiles_file(self) -> Path:
        """返回模型配置档案文件路径。"""
        return self.data_dir / "model-profiles.json"


def load_settings() -> Settings:
    """创建应用配置，并确保数据目录和技能目录已经存在。"""
    _load_env_file(Path(".env"))
    data_dir = Path(os.getenv("DATA_DIR", "./data")).expanduser().resolve()
    skills_dir = Path(os.getenv("SKILLS_DIR", "./skills")).expanduser().resolve()
    workspace_root = Path(os.getenv("WORKSPACE_ROOT", ".")).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)
    origins = [
        item.strip()
        for item in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
        if item.strip()
    ]
    return Settings(
        langfuse_enabled=os.getenv("LANGFUSE_ENABLED", "").lower() == "true",
        langfuse_capture_mode="debug" if os.getenv("LANGFUSE_CAPTURE_MODE") == "debug" else "metadata",
        host=os.getenv("APP_HOST", "127.0.0.1"),
        port=int(os.getenv("APP_PORT", "8090")),
        cors_origins=origins,
        data_dir=data_dir,
        skills_dir=skills_dir,
        workspace_root=workspace_root,
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        mcp_stdio_command=os.getenv("MCP_STDIO_COMMAND", ""),
        mcp_http_urls=tuple(url.strip() for url in os.getenv("MCP_HTTP_URLS", "").split(",") if url.strip()),
        mcp_admin_token=os.getenv("MCP_ADMIN_TOKEN", ""),
    )


def tool_environment() -> dict[str, str]:
    """避免工具和 stdio 插件继承宿主的观测凭据。"""
    return {key: value for key, value in os.environ.items() if not key.startswith("LANGFUSE_")}
