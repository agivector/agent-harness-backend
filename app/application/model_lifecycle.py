"""
作者：AGI|林溪
时间：2026-12-10
描述：记录每个模型客户端的运行中回合，在最后一个回合结束后释放已换下的客户端。
"""

import inspect
import logging
from contextlib import asynccontextmanager

from ..domain.ports import ChatModel


logger = logging.getLogger(__name__)


class ModelLifecycle:
    """在同一事件循环中跟踪模型客户端的使用情况。"""

    def __init__(self) -> None:
        """初始化使用计数和待关闭的模型集合。"""
        self._active: dict[int, int] = {}
        self._retired: set[int] = set()

    @asynccontextmanager
    async def use(self, model: ChatModel):
        """为一轮执行保留客户端，并在正常结束或取消时减少计数。"""
        key = id(model)
        self._active[key] = self._active.get(key, 0) + 1
        try:
            yield
        finally:
            self._active[key] -= 1
            if not self._active[key]:
                del self._active[key]
                if key in self._retired:
                    self._retired.remove(key)
                    await self._close(model)

    async def retire(self, model: ChatModel) -> None:
        """停止向客户端分配新回合，用完后再关闭。"""
        key = id(model)
        if key in self._active:
            self._retired.add(key)
        else:
            await self._close(model)

    @staticmethod
    async def _close(model: ChatModel) -> None:
        """兼容无需关闭的模型，以及同步或异步关闭方法。"""
        close = getattr(model, "close", None)
        if not close:
            return
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            logger.warning("model_close_failed model=%s error=%s", model.name, type(exc).__name__)
