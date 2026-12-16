"""Configuration and provider resolution for the Invoice Exception Desk."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = CODE_DIR.parent

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
SECONDARY_GROQ_MODEL = "openai/gpt-oss-20b"
TERTIARY_GROQ_MODEL = "qwen/qwen3.8-27b"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
SECONDARY_GEMINI_MODEL = "gemini-3.8-flash"


@dataclass(frozen=True)
class ModelEndpoint:
    """Resolved OpenAI-compatible provider endpoint and model."""

    provider: str
    model: str
    api_key: str
    base_url: str


def get_data_dir() -> Path:
    """Return the active data pack directory from DATA_DIR or repo root."""
    raw = os.environ.get("DATA_DIR", "").strip()
    if raw:
        return Path(raw).resolve()
    return REPO_DIR


def get_mock_system_dir() -> Path:
    """Return the mock_system directory at the repository root."""
    return REPO_DIR / "mock_system"


def get_traces_dir() -> Path:
    """Return the per-run model call trace directory inside code/out/traces."""
    return CODE_DIR / "out" / "traces"


def _build_groq_endpoint(model: str | None = None) -> ModelEndpoint | None:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    base_url = os.environ.get("GROQ_BASE_URL", "").strip()
    if not api_key or not base_url:
        return None
    return ModelEndpoint(
        provider="groq",
        model=model or DEFAULT_GROQ_MODEL,
        api_key=api_key,
        base_url=base_url.rstrip("/") + "/openai/v1",
    )


def _build_gemini_endpoint(model: str | None = None) -> ModelEndpoint | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    base_url = os.environ.get("GEMINI_BASE_URL", "").strip()
    if not api_key or not base_url:
        return None
    return ModelEndpoint(
        provider="gemini",
        model=model or DEFAULT_GEMINI_MODEL,
        api_key=api_key,
        base_url=base_url.rstrip("/") + "/v1beta/openai/",
    )


def get_endpoints() -> tuple[ModelEndpoint, ModelEndpoint, list[ModelEndpoint]]:
    """Return (orchestrator_endpoint, specialist_endpoint, fallback_endpoints).

    Uses both providers when both keys are configured in .env so orchestrator
    and specialists spread rate limits across providers; falls back gracefully
    when only one provider key is present.
    """
    gemini = _build_gemini_endpoint()
    groq = _build_groq_endpoint()

    available = [ep for ep in (gemini, groq) if ep is not None]
    if not available:
        raise RuntimeError(
            "No model API keys configured. Copy code/.env.example to code/.env "
            "and set GROQ_API_KEY / GROQ_BASE_URL and/or GEMINI_API_KEY / GEMINI_BASE_URL."
        )

    if gemini and groq:
        gemini_secondary = _build_gemini_endpoint(model=SECONDARY_GEMINI_MODEL)
        groq_secondary = _build_groq_endpoint(model=SECONDARY_GROQ_MODEL)
        orchestrator = gemini
        specialist = groq
        fallbacks = [
            ep
            for ep in (gemini, groq, groq_secondary, gemini_secondary)
            if ep is not None
        ]
    elif groq:
        groq_secondary = _build_groq_endpoint(model=SECONDARY_GROQ_MODEL)
        groq_tertiary = _build_groq_endpoint(model=TERTIARY_GROQ_MODEL)
        orchestrator = groq
        specialist = groq_secondary or groq
        fallbacks = [ep for ep in (groq, groq_secondary, groq_tertiary) if ep is not None]
    else:
        orchestrator = available[0]
        specialist = available[0]
        fallbacks = [available[0]]

    return orchestrator, specialist, fallbacks
