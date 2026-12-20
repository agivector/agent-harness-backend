"""
作者：AGI|林溪
时间：2026-12-09
描述：FastAPI 组合根，负责创建运行时、注册中间件和挂载路由。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.routes import chat, evaluations, lab, mcp, models, runs, sessions, system
from .application.runtime import ApplicationRuntime
from .shared.config import load_settings
from .shared.logging import configure_logging


settings = load_settings()
configure_logging(settings.log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动时装配运行时，关闭时释放模型连接和 MCP 子进程。"""
    logger.info("application_starting host=%s port=%s", settings.host, settings.port)
    runtime = ApplicationRuntime(settings)
    await runtime.start()
    app.state.runtime = runtime
    logger.info("application_started sessions=%d", len(runtime.sessions.sessions))
    try:
        yield
    finally:
        logger.info("application_stopping")
        await runtime.close()
        logger.info("application_stopped")


app = FastAPI(
    title="Agent Harness API",
    version="0.1.0",
    description="透明的 Python Agent Runtime 后端。",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(system.router)
app.include_router(chat.router)
app.include_router(sessions.router)
app.include_router(models.router)
app.include_router(mcp.router)
app.include_router(runs.router)
app.include_router(evaluations.router)
app.include_router(lab.router)
