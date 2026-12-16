"""LLM client with tool-calling loop, rate-limit fallback, verification retries, and logging."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from openai import APIConnectionError, APIError, BadRequestError, OpenAI, RateLimitError

from app.config import ModelEndpoint, get_traces_dir
from app.tools import TOOL_REGISTRY, get_tool_specs


@dataclass
class RunTracer:
    """Collects every model call, tool invocation, and routing decision for a run."""

    trace_id: str
    case_id: str
    invoice_id: str
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    orchestrator_plan: list[dict[str, Any]] = field(default_factory=list)
    model_calls: list[dict[str, Any]] = field(default_factory=list)

    def record_plan_step(self, step: str, action: str, reason: str) -> None:
        self.orchestrator_plan.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "step": step,
                "action": action,
                "reason": reason,
            }
        )

    def record_model_call(self, entry: dict[str, Any]) -> None:
        self.model_calls.append(entry)

    def save(self) -> str:
        traces_dir = get_traces_dir()
        traces_dir.mkdir(parents=True, exist_ok=True)
        path = traces_dir / f"{self.trace_id}.json"
        payload = {
            "trace_id": self.trace_id,
            "case_id": self.case_id,
            "invoice_id": self.invoice_id,
            "started_at": self.started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "orchestrator_plan": self.orchestrator_plan,
            "total_model_calls": len(self.model_calls),
            "model_calls": self.model_calls,
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return str(path)


def extract_json(text: str) -> dict[str, Any]:
    """Extract a JSON object from raw model output (handling think tags and markdown fences)."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Expected top-level JSON object")
    return data


def _invoke_with_backoff(
    endpoints: list[ModelEndpoint],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    temperature: float = 0.0,
) -> tuple[Any, ModelEndpoint, int]:
    """Call OpenAI-compatible chat completions with rate-limit backoff and provider fallback."""
    last_err: Exception | None = None
    for ep in endpoints:
        client = OpenAI(api_key=ep.api_key, base_url=ep.base_url, timeout=45.0, max_retries=0)
        for attempt in range(2):
            t0 = time.perf_counter()
            try:
                kwargs: dict[str, Any] = {
                    "model": ep.model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if tools:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = "auto"
                resp = client.chat.completions.create(**kwargs)
                latency_ms = round((time.perf_counter() - t0) * 1000)
                return resp, ep, latency_ms
            except BadRequestError as exc:
                last_err = exc
                err_text = str(exc)
                if "tool_use_failed" in err_text:
                    # Retry without tool definitions when a model tries to call a non-existent tool (e.g. 'json')
                    try:
                        t0 = time.perf_counter()
                        fallback_msgs = list(messages) + [
                            {
                                "role": "user",
                                "content": "Do NOT invoke any tools now. Output ONLY raw JSON text.",
                            }
                        ]
                        resp = client.chat.completions.create(
                            model=ep.model,
                            messages=fallback_msgs,
                            temperature=temperature,
                        )
                        latency_ms = round((time.perf_counter() - t0) * 1000)
                        return resp, ep, latency_ms
                    except Exception as inner_exc:  # noqa: BLE001
                        last_err = inner_exc
                break
            except RateLimitError as exc:
                last_err = exc
                err_text = str(exc)
                if "requests per day" in err_text.lower() or "(rpd)" in err_text.lower():
                    break
                if attempt == 0:
                    wait_s = 6.0
                    m = re.search(r"try again in\s+(\d+(?:\.\d+)?)s", err_text, flags=re.IGNORECASE)
                    if m:
                        wait_s = min(float(m.group(1)) + 1.0, 25.0)
                    time.sleep(wait_s)
                else:
                    break
            except (APIConnectionError, APIError) as exc:
                last_err = exc
                if getattr(exc, "status_code", None) == 404:
                    break
                if attempt == 0:
                    time.sleep(1.0)
                else:
                    break
    raise RuntimeError(f"All model endpoints failed: {last_err}") from last_err


def run_agent_with_tools(
    agent_name: str,
    system_prompt: str,
    user_prompt: str,
    tool_names: list[str],
    primary: ModelEndpoint,
    fallbacks: list[ModelEndpoint],
    tracer: RunTracer,
    verifier: Callable[[dict[str, Any], dict[str, Any]], list[str]] | None = None,
    max_tool_turns: int = 8,
    max_verification_retries: int = 2,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run an agent with tool calling, answer verification, retries, and full call logging.

    Returns (parsed_json_output, collected_tool_results_by_name).
    """
    ordered_endpoints = [primary] + [ep for ep in fallbacks if ep != primary]
    tool_specs = get_tool_specs(tool_names) if tool_names else None

    last_err: Exception | None = None
    for ep_idx, active_ep in enumerate(ordered_endpoints):
        # Try each endpoint cleanly from Turn 0 so multi-turn tool histories stay provider-consistent
        # (e.g. Gemini thought_signature stays intact across turns). Within the same provider,
        # allow fallback to other models of the same provider.
        same_provider_eps = [active_ep] + [
            ep for ep in ordered_endpoints if ep != active_ep and ep.provider == active_ep.provider
        ]
        try:
            return _run_single_provider_loop(
                agent_name=agent_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tool_names=tool_names,
                tool_specs=tool_specs,
                endpoints=same_provider_eps,
                tracer=tracer,
                verifier=verifier,
                max_tool_turns=max_tool_turns,
                max_verification_retries=max_verification_retries,
            )
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if ep_idx == len(ordered_endpoints) - 1:
                raise
    raise RuntimeError(f"{agent_name} failed on all endpoints: {last_err}") from last_err


def _run_single_provider_loop(
    agent_name: str,
    system_prompt: str,
    user_prompt: str,
    tool_names: list[str],
    tool_specs: list[dict[str, Any]] | None,
    endpoints: list[ModelEndpoint],
    tracer: RunTracer,
    verifier: Callable[[dict[str, Any], dict[str, Any]], list[str]] | None,
    max_tool_turns: int,
    max_verification_retries: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    collected_tools: dict[str, Any] = {}

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    verification_attempt = 0
    for turn in range(max_tool_turns + max_verification_retries + 2):
        resp, used_ep, latency_ms = _invoke_with_backoff(
            endpoints,
            messages,
            tools=tool_specs,
        )
        msg = resp.choices[0].message
        usage = resp.usage
        tool_calls_meta: list[dict[str, Any]] = []

        if getattr(msg, "tool_calls", None):
            assistant_tool_calls = []
            turn_results: list[tuple[str, Any]] = []
            for tc in msg.tool_calls:
                fn_name = tc.function.name
                raw_args = tc.function.arguments or "{}"
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    args = {}

                if fn_name not in TOOL_REGISTRY or fn_name not in tool_names:
                    tool_result: Any = {"error": f"Tool '{fn_name}' is not permitted for {agent_name}"}
                else:
                    try:
                        tool_result = TOOL_REGISTRY[fn_name](**args)
                    except Exception as exc:  # noqa: BLE001
                        tool_result = {"error": f"{type(exc).__name__}: {exc}"}

                collected_tools[fn_name] = tool_result
                turn_results.append((tc.id, tool_result))
                tool_calls_meta.append({"name": fn_name, "arguments": args})
                if hasattr(tc, "model_dump"):
                    assistant_tool_calls.append(tc.model_dump(exclude_none=True))
                else:
                    assistant_tool_calls.append(
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": fn_name, "arguments": raw_args},
                        }
                    )

            tracer.record_model_call(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "agent": agent_name,
                    "turn": turn,
                    "provider": used_ep.provider,
                    "model": used_ep.model,
                    "latency_ms": latency_ms,
                    "prompt_tokens": getattr(usage, "prompt_tokens", None),
                    "completion_tokens": getattr(usage, "completion_tokens", None),
                    "tool_calls": tool_calls_meta,
                    "raw_content": msg.content,
                    "verification_status": "tool_use",
                }
            )

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content or "",
                    "tool_calls": assistant_tool_calls,
                }
            )
            for tc_id, result_obj in turn_results:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(result_obj, ensure_ascii=False),
                    }
                )
            continue

        raw_content = msg.content or ""
        parse_errors: list[str] = []
        parsed: dict[str, Any] = {}
        try:
            parsed = extract_json(raw_content)
        except Exception as exc:  # noqa: BLE001
            parse_errors.append(f"Invalid JSON output: {exc}")

        if not parse_errors and verifier is not None:
            parse_errors = verifier(parsed, collected_tools)

        tracer.record_model_call(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "agent": agent_name,
                "turn": turn,
                "provider": used_ep.provider,
                "model": used_ep.model,
                "latency_ms": latency_ms,
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
                "tool_calls": [],
                "raw_content": raw_content,
                "verification_status": "passed" if not parse_errors else "failed",
                "verification_errors": parse_errors,
            }
        )

        if not parse_errors:
            return parsed, collected_tools

        if verification_attempt >= max_verification_retries:
            raise RuntimeError(
                f"{agent_name} failed verification after {max_verification_retries} retries: {parse_errors}"
            )

        verification_attempt += 1
        messages.append({"role": "assistant", "content": raw_content})
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your JSON answer failed verification checks:\n- "
                    + "\n- ".join(parse_errors)
                    + "\nFix every listed issue using ONLY verified tool outputs and return valid JSON."
                ),
            }
        )

    raise RuntimeError(f"{agent_name} exceeded maximum turns without a verified answer.")
