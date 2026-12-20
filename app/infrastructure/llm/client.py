"""
作者：AGI|林溪
时间：2026-12-09
描述：实现 Mock 与 OpenAI 兼容模型适配器，并管理可持久化的模型配置档案。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from dataclasses import asdict, dataclass
from ..persistence.database import Database
from typing import Any, Dict, List, Optional

import httpx

from ..observability import capture_model_request
from ...domain.models import ChatResponse, Message, ToolCall
from ...domain.ports import ChatModel, DeltaCallback


logger = logging.getLogger(__name__)


@dataclass
class ModelConfig:
    """模型连接配置和值对象，负责判断 Mock 模式并生成最终 URL。"""

    base_url: str = ""
    endpoint: str = "/chat/completions"
    api_key: str = ""
    model: str = "mock"
    reasoning_effort: str = ""

    @property
    def mock(self) -> bool:
        """判断配置是否应退化为本地 Mock 模型。"""
        return not self.base_url or not self.api_key or self.model == "mock"

    @property
    def url(self) -> str:
        """合并 Base URL 与 Endpoint，生成最终请求地址。"""
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        endpoint = self.endpoint or "/chat/completions"
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        return base + endpoint

    def public(self) -> Dict[str, Any]:
        """返回不包含 API Key 的公开配置。"""
        return {
            "baseUrl": self.base_url,
            "endpoint": self.endpoint,
            "model": self.model,
            "reasoningEffort": self.reasoning_effort,
            "mock": self.mock,
            "mode": "本地 Mock 模式" if self.mock else "{} @ {}".format(self.model, self.url),
        }


class MockChatModel(ChatModel):
    """使用本地确定性规则模拟模型响应与工具调用，供离线联调和回归测试使用。"""

    @property
    def name(self) -> str:
        """返回固定的 Mock 模型名称。"""
        return "mock"

    async def summarize(self, prompt: str, history: List[Message]) -> ChatResponse:
        """只摘录近期用户请求，跳过上次摘要和模拟回复，避免循环回显。"""
        capture_model_request({"tools": []}, [Message.system(prompt), *history])
        requests = [
            m.content for m in history if m.role == "user" and not m.content.startswith("[对话摘要]\n")
        ]
        excerpts = [" ".join(text.split())[:72] for text in requests[-3:]]
        summary = "近期请求摘录：" + "、".join(excerpts)
        return ChatResponse(summary, total_tokens=max(1, len(summary) // 2))

    async def chat_stream(
        self,
        messages: List[Message],
        tools: List[Dict[str, Any]],
        on_delta: DeltaCallback,
    ) -> ChatResponse:
        """根据简单关键词模拟文本响应或工具调用。"""
        capture_model_request({"tools": tools}, messages)
        last = messages[-1] if messages else Message.user("")
        if last.role == "tool":
            content = "工具执行完成：{}".format(last.content[:500])
            await on_delta(content)
            return ChatResponse(content=content, total_tokens=max(1, len(content) // 2))

        text = last.content
        available = {item.get("function", {}).get("name") for item in tools}
        call: Optional[ToolCall] = None
        echo = next(
            (
                name
                for name in sorted(available - {None})
                if name.startswith("mcp__") and name.endswith("__echo")
            ),
            None,
        )
        if echo and text.startswith("MCP 回显："):
            call = ToolCall(
                "call_" + uuid.uuid4().hex[:8],
                echo,
                json.dumps({"text": text.removeprefix("MCP 回显：").strip()}, ensure_ascii=False),
            )
        elif "calculator" in available and re.search(r"\d\s*[-+*/]\s*\d", text):
            expression = re.search(r"([\d\s().+\-*/%]+)", text)
            call = ToolCall(
                "call_" + uuid.uuid4().hex[:8],
                "calculator",
                json.dumps(
                    {"expression": expression.group(1).strip() if expression else text}, ensure_ascii=False
                ),
            )
        elif "get_time" in available and any(word in text for word in ("时间", "几点", "time")):
            call = ToolCall("call_" + uuid.uuid4().hex[:8], "get_time", "{}")
        elif "get_weather" in available and any(word in text for word in ("天气", "weather")):
            city = text.replace("天气", "").replace("怎么样", "").strip() or "广州"
            call = ToolCall(
                "call_" + uuid.uuid4().hex[:8], "get_weather", json.dumps({"city": city}, ensure_ascii=False)
            )

        if call:
            return ChatResponse(content="", tool_calls=[call], total_tokens=32)
        content = "Mock 模式已收到：{}".format(text)
        await on_delta(content)
        return ChatResponse(content=content, total_tokens=max(1, len(content) // 2))


class OpenAIChatModel(ChatModel):
    """OpenAI Chat Completions 兼容协议适配器。

    它负责 HTTP、SSE 和工具参数分片拼装，对应用层暴露统一的 ChatModel 端口。
    """

    def __init__(self, config: ModelConfig) -> None:
        """保存模型配置并创建可复用的异步 HTTP 客户端。"""
        self.config = config
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))

    @property
    def name(self) -> str:
        """返回请求使用的模型名称。"""
        return self.config.model

    async def close(self) -> None:
        """关闭底层 HTTP 连接池。"""
        await self._client.aclose()

    def _payload(self, messages: List[Message], tools: List[Dict[str, Any]], stream: bool) -> Dict[str, Any]:
        """把领域消息和工具定义转换成 OpenAI 兼容请求体。"""
        payload: Dict[str, Any] = {
            "model": self.config.model,
            "messages": [message.to_wire() for message in messages],
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
        if stream:
            payload["stream_options"] = {"include_usage": True}
        if self.config.reasoning_effort:
            payload["reasoning_effort"] = self.config.reasoning_effort
        return payload

    def _headers(self) -> Dict[str, str]:
        """构造请求头；只有配置了 Key 才加入 Authorization。"""
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.config.api_key:
            headers["Authorization"] = "Bearer " + self.config.api_key
        return headers

    async def chat_stream(
        self,
        messages: List[Message],
        tools: List[Dict[str, Any]],
        on_delta: DeltaCallback,
    ) -> ChatResponse:
        """调用 SSE 接口，失败时对网络错误做一次短暂重试。"""
        payload = self._payload(messages, tools, True)
        capture_model_request(payload)
        logger.info(
            "llm_request_started model=%s messages=%d tools=%d", self.config.model, len(messages), len(tools)
        )
        last_error: Optional[Exception] = None
        for attempt in range(2):
            try:
                async with self._client.stream(
                    "POST", self.config.url, headers=self._headers(), json=payload
                ) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode("utf-8", errors="replace")[:800]
                        if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                            await asyncio.sleep(1.0)
                            continue
                        raise RuntimeError("模型接口返回 {}：{}".format(response.status_code, body))
                    result = await self._consume_stream(response, on_delta)
                    logger.info(
                        "llm_request_finished model=%s content_chars=%d tool_calls=%d tokens=%d",
                        self.config.model,
                        len(result.content),
                        len(result.tool_calls),
                        result.total_tokens,
                    )
                    return result
            except (httpx.HTTPError, asyncio.TimeoutError) as exc:
                last_error = exc
                logger.warning(
                    "llm_request_attempt_failed model=%s attempt=%d error=%s",
                    self.config.model,
                    attempt + 1,
                    type(exc).__name__,
                )
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
        raise RuntimeError("模型接口调用失败：{}".format(last_error))

    async def _consume_stream(self, response: httpx.Response, on_delta: DeltaCallback) -> ChatResponse:
        """逐行解析 SSE，并按 tool_call.index 合并被拆散的函数参数。"""
        content: List[str] = []
        calls: Dict[int, Dict[str, str]] = {}
        counts = {}
        async for line in response.aiter_lines():
            line = line.strip()
            if not line or line.startswith(":") or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            usage = chunk.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(key)
                if type(value) is int and value >= 0:
                    counts[key] = value
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if isinstance(piece, str) and piece:
                content.append(piece)
                await on_delta(piece)
            for item in delta.get("tool_calls") or []:
                index = int(item.get("index", 0))
                current = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                if item.get("id"):
                    current["id"] = item["id"]
                function = item.get("function") or {}
                if function.get("name"):
                    current["name"] += function["name"]
                if function.get("arguments"):
                    current["arguments"] += function["arguments"]
        tool_calls = [
            ToolCall(
                value["id"] or "call_{}".format(index),
                value["name"],
                value["arguments"] or "{}",
            )
            for index, value in sorted(calls.items())
            if value["name"]
        ]
        return ChatResponse(
            "".join(content),
            tool_calls,
            counts.get("total_tokens", -1),
            input_tokens=counts.get("prompt_tokens", -1),
            output_tokens=counts.get("completion_tokens", -1),
        )


def create_model(config: ModelConfig) -> ChatModel:
    """Factory 模式：根据配置创建 Mock 或真实模型适配器。"""
    return MockChatModel() if config.mock else OpenAIChatModel(config)


class ModelRegistry:
    """管理当前模型配置和多个模型档案。

    对外只返回脱敏状态，API Key 仅保存在后端数据库中。
    """

    def __init__(self, database: Database) -> None:
        """从环境变量建立默认配置，并尝试加载持久化档案。"""
        self.database = database
        self._lock = asyncio.Lock()
        self.config = ModelConfig(
            base_url=os.getenv("MODEL_BASE_URL", ""),
            endpoint=os.getenv("MODEL_ENDPOINT", "/chat/completions"),
            api_key=os.getenv("MODEL_API_KEY", ""),
            model=os.getenv("MODEL_NAME", "mock"),
            reasoning_effort=os.getenv("MODEL_REASONING_EFFORT", ""),
        )
        self.active_id = ""
        self.profiles: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        """从数据库恢复配置。"""
        current, self.active_id, self.profiles = self.database.read_models()
        if current:
            self.config = ModelConfig(**current)

    def _save(self) -> None:
        """同一事务更新当前模型和档案，失败后恢复数据库中的状态。"""
        try:
            with self.database.connect() as db:
                self.database.write_models(db, asdict(self.config), self.active_id, self.profiles)
        except Exception:
            self._load()
            raise

    def client(self) -> ChatModel:
        """Factory：根据当前配置创建 Mock 或 OpenAI Adapter。"""
        return create_model(ModelConfig(**asdict(self.config)))

    def probe_config(self, profile_id: str | None) -> ModelConfig | None:
        """读取待测试的档案，省略编号时使用当前配置。"""
        if profile_id is None:
            return self.config
        profile = next((item for item in self.profiles if item.get("id") == profile_id), None)
        if profile is None:
            return None
        defaults = asdict(ModelConfig())
        return ModelConfig(**{key: profile.get(key, value) for key, value in defaults.items()})

    def state(self) -> Dict[str, Any]:
        """返回脱敏后的当前配置和档案列表。"""
        result = self.config.public()
        result.update(
            {
                "activeId": self.active_id,
                "profiles": [self._public_profile(item) for item in self.profiles],
            }
        )
        return result

    @staticmethod
    def _public_profile(item: Dict[str, Any]) -> Dict[str, Any]:
        """移除档案中的 API Key 后再返回页面。"""
        return {key: value for key, value in item.items() if key != "api_key"}

    async def update(self, values: Dict[str, Any]) -> None:
        """局部更新当前模型配置；未传字段沿用旧值。"""
        async with self._lock:
            self.config = ModelConfig(
                base_url=str(values.get("baseUrl", self.config.base_url)).strip(),
                endpoint=str(values.get("endpoint", self.config.endpoint)).strip(),
                api_key=str(values.get("apiKey", self.config.api_key)).strip(),
                model=str(values.get("model", self.config.model)).strip() or "mock",
                reasoning_effort=str(values.get("reasoningEffort", self.config.reasoning_effort)).strip(),
            )
            self._save()
            logger.info("model_config_updated model=%s mock=%s", self.config.model, self.config.mock)

    async def save_profile(self, values: Dict[str, Any]) -> Dict[str, Any]:
        """新增或覆盖一个模型档案，并可选择立即启用。"""
        async with self._lock:
            profile_id = values.get("id")
            if not profile_id:
                with self.database.connect() as db:
                    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='model_profile'").fetchone()
                    profile_id = str((row[0] if row else 0) + 1)
            elif not any(p["id"] == profile_id for p in self.profiles):
                raise ValueError("模型档案不存在")
            previous = next((item for item in self.profiles if item.get("id") == profile_id), {})
            profile = {
                "id": profile_id,
                "name": str(values.get("name") or values.get("model") or "模型配置"),
                "base_url": str(values.get("baseUrl", "")),
                "endpoint": str(values.get("endpoint", "/chat/completions")),
                "api_key": str(values.get("apiKey") or previous.get("api_key", "")),
                "model": str(values.get("model", "mock")),
                "reasoning_effort": str(values.get("reasoningEffort", "")),
            }
            self.profiles = [item for item in self.profiles if item.get("id") != profile_id]
            self.profiles.append(profile)
            if values.get("use"):
                self.active_id = profile_id
                self.config = ModelConfig(**{key: profile[key] for key in asdict(self.config)})
            self._save()
            logger.info("model_profile_saved profile_id=%s activated=%s", profile_id, bool(values.get("use")))
            return self._public_profile(profile)

    async def activate(self, profile_id: str) -> bool:
        """启用指定模型档案；不存在时返回 False。"""
        async with self._lock:
            profile = next((item for item in self.profiles if item.get("id") == profile_id), None)
            if not profile:
                return False
            self.active_id = profile_id
            self.config = ModelConfig(**{key: profile[key] for key in asdict(self.config)})
            self._save()
            logger.info("model_profile_activated profile_id=%s model=%s", profile_id, self.config.model)
            return True

    async def delete(self, profile_id: str) -> None:
        """删除指定模型档案，并清理对应激活标记。"""
        async with self._lock:
            self.profiles = [item for item in self.profiles if item.get("id") != profile_id]
            if self.active_id == profile_id:
                self.active_id = ""
            self._save()
            logger.info("model_profile_deleted profile_id=%s", profile_id)
