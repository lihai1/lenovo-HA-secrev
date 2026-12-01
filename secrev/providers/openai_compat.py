"""OpenAI-compatible provider: streaming SSE, tool-call delta assembly, budget abort.

Covers Ollama (/v1), OpenRouter, OpenAI, Gemini's OpenAI-compatible endpoint, vLLM,
LM Studio (ADR-0004). Retries are NOT handled here — ProviderError is raised and
RetryPolicy decides (SPEC §3.3).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .base import ChatRequest, ChatResponse, ProviderError, RawToolCall, TokenMeter, Usage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FreeModelDailyQuota:
    """OpenRouter `GET /key` free-model daily window (UTC reset)."""

    used: int
    limit: int
    remaining: int


_GENERATION_COUNTER_LOCK = threading.Lock()
_GENERATION_COUNTERS: dict[str, int] = {}


def _next_generation_index(host: str) -> int:
    with _GENERATION_COUNTER_LOCK:
        _GENERATION_COUNTERS[host] = _GENERATION_COUNTERS.get(host, 0) + 1
        return _GENERATION_COUNTERS[host]


def clear_generation_counters() -> None:
    """Test hook: reset process-wide generation POST counters."""
    with _GENERATION_COUNTER_LOCK:
        _GENERATION_COUNTERS.clear()


class OpenAICompatProvider:
    name = "openai-compatible"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        connect_timeout: float = 10.0,
        read_timeout: float = 300.0,
        extra_headers: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
        transport: httpx.BaseTransport | None = None,
        fallback_models: list[str] | None = None,
    ) -> None:
        self.model = model
        self._extra_body = dict(extra_body or {})
        unsupported = set(self._extra_body) - {"temperature", "top_p", "reasoning", "response_format"}
        if unsupported:
            raise ValueError(f"unsupported request overrides: {sorted(unsupported)}")
        self.fallback_models = list(fallback_models or [])
        self._rotation = 0
        self._advance_rotation = False
        self.generation_requests = 0
        self._generation_host = base_url.split("://", 1)[-1].split("/", 1)[0] or "unknown"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.update(extra_headers or {})
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=30.0, pool=10.0),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _models_array(self) -> list[str]:
        """Fallback window for this call (ADR-0021, error-driven rotation amendment).

        OpenRouter caps the `models` array at 3 entries, so each LLM turn sends
        [primary, one rotating free model, catch-all router]. The rotating slot
        advances only after a retryable failure that did not consume a request
        rate-limit counter (5xx/timeout/connect); rate-limited attempts are
        quota-consuming and successful turns keep the same window."""
        if not self.fallback_models:
            return []
        catch_all = "openrouter/free"
        pool = [m for m in self.fallback_models if m != self.model and m != catch_all]
        rotating: list[str] = []
        if pool:
            rotating = [pool[self._rotation % len(pool)]]
        window = [self.model, *rotating]
        if catch_all in self.fallback_models:
            window.append(catch_all)
        return list(dict.fromkeys(window))[:3]

    def _note_failure_for_rotation(self, retryable: bool, rate_limited: bool) -> None:
        if retryable and not rate_limited:
            self._advance_rotation = True

    def _build_chat_body(self, req: ChatRequest) -> dict[str, Any]:
        """Keep transport serialization separate from streaming and accounting."""
        body: dict[str, Any] = {
            "model": self.model,
            "messages": req.messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in req.tools
            ],
            "tool_choice": "auto",
            "max_tokens": req.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        models_array = self._models_array()
        if models_array:
            body["models"] = models_array
            body["route"] = "fallback"
        body.update(self._extra_body)
        return body

    def chat(self, req: ChatRequest, on_token: TokenMeter) -> ChatResponse:
        if self._advance_rotation:
            self._rotation += 1
            self._advance_rotation = False
        # stream=True on send is essential: a buffered post makes abort too late.
        body = self._build_chat_body(req)
        start = time.monotonic()
        self.generation_requests += 1
        process_post = _next_generation_index(self._generation_host)
        prompt_sha = hashlib.sha256(json.dumps(req.messages, ensure_ascii=False).encode()).hexdigest()[:16]
        transport_metadata = {
            "generation_index": process_post,
            "provider_generation_index": self.generation_requests,
            "prompt_sha256": prompt_sha,
        }
        logger.info(
            "OpenRouter generation dispatch: process_post=%d run_post=%d host=%s model=%s "
            "fallback_window=%s prompt_sha256=%s max_tokens=%d stream=true",
            process_post,
            self.generation_requests,
            self._generation_host,
            self.model,
            self._models_array(),
            prompt_sha,
            req.max_tokens,
        )
        try:
            request = self._client.build_request("POST", "/chat/completions", json=body)
            resp = self._client.send(request, stream=True)
        except httpx.ConnectError as e:
            self._note_failure_for_rotation(retryable=True, rate_limited=False)
            raise ProviderError(f"connect failed: {e}", status=0, retryable=True, metadata=transport_metadata) from e
        except httpx.TimeoutException as e:
            self._note_failure_for_rotation(retryable=True, rate_limited=False)
            raise ProviderError(f"timeout: {e}", status=0, retryable=True, metadata=transport_metadata) from e
        logger.info(
            "OpenRouter generation response headers: process_post=%d run_post=%d status=%d "
            "elapsed=%.3fs content_type=%s rate_limit=%s",
            process_post,
            self.generation_requests,
            resp.status_code,
            (time.monotonic() - start),
            resp.headers.get("content-type"),
            _extract_rate_limit("", resp.headers),
        )
        if resp.status_code >= 400:
            try:
                resp.read()
            finally:
                resp.close()
            retry_after = resp.headers.get("retry-after")
            retryable = resp.status_code == 429 or resp.status_code >= 500
            message = f"HTTP {resp.status_code}: {resp.text[:500]}"
            rate_limit = None
            if resp.status_code == 429:
                rate_limit = _extract_rate_limit(resp.text, resp.headers)
                retryable, message = _classify_rate_limit(resp.text, message)
            self._note_failure_for_rotation(retryable, rate_limited=resp.status_code == 429 or rate_limit is not None)
            metadata = dict(transport_metadata)
            if rate_limit:
                metadata["rate_limit"] = rate_limit
            raise ProviderError(
                message,
                status=resp.status_code,
                retry_after=_parse_retry_after(retry_after),
                retryable=retryable,
                metadata=metadata,
            )
        response = self._consume_stream(resp, on_token, start, transport_metadata)
        response.raw.update(transport_metadata)
        return response

    def _consume_stream(
        self,
        resp: httpx.Response,
        on_token: TokenMeter,
        start: float,
        transport_metadata: dict[str, Any],
    ) -> ChatResponse:
        text_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}
        reasoning_details: list[Any] = []
        reasoning_text: str | None = None
        usage = Usage(estimated=True)
        finish_reason = "stop"
        streamed_bytes = 0
        served_model: str | None = None
        stream_completed = False
        first_chunk_logged = False
        try:
            try:
                for line in resp.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        stream_completed = True
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue  # tolerate keep-alive/comment lines; recorded via raw
                    if not first_chunk_logged:
                        first_chunk_logged = True
                        logger.info(
                            "OpenRouter generation first chunk: process_post=%d run_post=%d elapsed=%.3fs "
                            "served_model=%s",
                            transport_metadata.get("generation_index"),
                            transport_metadata.get("provider_generation_index"),
                            time.monotonic() - start,
                            chunk.get("model"),
                        )
                    stream_err = chunk.get("error")
                    if stream_err:  # OpenRouter can fail mid-stream after a 200 header
                        code = stream_err.get("code")
                        status = int(code) if str(code).isdigit() else 0
                        retryable = status == 429 or status >= 500
                        message = f"mid-stream error: {stream_err.get('message', stream_err)}"
                        rate_limit = None
                        if status == 429:
                            rate_limit = _extract_rate_limit(json.dumps(stream_err), {})
                            retryable, message = _classify_rate_limit(json.dumps(stream_err), message)
                        self._note_failure_for_rotation(retryable, rate_limited=status == 429 or rate_limit is not None)
                        metadata = dict(transport_metadata)
                        if rate_limit:
                            metadata["rate_limit"] = rate_limit
                        raise ProviderError(message, status=status, retryable=retryable, metadata=metadata)
                    if chunk.get("model"):
                        served_model = chunk["model"]
                    usage = _merge_usage(usage, chunk.get("usage"))
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if choices[0].get("finish_reason"):
                        finish_reason = choices[0]["finish_reason"]
                    content = delta.get("content")
                    # Meter every generated channel, including arguments/reasoning.
                    chunk_bytes = len(json.dumps(delta, ensure_ascii=False).encode("utf-8")) if delta else 0
                    streamed_bytes += chunk_bytes
                    if chunk_bytes and on_token(chunk_bytes) is False:
                        return ChatResponse(
                            text=None,
                            usage=Usage(usage.prompt_tokens, streamed_bytes, estimated=True),
                            finish_reason="aborted",
                            latency_ms=_ms(start),
                            raw={"aborted": True},
                            model=served_model,
                        )
                    if content:
                        text_parts.append(content)
                    rd = delta.get("reasoning_details")
                    if rd:
                        reasoning_details.extend(rd if isinstance(rd, list) else [rd])
                    rt = delta.get("reasoning")
                    if isinstance(rt, str) and rt:
                        reasoning_text = (reasoning_text or "") + rt
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
            finally:
                resp.close()
        except httpx.TimeoutException as e:
            raise ProviderError(f"stream timeout: {e}", status=0, retryable=True) from e
        except httpx.HTTPError as e:
            raise ProviderError(f"stream error: {e}", status=0, retryable=True) from e

        if not stream_completed:
            raise ProviderError("stream ended before [DONE]; usage may be incomplete", retryable=True)

        calls = [
            RawToolCall(id=slot["id"] or f"call_{i}", name=slot["name"], arguments=slot["arguments"])
            for i, slot in sorted(tool_calls.items())
        ]
        if usage.completion_tokens == 0 and (text_parts or calls):
            usage = Usage(usage.prompt_tokens, streamed_bytes, estimated=True)
        reasoning: dict[str, Any] | None = None
        if reasoning_details:
            reasoning = {"reasoning_details": reasoning_details}
        elif reasoning_text:
            reasoning = {"reasoning": reasoning_text}
        return ChatResponse(
            text="".join(text_parts) or None,
            tool_calls=calls,
            usage=usage,
            finish_reason="tool_calls" if calls else finish_reason,
            latency_ms=_ms(start),
            raw={"model": served_model or self.model, "streamed_bytes": streamed_bytes},
            model=served_model,
            reasoning=reasoning,
        )

    def fetch_models_catalog(self) -> list[dict]:
        """GET /models with a 6h in-memory cache (ADR-0021 discovery + pricing).

        One cached call serves the free-guard, discovery, and pricing lookup.
        Raises ProviderError (retryable) on transport/parse failure."""
        cached = _CATALOG_CACHE.get(self._client.base_url.host)
        if cached and time.monotonic() - cached[0] < _CATALOG_TTL_S:
            return cached[1]
        try:
            resp = self._client.get("/models")
            resp.raise_for_status()
            models = resp.json().get("data", [])
        except (httpx.HTTPError, ValueError) as e:
            raise ProviderError(f"could not fetch /models: {e}", status=0, retryable=True) from e
        _CATALOG_CACHE[self._client.base_url.host] = (time.monotonic(), models)
        return models

    def fetch_free_model_daily_quota(self) -> FreeModelDailyQuota:
        """GET /key free_model_daily_requests (ADR-0025 authoritative daily usage).

        This is account/key metadata, not a generation request, and therefore does
        not consume the free-model request quota. Raises ProviderError on transport
        or shape failure; callers treat it as observability-only."""
        try:
            resp = self._client.get("/key")
            resp.raise_for_status()
            data = resp.json().get("data") or {}
            values = data.get("free_model_daily_requests") or {}
            return FreeModelDailyQuota(int(values["used"]), int(values["limit"]), int(values["remaining"]))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as e:
            raise ProviderError(f"could not fetch /key free-model quota: {e}", status=0, retryable=True) from e

    def model_pricing(self, model_id: str, catalog: list[dict]) -> tuple[float, float] | None:
        """(prompt, completion) $/token for model_id from the catalog, or None."""
        entry = next((m for m in catalog if m.get("id") == model_id), None)
        if entry is None:
            return None
        pricing = entry.get("pricing") or {}
        try:
            values = float(pricing["prompt"]), float(pricing["completion"])
            if not all(math.isfinite(value) and value >= 0 for value in values):
                return None
            # Fixed/request/image charges are not represented by the token ledger.
            if any(
                float(value) != 0
                for key, value in pricing.items()
                if key not in {"prompt", "completion", "input_cache_read", "input_cache_write"}
            ):
                return None
            return values
        except (KeyError, TypeError, ValueError):
            return None

    def verify_model_free(self) -> tuple[str, str]:
        """Check OpenRouter pricing for self.model (ADR-0018 free-only guard).

        Returns (status, detail) with status in {"free", "paid", "unknown"}.
        Missing/unparseable pricing counts as paid (safe default).
        """
        try:
            catalog = self.fetch_models_catalog()
        except ProviderError as e:
            return "unknown", str(e)
        pricing = self.model_pricing(self.model, catalog)
        if pricing is None:
            return "unknown", f"model {self.model!r} not found in /models or unparseable pricing"
        prompt, completion = pricing
        if prompt == 0 and completion == 0:
            return "free", "prompt and completion pricing are both $0"
        return "paid", f"pricing prompt=${prompt}/token, completion=${completion}/token"

    def discover_free_models(self) -> list[str] | None:
        """Free text->text chat models from the catalog (ADR-0021), or None on failure.

        Filter: :free slug or $0/$0 pricing; output modality must be text (excludes
        embeddings/rerank/audio); known non-chat ids are excluded by modality alone."""
        try:
            catalog = self.fetch_models_catalog()
        except ProviderError:
            return None
        found: list[str] = []
        for entry in catalog:
            model_id = entry.get("id") or ""
            pricing = entry.get("pricing") or {}
            try:
                free = model_id.endswith(":free") or (
                    float(pricing.get("prompt", "1")) == 0 and float(pricing.get("completion", "1")) == 0
                )
            except (TypeError, ValueError):
                free = False
            if not free:
                continue
            arch = entry.get("architecture") or {}
            outputs = arch.get("output_modalities") or (
                [arch.get("modality", "").split("->")[-1]] if arch.get("modality") else []
            )
            if outputs != ["text"]:  # chat models only — excludes text+audio (music) etc.
                continue
            found.append(model_id)
        return found


def _merge_usage(acc: Usage, u: dict[str, Any] | None) -> Usage:
    if not u:
        return acc
    return Usage(
        prompt_tokens=u.get("prompt_tokens", acc.prompt_tokens),
        completion_tokens=u.get("completion_tokens", acc.completion_tokens),
        estimated="prompt_tokens" not in u or "completion_tokens" not in u,
    )


# Beyond this horizon a rate limit is quota exhaustion, not a transient window:
# the retry policy cannot plausibly outlast it, so failing fast is the honest answer.
RATE_LIMIT_RETRY_HORIZON_S = 120.0


def _extract_rate_limit(body_text: str, headers: Any) -> dict[str, Any] | None:
    """Extract OpenRouter rate-limit fields from error metadata and/or HTTP headers.

    Successful generation responses normally omit these headers; 429 bodies carry
    them under `error.metadata.headers`. Returns None when no field is present."""
    try:
        err = json.loads(body_text).get("error", {}) if body_text else {}
    except (json.JSONDecodeError, AttributeError, TypeError):
        err = {}
    metadata = err.get("metadata") or {}
    metadata_headers = metadata.get("headers") or {}

    def pick(name: str) -> str | None:
        return metadata_headers.get(name) or headers.get(name)

    values: dict[str, Any] = {}
    for source, target in (("X-RateLimit-Limit", "limit"), ("X-RateLimit-Remaining", "remaining")):
        raw = pick(source)
        if raw is not None and str(raw).lstrip("-").isdigit():
            values[target] = int(raw)
    reset_raw = pick("X-RateLimit-Reset")
    if reset_raw is not None and str(reset_raw).isdigit():
        reset_ms = int(reset_raw)
        values["reset_ms"] = reset_ms
        values["reset_iso"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(reset_ms / 1000))
    if metadata.get("limit_source"):
        values["limit_source"] = metadata["limit_source"]
    return values or None


def _classify_rate_limit(body_text: str, message: str) -> tuple[bool, str]:
    """Inspect a 429 body for OpenRouter's X-RateLimit-Reset metadata (ms epoch).

    Returns (retryable, message): reset within the horizon -> stay retryable;
    reset beyond it -> non-retryable with explicit wait-for-reset guidance."""
    details = _extract_rate_limit(body_text, {})
    wait_s = None
    if details and "reset_ms" in details:
        wait_s = details["reset_ms"] / 1000 - time.time()
    if wait_s is None or wait_s <= RATE_LIMIT_RETRY_HORIZON_S:
        return True, message
    reset_iso = details["reset_iso"]
    hours = wait_s / 3600
    guidance = (
        f"rate-limit quota exhausted; resets at {reset_iso} (in ~{hours:.1f}h) — "
        "wait for the reset or raise the account limit"
    )
    return False, f"{message} [{guidance}]"


_CATALOG_TTL_S = 6 * 3600.0
_CATALOG_CACHE: dict[str, tuple[float, list[dict]]] = {}


def clear_models_catalog_cache() -> None:
    """Test hook: drop the in-memory /models cache (keyed by host)."""
    _CATALOG_CACHE.clear()


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return None  # HTTP-date form: let RetryPolicy use its default backoff


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
