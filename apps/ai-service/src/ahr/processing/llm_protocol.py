"""Request and wire format translation for the generation client."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit


class GenerationProtocol(StrEnum):
    CHAT = "chat_completions"
    MESSAGES = "anthropic_messages"
    RESPONSES = "openai_responses"


class ProtocolError(ValueError):
    """A safe failure reason, never built from an upstream body."""

    def __init__(
        self, message: str, *, code: int | None = None, reason: str = "protocol_error"
    ) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


_MINIMAX_HOSTS = frozenset({"api.minimax.cn", "api.minimaxi.com", "api.minimax.io"})
_MESSAGE_STOPS = frozenset({"end_turn", "stop_sequence"})


def _incomplete_message(stop: object) -> ProtocolError:
    reason = "max_tokens" if stop == "max_tokens" else "unexpected_stop"
    return ProtocolError("generation ended without a complete message", reason=reason)


@dataclass(frozen=True)
class GenerationRequest:
    url: str
    payload: dict[str, Any]
    strict: bool
    sent_json_format: bool = False


def build_generation_request(
    base_url: str,
    model: str,
    protocol: GenerationProtocol,
    messages: list[dict[str, str]],
    *,
    stream: bool,
    json_mode: bool,
    temperature: float,
) -> GenerationRequest:
    try:
        base = urlsplit(base_url)
    except ValueError:
        raise ProtocolError("invalid generation base URL") from None
    minimax = base.hostname in _MINIMAX_HOSTS
    strict = minimax or protocol != GenerationProtocol.CHAT
    if strict:
        prefix = "/anthropic" if protocol == GenerationProtocol.MESSAGES else "/v1"
        if (
            base.scheme != "https"
            or base.netloc.lower() not in _MINIMAX_HOSTS
            or base.path.removesuffix("/") != prefix
            or "?" in base_url
            or "#" in base_url
            or any(ch.isspace() or ord(ch) < 32 for ch in base_url)
        ):
            raise ProtocolError("expected an official MiniMax HTTPS base URL for this protocol")

    builder_base = base_url.rstrip("/")
    payload: dict[str, Any] = {"model": model, "stream": stream}
    if strict and json_mode:
        messages = [
            {"role": "system", "content": "Return only the requested JSON object."},
            *messages,
        ]

    use_low_effort = model in {"MiniMax-M4", "MiniMax-M3.1-Flash"}
    if protocol != GenerationProtocol.CHAT:
        instructions = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        turns = [m for m in messages if m["role"] != "system"]
        if protocol == GenerationProtocol.MESSAGES:
            payload.update(system=instructions, messages=turns, max_tokens=4096)
            if use_low_effort:
                payload["output_config"] = {"effort": "low"}
            return GenerationRequest(f"{builder_base}/v1/messages", payload, strict)

        payload.update(input=turns, instructions=instructions, store=False, max_output_tokens=4096)
        if use_low_effort:
            payload["reasoning"] = {"effort": "low"}
        return GenerationRequest(f"{builder_base}/responses", payload, strict)

    payload.update(messages=messages, temperature=temperature)
    if model.startswith("deepseek-v4-") and not strict:
        payload["thinking"] = {"type": "disabled"}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if strict:
        payload["reasoning_split"] = True
        payload["max_completion_tokens"] = 4096
        if use_low_effort:
            payload["reasoning_effort"] = "low"
    send_json = json_mode and not strict
    if send_json:
        payload["response_format"] = {"type": "json_object"}
    return GenerationRequest(f"{builder_base}/chat/completions", payload, strict, send_json)


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _number(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _text_blocks(blocks: object, allowed: str) -> str:
    return "".join(
        _str(block.get("text"))
        for item in _list(blocks)
        if (block := _dict(item)).get("type") == allowed
    )


def provider_error_code(body: object) -> int | None:
    data = _dict(body)
    error = _dict(data.get("error"))
    response = _dict(data.get("response"))
    for value in (
        _dict(data.get("base_resp")).get("status_code"),
        error.get("code"),
        error.get("status_code"),
        _dict(response.get("error")).get("code"),
    ):
        if type(value) is int and value:
            return value
        if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 5:
            code = int(value)
            if code:
                return code
    return {"rate_limit_error": 2062, "overloaded_error": 2064}.get(_str(error.get("type")))


def _assert_provider_ok(body: dict[str, Any]) -> None:
    code = provider_error_code(body)
    raw_code = _dict(body.get("base_resp")).get("status_code")
    if (
        code is not None
        or raw_code not in (None, 0)
        or body.get("error") is not None
        or body.get("type") == "error"
    ):
        raise ProtocolError("generation provider returned an error", code=code)


def normalize_usage(protocol: GenerationProtocol, raw: object) -> dict[str, int]:
    usage = _dict(raw)
    normalized: dict[str, int] = {}
    if protocol == GenerationProtocol.CHAT:
        if "prompt_tokens" in usage:
            normalized["prompt_tokens"] = _number(usage["prompt_tokens"])
        if "completion_tokens" in usage:
            normalized["completion_tokens"] = _number(usage["completion_tokens"])
        details = _dict(usage.get("prompt_tokens_details"))
        if "prompt_cache_hit_tokens" in usage or "cached_tokens" in details:
            normalized["prompt_cache_hit_tokens"] = _number(
                usage.get("prompt_cache_hit_tokens", details.get("cached_tokens"))
            )
        return normalized

    if "input_tokens" in usage:
        normalized["prompt_tokens"] = _number(usage["input_tokens"])
        if protocol == GenerationProtocol.MESSAGES:
            normalized["prompt_tokens"] += _number(usage.get("cache_creation_input_tokens"))
            normalized["prompt_tokens"] += _number(usage.get("cache_read_input_tokens"))
    if "output_tokens" in usage:
        normalized["completion_tokens"] = _number(usage["output_tokens"])
    if protocol == GenerationProtocol.MESSAGES and "cache_read_input_tokens" in usage:
        normalized["prompt_cache_hit_tokens"] = _number(usage["cache_read_input_tokens"])
    details = _dict(usage.get("input_tokens_details"))
    if protocol == GenerationProtocol.RESPONSES and "cached_tokens" in details:
        normalized["prompt_cache_hit_tokens"] = _number(details["cached_tokens"])
    return normalized


def completion(
    protocol: GenerationProtocol, body: object, *, strict: bool
) -> tuple[str, dict[str, int]]:
    data = _dict(body)
    _assert_provider_ok(data)
    if protocol == GenerationProtocol.MESSAGES:
        if _str(data.get("stop_reason")) not in _MESSAGE_STOPS:
            raise _incomplete_message(data.get("stop_reason"))
        text = _text_blocks(data.get("content"), "text")
    elif protocol == GenerationProtocol.RESPONSES:
        if data.get("status") != "completed":
            raise ProtocolError("generation response did not complete")
        text = "".join(
            _text_blocks(output.get("content"), "output_text")
            for item in _list(data.get("output"))
            if (output := _dict(item)).get("type") == "message"
        )
        text = text or _str(data.get("output_text"))
    else:
        choices = _list(data.get("choices"))
        choice = _dict(choices[0]) if choices else {}
        if strict and choice.get("finish_reason") != "stop":
            raise ProtocolError("generation ended without a complete answer")
        text = _str(_dict(choice.get("message")).get("content"))
    if not text.strip():
        raise ProtocolError("generation response contained no visible text")
    return text, normalize_usage(protocol, data.get("usage"))


class GenerationStream:
    """Maps SSE events to visible text and a single, cumulative usage record."""

    def __init__(self, protocol: GenerationProtocol, *, strict: bool) -> None:
        self.protocol = protocol
        self.strict = strict
        self.done = False
        self.usage: dict[str, int] = {}
        self._visible = False
        self._message_stop_ok = False
        self._chat_stop_ok = False

    def feed(self, frame: object) -> str:
        data = _dict(frame)
        _assert_provider_ok(data)
        event = data.get("type")
        text = ""
        if self.protocol == GenerationProtocol.MESSAGES:
            if event == "message_start":
                self._usage(_dict(data.get("message")).get("usage"))
            elif event == "content_block_start":
                block = _dict(data.get("content_block"))
                if block.get("type") == "text":
                    text = _str(block.get("text"))
            elif event == "content_block_delta":
                delta = _dict(data.get("delta"))
                if delta.get("type") == "text_delta":
                    text = _str(delta.get("text"))
            elif event == "message_delta":
                stop = _dict(data.get("delta")).get("stop_reason")
                if stop is not None:
                    self._message_stop_ok = _str(stop) in _MESSAGE_STOPS
                    if not self._message_stop_ok:
                        raise _incomplete_message(stop)
                self._usage(data.get("usage"))
            elif event == "message_stop":
                self.done = self._message_stop_ok
        elif self.protocol == GenerationProtocol.RESPONSES:
            if event in (
                "response.failed",
                "response.incomplete",
                "response.refusal.delta",
                "response.refusal.done",
            ):
                raise ProtocolError("generation response did not complete")
            if event == "response.output_text.delta":
                text = _str(data.get("delta"))
            elif event == "response.completed":
                response = _dict(data.get("response"))
                _assert_provider_ok(response)
                if response.get("status") != "completed":
                    raise ProtocolError("generation response did not complete")
                self._usage(response.get("usage"))
                self.done = True
        else:
            self._usage(data.get("usage"))
            for item in _list(data.get("choices")):
                choice = _dict(item)
                if self.strict and (stop := choice.get("finish_reason")) is not None:
                    if stop != "stop":
                        raise ProtocolError("generation ended without a complete answer")
                    self._chat_stop_ok = True
                text += _str(_dict(choice.get("delta")).get("content"))

        if text.strip():
            self._visible = True
        return text

    def end_of_stream_marker(self) -> None:
        if self.protocol == GenerationProtocol.CHAT:
            self.done = not self.strict or self._chat_stop_ok

    def finish(self) -> None:
        if self.strict and (not self.done or not self._visible):
            raise ProtocolError(
                "generation stream ended without a complete answer", reason="incomplete_stream"
            )

    def _usage(self, raw: object) -> None:
        self.usage.update(normalize_usage(self.protocol, raw))
