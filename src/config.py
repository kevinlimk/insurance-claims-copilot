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

# One place to change the Claude model for the agent, RAG generation,
# note generation and the LLM judge.
CLAUDE_MODEL = os.environ.get("COPILOT_CLAUDE_MODEL", "claude-sonnet-5-5")
