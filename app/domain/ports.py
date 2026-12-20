"""
作者：AGI|林溪
时间：2026-12-09
描述：定义领域层依赖的抽象端口。基础设施通过 Adapter 模式实现这些接口。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Dict, List

from .models import ChatResponse, Message


DeltaCallback = Callable[[str], Awaitable[None]]


class ChatModel(ABC):
    """模型端口。

    应用层只依赖这个抽象，不关心实际接入的是 OpenAI 兼容接口还是 Mock 模型。
    这就是依赖倒置原则，也是 Adapter 模式的基础。
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """返回当前模型名称，用于日志和页面展示。"""

    async def chat(self, messages: List[Message], tools: List[Dict[str, Any]]) -> ChatResponse:
        """执行非流式语义的对话。

        默认实现复用流式接口并收集增量，避免不同适配器重复实现协议逻辑。
        """
        chunks: List[str] = []

        async def collect(value: str) -> None:
            """收集流式增量，供默认非流式入口拼成完整文本。"""
            chunks.append(value)

        response = await self.chat_stream(messages, tools, collect)
        if not response.content and chunks:
            response.content = "".join(chunks)
        return response

    async def summarize(self, prompt: str, history: List[Message]) -> ChatResponse:
        """默认使用无工具对话生成摘要，Mock 模型可实现本地摘要策略。"""
        transcript = "\n".join(f"{item.role}: {item.content}" for item in history)
        return await self.chat([Message.system(prompt), Message.user(transcript)], [])

    @abstractmethod
    async def chat_stream(
        self,
        messages: List[Message],
        tools: List[Dict[str, Any]],
        on_delta: DeltaCallback,
    ) -> ChatResponse:
        """流式调用模型，并通过回调逐段交付文本。"""
