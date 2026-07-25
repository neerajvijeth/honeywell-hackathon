"""Thin wrappers around each LLM backend AEGIS can use, with the hard
discipline the spec requires: every call has a wall-clock timeout, one
self-repair retry with the error fed back, then callers MUST fall back to
RuleBasedController. This module never blocks the control loop — it either
returns validated args or raises LLMCallFailed quickly.

Two structured-output backends are provided, deliberately using DIFFERENT
underlying mechanisms, selected by app.config.LLM_PROVIDER as a hard switch
(NOT a fallback chain — see LLM_PROVIDER's config.py docstring for why an
automatic Groq-then-local chain was tried and removed):
  - call_structured / call_free_text — Groq, OpenAI-style forced
    tool-calling (tool_choice) / plain chat completion. Best decision
    quality, subject to Groq's rate limits.
  - call_structured_local / call_free_text_local — a local Ollama model,
    via Ollama's native /api/chat. call_structured_local uses a JSON-schema
    `format` constraint (grammar-constrained decoding), NOT tool-calling —
    tool-calling was tested against small local models (qwen2.5 3b/7b) and
    does not work reliably there; the model ignores the defined tool schema
    and invents unrelated argument keys. Schema-constrained generation
    (`format`) does reliably produce valid JSON *shape*. Zero API cost, zero
    external rate limit — the only real constraint is local compute, guarded
    by _ollama_semaphore below (app.config.OLLAMA_MAX_CONCURRENT_CALLS).
"""
import asyncio
import json
import logging

import httpx
from groq import Groq

from app.config import (
    GROQ_API_KEY,
    GROQ_MODEL_PRIMARY,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SECONDS,
    LOCAL_LLM_TIMEOUT_SECONDS,
    OLLAMA_BASE_URL,
    OLLAMA_MAX_CONCURRENT_CALLS,
    OLLAMA_MODEL,
)

logger = logging.getLogger("aegis.llm")

# Bounds concurrent in-flight requests to the local Ollama instance across
# ALL callers (agents, phrase_explanation, parse_command) process-wide — see
# OLLAMA_MAX_CONCURRENT_CALLS's config.py comment for why. Only wraps the
# Ollama code paths; Groq calls are ungated here (Groq's own rate limit is
# the real constraint there, handled per-key by GROQ_API_KEY_BY_ZONE).
_ollama_semaphore = asyncio.Semaphore(OLLAMA_MAX_CONCURRENT_CALLS)

# Keyed by api_key so each distinct key (e.g. a zone's own dedicated Groq
# key, see app.config.GROQ_API_KEY_BY_ZONE) gets its own cached client and
# therefore its own independent rate-limit bucket — a single shared client
# would work fine functionally, but caching per-key mirrors the real
# separation between orgs/quotas and avoids any risk of the SDK internally
# assuming one client == one account.
_clients: dict[str, Groq] = {}


class LLMCallFailed(Exception):
    pass


def _get_client(api_key: str) -> Groq | None:
    if not api_key:
        return None
    client = _clients.get(api_key)
    if client is None:
        # max_retries=0: the Groq SDK defaults to 2 automatic retries-with-
        # backoff on 429/5xx, transparent to call_structured's own retry loop
        # below. That doubled/tripled real request volume against the rate
        # limit without call_structured's LLM_MAX_RETRIES knowing about it —
        # empirically observed ~57 raw HTTP attempts/decision-tick against a
        # 9-base-call/tick (3 zones x 3 agents) budget. We already retry
        # deliberately with a corrective message; let that be the only retry.
        client = Groq(api_key=api_key, max_retries=0)
        _clients[api_key] = client
    return client


async def call_structured(
    *,
    system_prompt: str,
    user_prompt: str,
    tool_name: str,
    tool_description: str,
    schema: dict,
    model: str = GROQ_MODEL_PRIMARY,
    api_key: str = GROQ_API_KEY,
) -> dict:
    client = _get_client(api_key)
    if client is None:
        raise LLMCallFailed("no Groq API key configured")

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    tools = [{
        "type": "function",
        "function": {"name": tool_name, "description": tool_description, "parameters": schema},
    }]

    last_error = "unknown failure"
    for attempt in range(LLM_MAX_RETRIES + 1):
        try:
            response = await asyncio.wait_for(
                asyncio.to_thread(
                    client.chat.completions.create,
                    model=model,
                    messages=messages,
                    tools=tools,
                    tool_choice={"type": "function", "function": {"name": tool_name}},
                    temperature=0.2,
                ),
                timeout=LLM_TIMEOUT_SECONDS,
            )
            tool_calls = response.choices[0].message.tool_calls
            if not tool_calls:
                raise LLMCallFailed("model returned no tool call")
            return json.loads(tool_calls[0].function.arguments)
        except asyncio.TimeoutError:
            last_error = f"timed out after {LLM_TIMEOUT_SECONDS}s"
            logger.warning("LLM call timeout (attempt %d/%d): %s", attempt + 1, LLM_MAX_RETRIES + 1, tool_name)
            messages.append({"role": "user", "content": "Your previous call timed out. Respond immediately with the tool call."})
        except Exception as e:  # noqa: BLE001 — any failure here must degrade, never raise past this module's callers unhandled
            last_error = str(e)
            logger.warning("LLM call failed (attempt %d/%d): %s", attempt + 1, LLM_MAX_RETRIES + 1, e)
            messages.append({"role": "user", "content": f"Your previous response was invalid: {e}. Call the tool again with corrected arguments."})

    raise LLMCallFailed(last_error)


async def call_structured_local(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict,
    model: str = OLLAMA_MODEL,
) -> dict:
    """Same contract as call_structured (raises LLMCallFailed) but via
    Ollama's native /api/chat with a JSON-schema `format` constraint instead
    of tool-calling — see module docstring for why. No API key, no external
    network call, no rate limit; the only cost is local compute/latency.
    Uses LOCAL_LLM_TIMEOUT_SECONDS (not LLM_TIMEOUT_SECONDS) — see its
    definition in app/config.py for why local calls need more slack.
    Acquires _ollama_semaphore once for the whole call (initial attempt +
    retry), not per-attempt, so queueing time never counts against the
    per-attempt timeout."""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    last_error = "unknown failure"
    async with _ollama_semaphore:
        async with httpx.AsyncClient(base_url=OLLAMA_BASE_URL, timeout=LOCAL_LLM_TIMEOUT_SECONDS) as client:
            for attempt in range(LLM_MAX_RETRIES + 1):
                try:
                    response = await asyncio.wait_for(
                        client.post(
                            "/api/chat",
                            json={
                                "model": model,
                                "messages": messages,
                                "format": schema,
                                "stream": False,
                                "options": {"temperature": 0.2},
                            },
                        ),
                        timeout=LOCAL_LLM_TIMEOUT_SECONDS,
                    )
                    response.raise_for_status()
                    content = response.json().get("message", {}).get("content", "")
                    return json.loads(content)
                except (asyncio.TimeoutError, httpx.TimeoutException):
                    last_error = f"timed out after {LOCAL_LLM_TIMEOUT_SECONDS}s"
                    logger.warning("local LLM call timeout (attempt %d/%d)", attempt + 1, LLM_MAX_RETRIES + 1)
                    messages.append({"role": "user", "content": "Your previous response was too slow. Respond immediately with valid JSON matching the schema."})
                except Exception as e:  # noqa: BLE001 — must degrade, never raise past this module's callers unhandled
                    last_error = str(e)
                    logger.warning("local LLM call failed (attempt %d/%d): %s", attempt + 1, LLM_MAX_RETRIES + 1, e)
                    messages.append({"role": "user", "content": f"Your previous response was invalid: {e}. Respond again with corrected JSON matching the schema."})

    raise LLMCallFailed(last_error)


async def call_free_text(*, system_prompt: str, user_prompt: str, model: str, api_key: str = GROQ_API_KEY) -> str:
    """Used only for non-decision-affecting phrasing (Supervisor's plain-
    English explanation, Step 10's NL command parsing uses call_structured
    instead). Same timeout discipline, single attempt — a phrasing failure
    just falls back to a templated string, never worth retrying."""
    client = _get_client(api_key)
    if client is None:
        raise LLMCallFailed("no Groq API key configured")
    try:
        response = await asyncio.wait_for(
            asyncio.to_thread(
                client.chat.completions.create,
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.3,
            ),
            timeout=LLM_TIMEOUT_SECONDS,
        )
        return response.choices[0].message.content or ""
    except Exception as e:
        raise LLMCallFailed(str(e)) from e


async def call_free_text_local(*, system_prompt: str, user_prompt: str, model: str = OLLAMA_MODEL) -> str:
    """Ollama equivalent of call_free_text — no `format` constraint (plain
    prose), no API key, no external network call. Same single-attempt
    discipline: a phrasing failure just falls back to a templated string
    upstream, never worth retrying."""
    async with _ollama_semaphore:
        async with httpx.AsyncClient(base_url=OLLAMA_BASE_URL, timeout=LOCAL_LLM_TIMEOUT_SECONDS) as client:
            try:
                response = await asyncio.wait_for(
                    client.post(
                        "/api/chat",
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "stream": False,
                            "options": {"temperature": 0.3},
                        },
                    ),
                    timeout=LOCAL_LLM_TIMEOUT_SECONDS,
                )
                response.raise_for_status()
                return response.json().get("message", {}).get("content", "") or ""
            except Exception as e:
                raise LLMCallFailed(str(e)) from e
