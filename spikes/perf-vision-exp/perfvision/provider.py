from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import requests

from .questions import Question


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


@dataclass
class ChatResult:
    text: str
    usage: Usage
    latency_ms: float


class ProviderError(RuntimeError):
    pass


class BaseProvider:
    name: str = "base"

    def complete(
        self, messages: list[dict], question: "Question | None" = None
    ) -> ChatResult:
        raise NotImplementedError


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in ("text", "input_text", "output_text"):
                    parts.append(str(item.get("text") or ""))
                elif "text" in item:
                    parts.append(str(item.get("text") or ""))
        return "\n".join(part for part in parts if part)
    return str(content)


def _messages_text(messages: list[dict]) -> str:
    chunks: list[str] = []
    for message in messages:
        chunks.append(_content_text(message.get("content")))
    return "\n".join(chunks)


def _format_expected(question: Question | None) -> str:
    if question is None:
        return ""
    expected = question.expected
    if isinstance(expected, (list, tuple)):
        return ", ".join(str(item) for item in expected)
    if isinstance(expected, bool):
        return str(expected)
    if isinstance(expected, float):
        if expected.is_integer():
            return str(int(expected))
        return f"{expected:g}"
    if isinstance(expected, int):
        return str(expected)
    return str(expected)


class MockProvider(BaseProvider):
    name = "mock"

    def complete(
        self, messages: list[dict], question: "Question | None" = None
    ) -> ChatResult:
        combined = _messages_text(messages)
        has_detail = "DETAIL_RESULT" in combined
        if question is not None and question.detail_ref and not has_detail:
            text = f"CALL detail {question.detail_ref}"
        else:
            text = f"ANSWER: {_format_expected(question)}"
        prompt_tokens = max(1, len(combined) // 4) if combined else 0
        completion_tokens = len(text) // 4
        usage = Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )
        return ChatResult(text=text, usage=usage, latency_ms=0.1)


class OpenAICompatibleProvider(BaseProvider):
    name = "openai"

    def __init__(
        self,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 120.0,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> None:
        key = api_key or os.environ.get("OPENAI_API_KEY") or os.environ.get(
            "PERFEXP_API_KEY"
        )
        if not key or not str(key).strip():
            raise ProviderError(
                "缺少 API key：请设置环境变量 OPENAI_API_KEY 或 PERFEXP_API_KEY。"
            )
        url = (
            base_url
            or os.environ.get("OPENAI_BASE_URL")
            or os.environ.get("PERFEXP_BASE_URL")
            or "https://api.openai.com/v1"
        )
        self.model = model
        self.base_url = str(url).rstrip("/")
        self._api_key = str(key).strip()
        self.timeout = float(timeout)
        self.temperature = float(temperature)
        self.max_tokens = max_tokens

    def complete(
        self, messages: list[dict], question: "Question | None" = None
    ) -> ChatResult:
        endpoint = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if self.max_tokens is not None:
            payload["max_tokens"] = int(self.max_tokens)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        started = time.perf_counter()
        try:
            response = requests.post(
                endpoint,
                json=payload,
                headers=headers,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ProviderError(f"调用模型接口失败（{endpoint}）：{exc}") from exc
        latency_ms = (time.perf_counter() - started) * 1000.0

        if response.status_code >= 400:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    error = body.get("error")
                    if isinstance(error, dict):
                        detail = str(error.get("message") or "")
                    elif error:
                        detail = str(error)
                    detail = detail or str(body.get("message") or "")
            except Exception:
                detail = (response.text or "")[:300]
            suffix = f"：{detail}" if detail else ""
            raise ProviderError(
                f"模型接口返回 HTTP {response.status_code} 错误（{endpoint}）{suffix}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"模型接口返回了非 JSON 响应（{endpoint}）：{(response.text or '')[:200]}"
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError("模型接口响应格式异常：顶层不是 JSON 对象。")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("模型接口响应缺少 choices。")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict) or "content" not in message:
            raise ProviderError("模型接口响应缺少 choices[0].message.content。")
        text = _content_text(message.get("content"))
        usage_data = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = int(usage_data.get("prompt_tokens") or 0)
        completion_tokens = int(usage_data.get("completion_tokens") or 0)
        total_tokens = int(
            usage_data.get("total_tokens") or (prompt_tokens + completion_tokens)
        )
        return ChatResult(
            text=text,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
            ),
            latency_ms=latency_ms,
        )
