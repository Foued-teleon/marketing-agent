"""LLM access with caching, strict token caps, JSON-schema output and a hard budget guard.

Every call goes through `LLM.json_call`, which:
  1. hashes (model, system, user, schema, max_tokens) and returns a cached response if present (0 tokens);
  2. refuses to call the model if today's / this month's spend has reached the budget;
  3. requests schema-constrained JSON with a per-step `max_tokens` cap;
  4. records usage + cost per call in `llm_usage`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from ..config import Settings, redact
from ..db import now_iso

log = logging.getLogger("mktagent.llm")


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


@dataclass
class Completion:
    text: str
    tokens_in: int
    tokens_out: int


class Backend(Protocol):
    def complete(self, *, model: str, system: str, user: str, schema: dict, max_tokens: int,
                 effort: str) -> Completion: ...


class BedrockBackend:
    """Claude on Amazon Bedrock through the Anthropic SDK.

    `api="runtime"` (default) uses the classic bedrock-runtime endpoint with inference-profile model IDs
    such as `us.anthropic.claude-haiku-5-5` - available on every Bedrock account. `api="mantle"` uses the
    newer Messages-API endpoint (`anthropic.`-prefixed IDs) where it is enabled.
    Credentials: AWS_BEARER_TOKEN_BEDROCK (Bedrock API key) or the standard AWS chain - never in code.
    """

    def __init__(self, region: str, api: str = "runtime"):
        if api == "mantle":
            from anthropic import AnthropicBedrockMantle
            self.client = AnthropicBedrockMantle(aws_region=region, max_retries=3)
        else:
            from anthropic import AnthropicBedrock
            self.client = AnthropicBedrock(aws_region=region, max_retries=3)

    def complete(self, *, model, system, user, schema, max_tokens, effort) -> Completion:
        import anthropic

        try:
            resp = self.client.messages.create(
                model=model,
                max_tokens=max_tokens,
                # Static brand/system block first so repeated runs can hit the prompt cache.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.RateLimitError as e:
            raise LLMError(f"Bedrock rate limited: {e}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Bedrock error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"Bedrock connection error: {e}") from e

        if resp.stop_reason == "refusal":
            raise LLMError("model refused the request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("output hit max_tokens; raise llm.max_tokens for this step")
        text = "".join(b.text for b in resp.content if b.type == "text")
        u = resp.usage
        tokens_in = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) \
            + (getattr(u, "cache_read_input_tokens", 0) or 0)
        return Completion(text=text, tokens_in=tokens_in, tokens_out=u.output_tokens or 0)


def spent(conn: sqlite3.Connection, period: str) -> float:
    """USD spent on LLM calls today (UTC) or this month."""
    now = datetime.now(timezone.utc)
    prefix = now.strftime("%Y-%m-%d") if period == "day" else now.strftime("%Y-%m")
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd),0) c FROM llm_usage WHERE created_at LIKE ?", (prefix + "%",)
    ).fetchone()
    return float(row["c"])


class LLM:
    def __init__(self, settings: Settings, conn: sqlite3.Connection, backend: Backend | None = None,
                 run_id: int | None = None):
        self.s = settings
        self.conn = conn
        self.run_id = run_id
        if backend is None:
            if settings.llm.provider == "stub":
                from .stub import StubBackend
                backend = StubBackend()
            else:
                backend = BedrockBackend(settings.llm.region, settings.llm.bedrock_api)
        self.backend = backend

    # ---- budget -------------------------------------------------------------------------
    def spent(self, period: str) -> float:
        return spent(self.conn, period)

    def _check_budget(self) -> None:
        b = self.s.budget
        if self.spent("day") >= b.daily_usd:
            raise BudgetExceeded(f"daily LLM budget ${b.daily_usd:.2f} reached")
        if self.spent("month") >= b.monthly_usd:
            raise BudgetExceeded(f"monthly LLM budget ${b.monthly_usd:.2f} reached")

    def cost(self, model: str, tokens_in: int, tokens_out: int) -> float:
        if self.s.llm.provider == "stub":
            return 0.0
        p = self.s.llm.prices_per_mtok.get(model)
        if p is None:
            # Unknown model price: assume expensive so the budget guard errs on the safe side.
            return (tokens_in * 5.0 + tokens_out * 25.0) / 1_000_000
        return (tokens_in * p.input + tokens_out * p.output) / 1_000_000

    def _record(self, step, model, tin, tout, cost, cached) -> None:
        self.conn.execute(
            "INSERT INTO llm_usage(run_id, step, model, tokens_in, tokens_out, cost_usd, cached, created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (self.run_id, step, model, tin, tout, cost, int(cached), now_iso()),
        )
        if self.run_id and not cached:
            self.conn.execute(
                "UPDATE runs SET tokens_in=tokens_in+?, tokens_out=tokens_out+?, cost_usd=cost_usd+? WHERE id=?",
                (tin, tout, cost, self.run_id),
            )

    # ---- main entry ---------------------------------------------------------------------
    def json_call(self, step: str, system: str, user: str, schema: dict) -> dict[str, Any]:
        model = self.s.llm.model_for(step)
        max_tokens = self.s.llm.max_tokens.get(step, 1000)
        key = hashlib.sha256(
            json.dumps([model, system, user, schema, max_tokens], sort_keys=True).encode()
        ).hexdigest()

        hit = self.conn.execute("SELECT response_json FROM llm_cache WHERE prompt_hash=?", (key,)).fetchone()
        if hit:
            self._record(step, model, 0, 0, 0.0, cached=True)
            return json.loads(hit["response_json"])

        self._check_budget()
        comp = self.backend.complete(model=model, system=system, user=user, schema=schema,
                                     max_tokens=max_tokens, effort=self.s.llm.effort)
        cost = self.cost(model, comp.tokens_in, comp.tokens_out)
        self._record(step, model, comp.tokens_in, comp.tokens_out, cost, cached=False)
        try:
            data = json.loads(comp.text)
        except json.JSONDecodeError as e:
            # One cheap repair attempt: send only the broken output + parser error, not the context.
            log.warning("invalid JSON from %s (%s); attempting repair", step, e)
            self._check_budget()
            fix = self.backend.complete(
                model=model, system="Return only valid JSON matching the schema. No prose.",
                user=f"Parser error: {e}\nFix this JSON:\n{comp.text[:6000]}", schema=schema,
                max_tokens=max_tokens, effort="low",
            )
            self._record(step + ":repair", model, fix.tokens_in, fix.tokens_out,
                         self.cost(model, fix.tokens_in, fix.tokens_out), cached=False)
            try:
                data = json.loads(fix.text)
            except json.JSONDecodeError as e2:
                raise LLMError(redact(f"model returned invalid JSON twice for {step}: {e2}")) from e2

        self.conn.execute(
            "INSERT OR REPLACE INTO llm_cache(prompt_hash, model, response_json, tokens_in, tokens_out, created_at)"
            " VALUES(?,?,?,?,?,?)",
            (key, model, json.dumps(data), comp.tokens_in, comp.tokens_out, now_iso()),
        )
        return data
