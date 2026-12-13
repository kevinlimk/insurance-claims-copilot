"""Central paths and model settings.

Every module used to compute its own `data/processed/...` path and
hardcode its own model ID. Both now come from here so they can be
overridden with environment variables - which is what lets the test
suite point the tools at a small fixture database, and a deployed
container point them at a mounted data volume.
"""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

PROCESSED_DIR = Path(os.environ.get("COPILOT_DATA_DIR", PROJECT_ROOT / "data" / "processed"))
DB_PATH = PROCESSED_DIR / "insurance_claims.duckdb"
CHROMA_DIR = PROCESSED_DIR / "chroma_db"
MODEL_PATH = PROCESSED_DIR / "risk_model.json"
CALIBRATION_PATH = PROCESSED_DIR / "risk_calibration.json"
# Precomputed scores + SHAP for every beneficiary (ADR-070).
RISK_CACHE_PATH = PROCESSED_DIR / "risk_cache.parquet"
# Whole-answer cache (ADR-074). Its own directory so a read-only data
# volume can still be mounted at PROCESSED_DIR in a container.
ANSWER_CACHE_PATH = Path(os.environ.get("COPILOT_CACHE_DIR", PROCESSED_DIR)) / "answer_cache.sqlite3"
ANSWER_CACHE_TTL_S = int(os.environ.get("COPILOT_ANSWER_CACHE_TTL_S", 24 * 3600))

# One place to change the Claude model for the agent, RAG generation,
# note generation and the LLM judge.
CLAUDE_MODEL = os.environ.get("COPILOT_CLAUDE_MODEL", "claude-sonnet-5-5")
# The small, fast model used to route questions and to answer the simple
# ones (ADR-075). Sonnet stays the writer for anything that needs judgment.
FAST_MODEL = os.environ.get("COPILOT_FAST_MODEL", "claude-haiku-5-5")

# The Anthropic API key can arrive under two names. ANTHROPIC_API_KEY is
# the SDK's standard name and what Docker/Cloud Run set. Some hosting
# platforms reserve or strip that exact name from the environment (our
# cloud dev environment does), so a project-prefixed name is accepted as a
# fallback. The standard name wins when both are set. See ADR-050.
API_KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "COPILOT_ANTHROPIC_API_KEY")


def get_api_key() -> str | None:
    """Return the first non-empty API key from API_KEY_ENV_VARS, or None."""
    for name in API_KEY_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def make_client(api_key: str | None = None):
    """Build an Anthropic client with the key passed explicitly.

    The SDK only looks for ANTHROPIC_API_KEY on its own, so a key that came
    from the fallback name has to be handed over by hand. A per-request key
    (e.g. a Streamlit visitor's) takes priority over the server's key.
    """
    import anthropic  # lazy: modules that never call the API don't need it

    return anthropic.Anthropic(api_key=api_key or get_api_key())


def response_text(response) -> str:
    """Join the text blocks of a Messages API response.

    Current Claude models think before answering by default, so
    `response.content[0]` is often a ThinkingBlock, not a TextBlock, and
    `response.content[0].text` raises AttributeError. Always filter by
    block type instead of indexing (ADR-051).
    """
    return "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
