"""Point every module at a throwaway fixture data directory BEFORE any
`src` module is imported (src/config.py reads COPILOT_DATA_DIR at import
time), then build the fixture database and train a model on it once per
test session using the project's real build/train code."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
from pathlib import Path

import pytest

_DATA_DIR = Path(tempfile.mkdtemp(prefix="copilot-test-data-"))
os.environ["COPILOT_DATA_DIR"] = str(_DATA_DIR)
for _key_var in ("ANTHROPIC_API_KEY", "COPILOT_ANTHROPIC_API_KEY"):
    os.environ.pop(_key_var, None)  # tests must never call the real API


def pytest_sessionstart(session):
    from tests.fixture_data import build

    build(_DATA_DIR)
    from src.database import build_db
    from src.model import train

    with contextlib.redirect_stdout(io.StringIO()):
        build_db.main()
        train.main()


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return _DATA_DIR


@pytest.fixture(scope="session")
def vector_store(data_dir):
    """Build the real Chroma store from the committed guideline docs.
    Downloads Chroma's ~80 MB embedding model on first use."""
    from src.rag import build_vector_store

    with contextlib.redirect_stdout(io.StringIO()):
        build_vector_store.main()
    return data_dir / "chroma_db"
