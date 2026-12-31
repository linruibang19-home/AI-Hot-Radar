"""LLM client for content enrichment.

AHR-ARCH-200 §5 bounds LLM calls: 5s connect / 60s read, at most 2 attempts.
Defer 429s to routing instead of retrying immediately. AHR-SPEC-000 §8 allows one repair when
the response fails schema validation, after which the document becomes a dead
letter rather than being written as free text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, aclosing, suppress
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from pydantic import ValidationError

from ahr.processing.llm_protocol import (
    GenerationProtocol,
    GenerationRequest,
    GenerationStream,
    ProtocolError,
    build_generation_request,
    completion,
    provider_error_code,
)
from ahr.processing.llm_routing import GenerationCooldown
from ahr.processing.llm_standby import StandbyBudget, standby_purpose
from ahr.processing.schemas import (
    PROMPT_VERSION,
    REPAIR_PROMPT,
    SYSTEM_PROMPT,
    EnrichmentResult,
)
from ahr.provider_http import provider_verify

logger = logging.getLogger(__name__)

# Enough body to judge an article without paying for a whole paper.
MAX_BODY_CHARS = 6000

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

# Reasoning models emit their chain of thought inline, before the answer, and
# `response_format: {"type": "json_object"}` does not suppress it. Measured
# against MiniMax-M3 on 2026-08-29: with json_object set and `finish_reason:
# stop`, the content came back as
#
#     <think>The user wants a one-sentence summary...</think>\n\n{"summary":"..."}
#
# which is not valid JSON, so every `model_validate_json` in this codebase
# rejects it and the caller degrades to its no-model path. The provider is
# behaving reasonably — the block is genuinely part of the response — so the
# client strips it rather than each of the eight call sites learning to.
#
# Anchored to the start of the response on purpose. A model summarising an
# article *about* reasoning models can legitimately put the literal text
# "<think>" inside a JSON string field, and a global strip would corrupt it.
_REASONING_TAGS = ("think", "thinking", "reasoning")
_REASONING_PREFIX_RE = re.compile(
    rf"\A\s*<({'|'.join(_REASONING_TAGS)})\b[^>]*>.*?</\1\s*>\s*",
    re.DOTALL | re.IGNORECASE,
)
_REASONING_OPEN_RE = re.compile(
    rf"\A\s*<({'|'.join(_REASONING_TAGS)})\b[^>]*>",
    re.IGNORECASE,
)


def strip_reasoning_prefix(text: str) -> str:
    """Remove a leading `<think>…</think>` block from a model response.

    An *unterminated* opening tag means the token budget ran out mid-thought:
    there is no answer in the response at all. Returning the raw reasoning would
    hand the caller prose that fails validation with a confusing error; returning
    the empty string fails the same validation for the honest reason.
    """
    stripped = _REASONING_PREFIX_RE.sub("", text, count=1)
    if stripped != text:
        return stripped
    return "" if _REASONING_OPEN_RE.match(text) else text


class _ReasoningPrefixFilter:
    """`strip_reasoning_prefix` for a token stream.

    The opening tag routinely arrives split across deltas, so the filter holds
    back the first few characters until it knows whether a reasoning block is
    starting. Once past the decision the stream is forwarded untouched — the
    cost is a few characters of latency on the first token, not on every one.
    """

    # Longest opening tag is `<reasoning>`; the slack covers attributes.
    _MAX_PROBE = 32

    def __init__(self) -> None:
        self._buffer = ""
        self._state = "probing"

    def feed(self, piece: str) -> str:
        if self._state == "passthrough":
            return piece

        self._buffer += piece
        if self._state == "probing":
            candidate = self._buffer.lstrip()
            if not candidate:
                return ""
            match = _REASONING_OPEN_RE.match(self._buffer)
            if match:
                self._state = "inside"
                self._buffer = self._buffer[match.end() :]
            elif len(candidate) < self._MAX_PROBE and any(
                f"<{tag}".startswith(candidate.lower()[: len(tag) + 1]) for tag in _REASONING_TAGS
            ):
                # Still could become an opening tag; wait for more.
                return ""
            else:
                self._state = "passthrough"
                released, self._buffer = self._buffer, ""
                return released

        if self._state == "inside":
            for tag in _REASONING_TAGS:
                close = f"</{tag}"
                index = self._buffer.lower().find(close)
                if index == -1:
                    continue
                end = self._buffer.find(">", index)
                if end == -1:
                    return ""
                self._state = "passthrough"
                released = self._buffer[end + 1 :].lstrip()
                self._buffer = ""
                return released
        return ""

    def finish(self) -> str:
        """Flush whatever the filter is still holding when the stream ends."""
        if self._state == "probing":
            released, self._buffer = self._buffer, ""
            return released
        # `inside` at end of stream means the block never closed: no answer.
        self._buffer = ""
        return ""


class LlmUnavailableError(RuntimeError):
    """The provider could not be reached or is not configured.

    Distinct from a schema failure: the site must keep serving existing content
    when the model is down (AHR-ROADMAP-800 M2 acceptance).
    """

    def __init__(self, message: str, *, reason: str = "provider_unavailable") -> None:
        super().__init__(message)
        self.reason = reason


class StandbyDeferredError(LlmUnavailableError):
    """The generation may retry later without spending paid standby capacity."""


class _ProviderFailure(LlmUnavailableError):
    def __init__(
        self, message: str, *, cooldown: int = 0, reason: str = "provider_unavailable"
    ) -> None:
        super().__init__(message, reason=reason)
        self.cooldown = cooldown


class EnrichmentSchemaError(RuntimeError):
    """The model answered but the answer does not satisfy the contract."""


@dataclass(frozen=True)
class ModelSnapshot:
    name: str
    version: int | None
    prices: tuple[float | None, float | None, float | None]


@dataclass
class TokenUsage:
    """Actual usage reported by the provider, accumulated across attempts.

    Taken from the response rather than estimated from characters: tokenisation
    and prompt caching both make character counts a poor proxy for spend.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    attempts: int = 0
    latency_ms: int = 0
    model: ModelSnapshot | None = None
    _by_model: dict[ModelSnapshot, TokenUsage] = field(default_factory=dict, repr=False)

    def _sum(self, other: TokenUsage) -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cached_tokens += other.cached_tokens
        self.attempts += other.attempts
        self.latency_ms += other.latency_ms

    def merge(self, other: TokenUsage) -> None:
        """Add auxiliary work while preserving the model that generated the main result."""
        self._sum(other)
        for model, row in other._by_model.items():
            total = self._by_model.setdefault(model, TokenUsage())
            total._sum(row)
            if row.model is not None:
                total.model = model

    def account(self, model: ModelSnapshot, attempt: TokenUsage, *, completed: bool) -> None:
        if attempt.attempts:
            self._sum(attempt)
            row = self._by_model.setdefault(model, TokenUsage())
            row._sum(attempt)
            if completed:
                row.model = model
        if completed:
            self.model = model

    def rows(
        self, client: LlmClient, *, succeeded: bool = True
    ) -> list[tuple[ModelSnapshot, TokenUsage, bool]]:
        if not self._by_model:
            return [(_snapshot(client), self, succeeded)]
        return [
            (model, row, row.model is not None and (succeeded or model != self.model))
            for model, row in self._by_model.items()
        ]

    def add(self, payload: dict[str, Any] | None, *, elapsed_ms: int) -> None:
        self.attempts += 1
        self.latency_ms += elapsed_ms
        if not payload:
            return
        self.prompt_tokens += int(payload.get("prompt_tokens") or 0)
        self.completion_tokens += int(payload.get("completion_tokens") or 0)
        self.cached_tokens += int(payload.get("prompt_cache_hit_tokens") or 0)


@dataclass(frozen=True)
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    connect_timeout: float = 5.0
    read_timeout: float = 60.0
    max_attempts: int = 2
    temperature: float = 0.2
    model_config_version: int | None = None
    input_cny_per_million: float | None = None
    cached_input_cny_per_million: float | None = None
    output_cny_per_million: float | None = None
    protocol: GenerationProtocol = GenerationProtocol.CHAT
    total_timeout: float | None = None


def _http_error(status: int, *, stream: bool) -> str:
    kind = {
        401: "provider_auth_failed",
        402: "insufficient_balance",
        403: "provider_auth_failed",
        404: "provider_endpoint_not_found",
        429: "provider_rate_limited",
    }.get(status, "provider_unavailable" if status >= 500 else "provider_rejected")
    operation = "stream" if stream else "request"
    return f"provider rejected {operation}: {status} ({kind})"


_MINIMAX_COOLDOWNS = {
    1001: 30,
    1002: 60,
    1008: 300,
    1024: 30,
    1033: 30,
    2053: 300,
    2056: 300,
    2062: 60,
    2064: 30,
    2066: 30,
    2067: 300,
}


def _cooldown(*, status: int | None = None, code: int | None = None, retry_after: str = "") -> int:
    if status == 429:
        # An unfamiliar provider subcode must not disable HTTP rate limiting.
        delay = max(60, _MINIMAX_COOLDOWNS.get(code or 0, 0))
    elif code is not None:
        delay = _MINIMAX_COOLDOWNS.get(code, 0)
    elif status is not None and status >= 500:
        delay = 30
    else:
        delay = 0
    if delay and retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 6:
        delay = max(delay, min(int(retry_after), 7 * 24 * 60 * 60))
    return delay


def _response_failure(response: httpx.Response, *, minimax: bool, stream: bool) -> _ProviderFailure:
    code = None
    if minimax:
        with suppress(ValueError, httpx.ResponseNotRead):
            code = provider_error_code(response.json())
    message = _http_error(response.status_code, stream=stream)
    return _ProviderFailure(
        f"{message} (code {code})" if code is not None else message,
        reason=f"http_{response.status_code}",
        cooldown=_cooldown(
            status=response.status_code,
            code=code,
            retry_after=response.headers.get("retry-after", "").strip(),
        ),
    )


def _protocol_failure(exc: ProtocolError, *, minimax: bool) -> _ProviderFailure:
    code = exc.code if minimax else None
    return _ProviderFailure(
        f"{exc} (code {code})" if code is not None else str(exc),
        cooldown=_cooldown(code=code),
        reason=f"provider_{code}" if code is not None else exc.reason,
    )


def _strip_code_fence(text: str) -> str:
    """Models often wrap JSON in a markdown fence despite instructions."""
    match = _JSON_BLOCK_RE.search(text)
    return match.group(1) if match else text.strip()


def _drop_response_format_echo(text: str) -> str:
    """Remove this client's own `response_format` value echoed into the answer.

    Measured on production 2026-09-22: since 2026-09-10 deepseek-v4-flash
    intermittently appends `"type":"json_object"` — the value of the
    `response_format` parameter sent below — as an extra top-level key of an
    otherwise correct object (2 of 4 replays of one daily digest). A caller with
    a strict schema then throws away a good answer. Only that exact key/value is
    removed; any other unexpected field is left for the caller's schema to
    reject, which is the point of having a strict one.
    """
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    if not isinstance(parsed, dict) or parsed.get("type") != "json_object":
        return text
    del parsed["type"]
    return json.dumps(parsed, ensure_ascii=False)


class LlmClient:
    """Common generation client; business services are independent of the wire protocol."""

    def __init__(self, config: LlmConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self._config = config
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> LlmClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                verify=provider_verify(),
                timeout=httpx.Timeout(
                    connect=self._config.connect_timeout,
                    read=self._config.read_timeout,
                    write=self._config.read_timeout,
                    pool=self._config.connect_timeout,
                ),
                headers={
                    "Authorization": f"Bearer {self._config.api_key}",
                    "Content-Type": "application/json",
                },
            )
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _complete(
        self,
        messages: list[dict[str, str]],
        usage: TokenUsage,
        *,
        json_mode: bool = True,
        temperature: float | None = None,
    ) -> str:
        if self._client is None:
            raise RuntimeError("LlmClient must be used as an async context manager")

        request = self._request(
            messages, stream=False, json_mode=json_mode, temperature=temperature
        )
        last_error = _ProviderFailure("provider unavailable")
        for _attempt in range(self._config.max_attempts):
            started = time.monotonic()
            try:
                async with asyncio.timeout(self._config.total_timeout):
                    response = await self._client.post(
                        request.url, json=request.payload, follow_redirects=False
                    )
            except (httpx.HTTPError, TimeoutError):
                last_error = _ProviderFailure("provider network request failed", cooldown=30)
                usage.add(None, elapsed_ms=int((time.monotonic() - started) * 1000))
                continue

            status = response.status_code
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if status >= 300:
                last_error = _response_failure(response, minimax=request.strict, stream=False)
                usage.add(None, elapsed_ms=elapsed_ms)
                # A 429 must reach the shared cooldown before another attempt.
                if last_error.cooldown and status >= 500:
                    continue
                raise last_error

            try:
                body = response.json()
            except ValueError:
                usage.add(None, elapsed_ms=elapsed_ms)
                raise LlmUnavailableError("generation provider did not return JSON") from None
            try:
                content, counts = completion(self._config.protocol, body, strict=request.strict)
            except ProtocolError as exc:
                usage.add(None, elapsed_ms=elapsed_ms)
                raise _protocol_failure(exc, minimax=request.strict) from None
            usage.add(counts, elapsed_ms=elapsed_ms)
            content = strip_reasoning_prefix(content)
            return _drop_response_format_echo(content) if request.sent_json_format else content

        raise _ProviderFailure(
            f"llm unavailable after {self._config.max_attempts} attempts: {last_error}",
            cooldown=last_error.cooldown,
        )

    def _request(
        self,
        messages: list[dict[str, str]],
        *,
        stream: bool,
        json_mode: bool,
        temperature: float | None = None,
    ) -> GenerationRequest:
        try:
            return build_generation_request(
                self._config.base_url,
                self._config.model,
                self._config.protocol,
                messages,
                stream=stream,
                json_mode=json_mode,
                temperature=self._config.temperature if temperature is None else temperature,
            )
        except ProtocolError as exc:
            raise LlmUnavailableError(str(exc)) from None

    @property
    def model_name(self) -> str:
        return self._config.model

    @property
    def standby_model_name(self) -> str | None:
        return None

    @property
    def generation_route(self) -> tuple[str, dict[str, str | int | float | None]]:
        """Configuration of the primary route, without its credential."""
        return self._config.base_url, {
            "protocol": self._config.protocol.value,
            "temperature": self._config.temperature,
            "connect_timeout": self._config.connect_timeout,
            "read_timeout": self._config.read_timeout,
            "max_attempts": self._config.max_attempts,
            "total_timeout": self._config.total_timeout,
        }

    @property
    def model_config_version(self) -> int | None:
        return self._config.model_config_version

    @property
    def price_snapshot(self) -> tuple[float | None, float | None, float | None]:
        return (
            self._config.input_cny_per_million,
            self._config.cached_input_cny_per_million,
            self._config.output_cny_per_million,
        )

    async def summarize(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float | None = None,
    ) -> tuple[str, TokenUsage]:
        """Completion for narrative output or a caller-declared JSON contract.

        Narrative callers keep the default. RAG supplies a JSON schema in its
        prompt and opts in so compatible providers enforce the same contract at
        transport level; the downstream parser remains the final validator.
        """
        usage = TokenUsage()
        text = await self._complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            usage,
            json_mode=json_mode,
            temperature=temperature,
        )
        return text, usage

    async def stream_summarize(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        usage: TokenUsage,
        json_mode: bool = False,
    ) -> AsyncGenerator[str, None]:
        """`summarize`, delivered as it is produced.

        Yields content deltas as the provider sends them, with one exception: a
        leading reasoning block is filtered out, because it is not part of the
        answer under any caller's contract and this stream reaches a browser.
        Beyond that no interpretation happens here — what the deltas *mean*
        depends on the caller's contract with the model, and the RAG path has a
        strict one.

        Deliberately not retried. `_complete` can retry because a failed attempt
        produced nothing the caller has seen; here the first token has already
        left the building, and a retry would restart the answer from the
        beginning on top of one already partly on screen.
        """
        if self._client is None:
            raise RuntimeError("LlmClient must be used as an async context manager")

        request = self._request(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            stream=True,
            json_mode=json_mode,
        )
        started = time.monotonic()
        reasoning = _ReasoningPrefixFilter()
        wire = GenerationStream(self._config.protocol, strict=request.strict)
        emitted = False
        try:
            async with (
                asyncio.timeout(self._config.total_timeout),
                self._client.stream(
                    "POST", request.url, json=request.payload, follow_redirects=False
                ) as response,
            ):
                if response.status_code >= 300:
                    if request.strict:
                        # HTTP errors may carry the more specific MiniMax quota code in JSON.
                        body = bytearray()
                        async for part in response.aiter_bytes():
                            if len(body) + len(part) > 8192:
                                break
                            body.extend(part)
                        response = httpx.Response(
                            response.status_code, headers=response.headers, content=bytes(body)
                        )
                    raise _response_failure(response, minimax=request.strict, stream=True)
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip()
                if request.strict and content_type.lower() != "text/event-stream":
                    raise LlmUnavailableError("generation provider did not return an SSE stream")

                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        wire.end_of_stream_marker()
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        if request.strict:
                            raise ProtocolError(
                                "generation stream contained invalid JSON"
                            ) from None
                        continue
                    piece = wire.feed(chunk)
                    if piece and (visible := reasoning.feed(piece)):
                        emitted = emitted or bool(visible.strip())
                        yield visible
                    if wire.done:
                        break

                wire.finish()
                trailing = reasoning.finish()
                if request.strict and not (emitted or trailing.strip()):
                    raise ProtocolError("generation stream contained no visible text")
                if trailing:
                    yield trailing
        except ProtocolError as exc:
            raise _protocol_failure(exc, minimax=request.strict) from None
        except (httpx.HTTPError, TimeoutError):
            raise _ProviderFailure(
                "generation stream network request failed", cooldown=30, reason="network_error"
            ) from None
        finally:
            usage.add(wire.usage, elapsed_ms=int((time.monotonic() - started) * 1000))

    async def enrich(
        self, *, title: str, body_text: str, source_name: str, discovery_only: bool = False
    ) -> tuple[EnrichmentResult, TokenUsage]:
        """Structure one article, with a single repair attempt on schema failure.

        `discovery_only` means the article was refused and `body_text` is the
        feed's one-line summary (ADR-0013). The model is told so, because the
        system prompt's "2-4 句摘要" would otherwise invite it to pad a single
        sentence with things the publisher never said.
        """
        if discovery_only:
            user_prompt = (
                f"来源：{source_name}\n原标题：{title}\n\n"
                "注意：未取得正文，下面只是发布方在订阅源里写的一段简介。"
                "summary_zh 只复述这段简介，写 1-2 句，不得补充简介以外的任何信息，"
                "直接陈述内容，不要出现「简介称」「简介仅说明」之类的说法；"
                "quality_factors 按简介实际提供的信息量打分。\n\n"
                f"简介：\n{body_text[:MAX_BODY_CHARS]}"
            )
        else:
            user_prompt = (
                f"来源：{source_name}\n原标题：{title}\n\n正文：\n{body_text[:MAX_BODY_CHARS]}"
            )
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        usage = TokenUsage()
        raw = await self._complete(messages, usage)
        try:
            return EnrichmentResult.model_validate_json(_strip_code_fence(raw)), usage
        except (ValidationError, ValueError) as exc:
            # Python unbinds the `as` name when the except block exits, so the
            # message has to be captured here to survive into the repair turn.
            first_error = str(exc)
            logger.info("enrichment schema failed, attempting one repair: %s", first_error)

        messages.extend(
            [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": REPAIR_PROMPT.format(error=first_error[:400])},
            ]
        )
        repaired = await self._complete(messages, usage)
        try:
            return EnrichmentResult.model_validate_json(_strip_code_fence(repaired)), usage
        except (ValidationError, ValueError) as second_error:
            raise EnrichmentSchemaError(
                f"schema validation failed after one repair: {second_error}"
            ) from second_error


def _snapshot(client: LlmClient) -> ModelSnapshot:
    return ModelSnapshot(client.model_name, client.model_config_version, client.price_snapshot)


class FailoverLlmClient(LlmClient):
    """Keep caller contracts while routing an unpublished generation once if needed."""

    def __init__(
        self,
        primary: LlmClient,
        standby: LlmClient,
        cooldown: GenerationCooldown,
        budget: StandbyBudget,
    ) -> None:
        super().__init__(primary._config)
        self._primary = primary
        self._standby = standby
        self._cooldown = cooldown
        self._budget = budget
        self._stack = AsyncExitStack()

    @property
    def standby_model_name(self) -> str:
        return self._standby.model_name

    async def __aenter__(self) -> LlmClient:
        async with AsyncExitStack() as entering:
            entering.push_async_callback(self._cooldown.aclose)
            await entering.enter_async_context(self._primary)
            await entering.enter_async_context(self._standby)
            self._stack = entering.pop_all()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._stack.aclose()

    async def _reserve_standby(self) -> None:
        purpose = standby_purpose()
        if purpose is None:
            raise StandbyDeferredError("standby_deferred")
        if not await self._budget.reserve(purpose):
            raise StandbyDeferredError("standby_daily_budget_unavailable")

    async def _complete(
        self,
        messages: list[dict[str, str]],
        usage: TokenUsage,
        *,
        json_mode: bool = True,
        temperature: float | None = None,
    ) -> str:
        choice = await self._cooldown.choose()
        if choice.primary:
            attempt = TokenUsage()
            completed = False
            delay = 0
            try:
                result = await self._primary._complete(
                    messages, attempt, json_mode=json_mode, temperature=temperature
                )
                completed = True
                return result
            except _ProviderFailure as exc:
                delay = exc.cooldown
                if not delay:
                    raise
                logger.warning("primary generation paused: %s", exc)
            finally:
                usage.account(_snapshot(self._primary), attempt, completed=completed)
                await self._cooldown.finish(choice, delay=delay, recovered=completed)

        await self._reserve_standby()
        attempt = TokenUsage()
        completed = False
        try:
            result = await self._standby._complete(
                messages, attempt, json_mode=json_mode, temperature=temperature
            )
            completed = True
            return result
        finally:
            usage.account(_snapshot(self._standby), attempt, completed=completed)

    async def stream_summarize(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        usage: TokenUsage,
        json_mode: bool = False,
    ) -> AsyncGenerator[str, None]:
        choice = await self._cooldown.choose()
        if choice.primary:
            attempt = TokenUsage()
            emitted = completed = False
            delay = 0
            try:
                async with aclosing(
                    self._primary.stream_summarize(
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        usage=attempt,
                        json_mode=json_mode,
                    )
                ) as stream:
                    async for piece in stream:
                        emitted = True
                        yield piece
                completed = True
                return
            except _ProviderFailure as exc:
                delay = exc.cooldown
                if emitted or not delay:
                    raise
                logger.warning("primary generation stream paused: %s", exc)
            finally:
                usage.account(_snapshot(self._primary), attempt, completed=completed)
                await self._cooldown.finish(choice, delay=delay, recovered=completed)

        await self._reserve_standby()
        attempt = TokenUsage()
        completed = False
        try:
            async with aclosing(
                self._standby.stream_summarize(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    usage=attempt,
                    json_mode=json_mode,
                )
            ) as stream:
                async for piece in stream:
                    yield piece
            completed = True
        finally:
            usage.account(_snapshot(self._standby), attempt, completed=completed)


def _decrypt_credential(payload: str) -> str:
    """Open the AES-256-GCM envelope Core API wrote (V027).

    The master key stays in the environment on both sides, so a database dump
    without it decrypts to nothing. GCM is authenticated: a corrupted or
    tampered ciphertext raises here rather than producing plausible bytes that
    would then be sent to a provider as a credential.
    """
    import os
    from base64 import b64decode, urlsafe_b64decode

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    master = os.environ.get("LLM_CREDENTIAL_MASTER_KEY", "").strip()
    if not master:
        raise LlmUnavailableError("LLM_CREDENTIAL_MASTER_KEY is not set")
    try:
        key = b64decode(master)
    except Exception as exc:  # noqa: BLE001 - any decode failure is the same misconfiguration
        raise LlmUnavailableError("LLM_CREDENTIAL_MASTER_KEY is not valid base64") from exc
    if len(key) != 32:
        raise LlmUnavailableError("LLM_CREDENTIAL_MASTER_KEY must decode to 32 bytes")

    parts = payload.split(".", 2)
    if len(parts) != 3 or parts[0] != "v1":
        raise LlmUnavailableError("stored credential envelope is not recognised")
    try:
        # Base64url without padding, matching Java's getUrlEncoder().withoutPadding().
        nonce = urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        sealed = urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
        return AESGCM(key).decrypt(nonce, sealed, None).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - a wrong key and a bad envelope mean the same thing
        raise LlmUnavailableError("stored credential could not be decrypted") from exc


# What V027 seeds, and what the console writes back when an operator undoes a
# saved provider. Either field carrying it means "read the environment".
_ENVIRONMENT_MARKER = "env://LLM_BASE_URL"


def _provider_from_database(cursor: Any, env_base_url: str, env_api_key: str) -> tuple[str, str]:
    """The address and key to call with, preferring the stored ones.

    Falls back per field rather than all-or-nothing: V027 seeds the row pointing
    at the environment, so a deployment that has never used the console must
    behave exactly as it did before the migration — and an operator who resets
    the provider has to get that behaviour back, not a service that refuses to
    start because a column is null.
    """
    cursor.execute(
        """
        SELECT base_url, api_key_ciphertext
          FROM generation_provider_config
         WHERE singleton_key = 1
        """
    )
    row = cursor.fetchone()
    if row is None:
        return env_base_url, env_api_key

    stored_url, ciphertext = str(row[0] or ""), row[1]
    base_url = env_base_url if stored_url == _ENVIRONMENT_MARKER or not stored_url else stored_url
    api_key = env_api_key if ciphertext is None else _decrypt_credential(str(ciphertext))
    return base_url, api_key


def build_client_from_env() -> LlmClient:
    """Construct the generation client, using PostgreSQL in a running deployment.

    The model is a product setting and comes from PostgreSQL (ADR-0027). Since
    V027 the provider address and key do too, falling back to `LLM_BASE_URL` /
    `LLM_API_KEY` whenever the console has not overridden them — which is the
    state every existing deployment migrates into. `LLM_MODEL` remains only for
    isolated tests and tools that intentionally have no `DATABASE_URL`.
    """
    import os

    import psycopg

    base_url = os.environ.get("LLM_BASE_URL", "").strip()
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url and all(
        os.environ.get(name, "").strip()
        for name in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD")
    ):
        # Local/production Compose deliberately passes discrete values so a
        # password containing URL syntax cannot be truncated (ahr.config).
        from ahr.config import get_settings

        database_url = get_settings().database_url
    model = os.environ.get("LLM_MODEL", "").strip()
    fallback_key = os.environ.get("LLM_DEEPSEEK_FALLBACK_API_KEY", "").strip()
    fallback_model = (
        os.environ.get("LLM_DEEPSEEK_FALLBACK_MODEL", "").strip() or "deepseek-v4-flash"
    )
    try:
        protocol = GenerationProtocol(
            os.environ.get("LLM_API_PROTOCOL", "").strip() or GenerationProtocol.CHAT
        )
    except ValueError:
        raise LlmUnavailableError("unsupported LLM_API_PROTOCOL") from None

    def configured_fallback(url: str) -> bool:
        return bool(fallback_key) and url.rstrip("/") in {
            f"https://{host}{prefix}"
            for host in ("api.minimax.cn", "api.minimaxi.com", "api.minimax.io")
            for prefix in ("/v1", "/anthropic")
        }

    def create(primary: LlmConfig, rates: tuple[Any, ...] | None = None) -> LlmClient:
        if not configured_fallback(primary.base_url):
            return LlmClient(primary)
        if not fallback_model.startswith("deepseek-"):
            logger.warning("generation standby requires a DeepSeek model; standby disabled")
            return LlmClient(primary)
        if database_url and rates is None:
            logger.warning(
                "generation standby model missing from enabled catalog; standby disabled"
            )
            return LlmClient(primary)
        from ahr.config import get_settings

        fallback = LlmConfig(
            base_url="https://api.deepseek.com",
            api_key=fallback_key,
            model=fallback_model,
            max_attempts=1,
            total_timeout=70.0,
            model_config_version=primary.model_config_version,
            input_cny_per_million=float(rates[0]) if rates else None,
            cached_input_cny_per_million=float(rates[1]) if rates else None,
            output_cny_per_million=float(rates[2]) if rates else None,
        )
        namespace = str(primary.model_config_version or 0)
        settings = get_settings()
        cooldown = GenerationCooldown(settings.redis_url, namespace=namespace)
        return FailoverLlmClient(
            LlmClient(replace(primary, max_attempts=1, total_timeout=70.0)),
            LlmClient(fallback),
            cooldown,
            StandbyBudget(
                database_url,
                answer_limit=settings.llm_deepseek_fallback_answer_daily_requests,
                report_limit=settings.llm_deepseek_fallback_report_daily_requests,
            ),
        )

    if database_url:
        try:
            with (
                psycopg.connect(database_url, connect_timeout=5) as connection,
                connection.cursor() as cursor,
            ):
                # Provider first: the model query decides *which* model, this
                # decides where to send it and with what key.
                base_url, api_key = _provider_from_database(cursor, base_url, api_key)
                cursor.execute(
                    """
                    SELECT c.model_id, c.version,
                           m.input_cny_per_million,
                           m.cached_input_cny_per_million,
                           m.output_cny_per_million
                      FROM generation_model_config c
                      JOIN generation_model_catalog m ON m.model_id = c.model_id
                     WHERE c.singleton_key = 1 AND m.enabled
                    """
                )
                row = cursor.fetchone()
                rates = None
                if configured_fallback(base_url):
                    cursor.execute(
                        """
                        SELECT input_cny_per_million, cached_input_cny_per_million,
                               output_cny_per_million
                          FROM generation_model_catalog WHERE model_id=%s AND enabled
                        """,
                        (fallback_model,),
                    )
                    rates = cursor.fetchone()
        except psycopg.Error as exc:
            raise LlmUnavailableError(f"generation model setting unavailable: {exc}") from exc
        if row is None:
            raise LlmUnavailableError("generation model setting is missing or disabled")
        # Checked after the row is resolved, not before: since V027 the console
        # can supply both, so a deployment with no LLM_BASE_URL in its
        # environment is legitimate as long as the database carries one.
        if not (base_url and api_key):
            raise LlmUnavailableError(
                "no generation provider configured: set it in the console, "
                "or set LLM_BASE_URL and LLM_API_KEY"
            )
        model = str(row[0])
        return create(
            LlmConfig(
                base_url=base_url,
                api_key=api_key,
                model=model,
                protocol=protocol,
                model_config_version=int(row[1]),
                input_cny_per_million=float(row[2]),
                cached_input_cny_per_million=float(row[3]),
                output_cny_per_million=float(row[4]),
            ),
            rates,
        )

    if not (base_url and api_key):
        raise LlmUnavailableError("LLM_BASE_URL and LLM_API_KEY must both be set")
    if not model:
        raise LlmUnavailableError("LLM_MODEL must be set when DATABASE_URL is absent")

    return create(LlmConfig(base_url=base_url, api_key=api_key, model=model, protocol=protocol))


def prompt_version() -> str:
    return PROMPT_VERSION


def json_dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)
