"""
作者：AGI|林溪
时间：2026-12-13
描述：在导入 app.main 前隔离测试会话、模型与观测配置。
"""

import os
from tempfile import TemporaryDirectory


_data = TemporaryDirectory(prefix="agent-harness-tests-")
os.environ.update(
    DATA_DIR=_data.name + "/data",
    WORKSPACE_ROOT=_data.name + "/workspace",
    TEMP_DIR=_data.name + "/temp",
    COMMAND_EXECUTOR="local",
    SANDBOX_IMAGE="alpine:3.21",
    MODEL_NAME="mock",
    MODEL_BASE_URL="",
    MODEL_API_KEY="",
    MODEL_ENDPOINT="/chat/completions",
    MODEL_REASONING_EFFORT="",
    MCP_STDIO_COMMAND="",
    MCP_HTTP_URLS="",
    MCP_ADMIN_TOKEN="",
    LANGFUSE_CAPTURE_MODE="metadata",
    LANGFUSE_ENABLED="false",
    LANGFUSE_SECRET_KEY="",
    LANGFUSE_PUBLIC_KEY="",
    LANGFUSE_BASE_URL="",
)
