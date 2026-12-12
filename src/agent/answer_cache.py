"""Exact-match cache of whole answers (ADR-074).

The cheapest LLM call is the one you don't make. Demo traffic and real
analyst traffic both repeat questions ("what's the risk for X?" asked again
after a page refresh, by a colleague, in a demo), and the data under the
answers only changes when the pipeline is rebuilt.

Key = SHA-256 of the normalized question + everything that could change the
answer: both model IDs, the prompt version and the risk model fingerprint.
Retraining the model, editing a prompt or switching models therefore
invalidates old entries automatically - no manual flush to forget.

Deliberately exact-match, not semantic: "risk for 35F495900193DFA9" and
"risk for 35F495900193DFA8" are near-identical as embeddings but must not
share an answer. See ADR-074 for when semantic caching is safe.

SQLite here (one file, no server). On Cloud Run each instance has its own
disk, so in production this would be a shared Redis/Memorystore with the
same get/put interface and TTL.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time

from src.config import ANSWER_CACHE_PATH, ANSWER_CACHE_TTL_S, CLAUDE_MODEL, FAST_MODEL

# Bump when any prompt or fixed plan changes in a way that changes answers.
PROMPT_VERSION = "2026-12-12.2"

_lock = threading.Lock()


def normalize(question: str) -> str:
    q = re.sub(r"\s+", " ", question.strip().lower())
    return q.rstrip(" ?.!")


def cache_key(question: str) -> str:
    try:
        from src.model.precompute import model_fingerprint

        fingerprint = model_fingerprint()
    except OSError:
        fingerprint = "no-model"
    material = json.dumps([normalize(question), CLAUDE_MODEL, FAST_MODEL, PROMPT_VERSION, fingerprint])
    return hashlib.sha256(material.encode()).hexdigest()


def _connect() -> sqlite3.Connection:
    ANSWER_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ANSWER_CACHE_PATH, timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, created REAL, result TEXT)")
    return con


def get(question: str) -> dict | None:
    key = cache_key(question)
    try:
        with _lock, _connect() as con:
            row = con.execute("SELECT created, result FROM answers WHERE key = ?", [key]).fetchone()
    except sqlite3.Error:
        return None  # a broken cache must never break answering
    if row is None or time.time() - row[0] > ANSWER_CACHE_TTL_S:
        return None
    return json.loads(row[1])


def put(question: str, result: dict) -> None:
    # Never cache failures or truncated answers: a transient error would
    # otherwise be served back for the whole TTL.
    if not result.get("answer") or "[Answer cut off" in result["answer"]:
        return
    if "Max turns reached" in result["answer"]:
        return
    try:
        with _lock, _connect() as con:
            con.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?)",
                        [cache_key(question), time.time(), json.dumps(result, default=str)])
    except sqlite3.Error:
        pass


def clear() -> None:
    with _lock, _connect() as con:
        con.execute("DELETE FROM answers")
