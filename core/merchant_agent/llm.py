"""LLM 接入层：与具体模型解耦的协议 + OpenAI 兼容流式客户端 + 可重试退避。

DeepSeek / 通义千问 / Ollama / OpenAI 都讲 OpenAI 兼容协议，换模型只改环境变量：
`OPENAI_BASE_URL`、`OPENAI_API_KEY`、`MERCHANT_LLM_MODEL`，代码不动。

Chunk 契约（与 Agent 循环对齐）：
- `{"text": str}`：增量文本
- `{"tool_calls": [{"id", "name", "arguments"(dict)}]}`：一轮结束时聚合出的工具调用
"""

import asyncio
import json
import os
from typing import AsyncIterator, Protocol, runtime_checkable

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError

__all__ = ["LLMClient", "OpenAIChatClient", "RETRYABLE", "with_retry"]

# 网络抖动、服务端限流都可重试；4xx 参数错误等不可重试，直接抛给调用方。
RETRYABLE = (APITimeoutError, RateLimitError, APIConnectionError)


async def with_retry(factory, attempts: int = 3, base_delay: float = 0.5,
                     retry_on: tuple = RETRYABLE):
    """对可重试异常做指数退避（0.5s → 1s → 2s）。

    `factory` 是无参可调用对象，每次尝试都重新调用它——`chat.completions.create()`
    返回协程且只能 await 一次，必须「一次尝试一个全新协程」。
    """
    delay = base_delay
    for i in range(attempts):
        try:
            return await factory()
        except retry_on:
            if i == attempts - 1:
                raise
            await asyncio.sleep(delay)
            delay *= 2


@runtime_checkable
class LLMClient(Protocol):
    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        ...


class OpenAIChatClient:
    """OpenAI 兼容客户端：DeepSeek / 通义千问 / Ollama / OpenAI 通用。

    底层 `AsyncOpenAI` 延迟到首次请求时构建：导入模块或装配依赖都不要求
    环境变量已就绪，测试可以在没有 `.env` 的情况下构造本对象。

    重试与超时策略由本模块独占：底层 SDK 关闭自带重试（`max_retries=0`）并固定
    `timeout=60.0`，因此 `with_retry` 的 3 次尝试是唯一的重试来源，实际尝试次数
    不会因为「SDK 内部重试 × 上层重试」被叠加放大。
    """

    def __init__(self, model: str | None = None, api_key: str | None = None,
                 base_url: str | None = None):
        self.model = model or os.getenv("MERCHANT_LLM_MODEL") or "deepseek-chat"
        self._api_key = api_key
        self._base_url = base_url
        self._client: AsyncOpenAI | None = None

    def _ensure_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self._api_key or os.getenv("OPENAI_API_KEY"),
                base_url=self._base_url or os.getenv("OPENAI_BASE_URL"),
                # SDK 自带重试会和 with_retry 叠加（3 × 3 次），关掉它让重试策略只有一处；
                # 显式超时替代 SDK 默认的 600s，避免一次挂起拖垮上层的三次退避预算。
                max_retries=0,
                timeout=60.0,
            )
        return self._client

    async def stream_chat(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[dict]:
        client = self._ensure_client()
        params: dict = {"model": self.model, "messages": messages, "stream": True}
        # 空工具列表时整键省略：部分 OpenAI 兼容服务会把 "tools": null 判为非法参数
        if tools:
            params["tools"] = tools
        stream = await with_retry(lambda: client.chat.completions.create(**params))
        acc: dict[int, dict] = {}
        try:
            async for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta
                if delta.content:
                    yield {"text": delta.content}
                for tc in delta.tool_calls or []:
                    slot = acc.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                    if tc.id:
                        slot["id"] = tc.id
                    if tc.function and tc.function.name:
                        slot["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        slot["arguments"] += tc.function.arguments
        finally:
            # 调用方提前退出（break / 异常）时必须释放底层 HTTP 响应；
            # 假流可能不带 close，故按能力探测而不是硬编码调用。
            close = getattr(stream, "close", None)
            if close is not None:
                await close()
        if acc:
            calls = []
            for i, (_, slot) in enumerate(sorted(acc.items())):
                try:
                    args = json.loads(slot["arguments"] or "{}")
                # 参数字符串哪怕不是合法 JSON 也只是这一个调用的参数降级为空对象：
                # 超长整数字面量抛 ValueError、极深嵌套抛 RecursionError，都会让整轮
                # 报废。JSONDecodeError 本就是 ValueError 子类，旧分支一并被覆盖。
                except (ValueError, RecursionError):
                    args = {}
                # "null" / 列表 / 数字都是合法 JSON，但不是 dict；工具层只接受对象参数
                if not isinstance(args, dict):
                    args = {}
                # 部分兼容服务不下发 id：空的重复 id 会让严格端点在 assistant 消息与
                # tool 回复上判重失败，也让历史修复无法按 id 配对，故补一个稳定的合成 id。
                calls.append({"id": slot["id"] or f"call_{i}", "name": slot["name"],
                              "arguments": args})
            yield {"tool_calls": calls}
