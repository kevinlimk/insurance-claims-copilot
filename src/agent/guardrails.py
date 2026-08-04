"""Phase 11: guardrails for query_claims_db.

Built after directly testing what Phase 9's `read_only=True` connection
actually blocks (see docs/DECISIONS.md ADR-036) - it turned out NOT to
be enough on its own. `COPY beneficiary TO '/tmp/x.csv'` executed and
wrote the full table to disk before an unrelated line of dispatch code
happened to raise an exception, which would have looked like "blocked"
from the exception alone. `PRAGMA database_list` also passed through
un-blocked. Both are closed here, verified the same way they were
found: by actually trying to break it, not by reasoning about what
should be blocked.

Three independent layers, not one:
  1. `enable_external_access=False` on the connection - blocks COPY/
     ATTACH/file and network I/O at the DuckDB engine level.
  2. A statement-prefix allowlist - only SELECT/WITH queries are sent to
     DuckDB at all, checked in Python before execution. Closes PRAGMA and
     anything else layer 1 doesn't cover; doesn't rely on knowing every
     dangerous DuckDB command in advance.
  3. A wall-clock query timeout via `con.interrupt()` from a watchdog
     thread - protects against an expensive query (e.g. an unbounded
     cross join against the 5.5M-row rx table) hanging the tool.

None of these depend on the others being correct - each was verified
independently.
"""

from __future__ import annotations

import re
import threading

import duckdb

QUERY_TIMEOUT_SECONDS = 10

_ALLOWED_PREFIX_RE = re.compile(r"^\s*(--[^\n]*\n\s*)*(SELECT|WITH)\b", re.IGNORECASE)


class DisallowedQueryError(Exception):
    pass


class QueryTimeoutError(Exception):
    pass


def validate_sql(sql: str) -> None:
    if not _ALLOWED_PREFIX_RE.match(sql):
        raise DisallowedQueryError(
            "Only SELECT/WITH queries are permitted. This tool cannot modify data, "
            "change schema, or perform file/network I/O."
        )


def run_query_with_timeout(con: duckdb.DuckDBPyConnection, sql: str, timeout: float = QUERY_TIMEOUT_SECONDS):
    result_holder: dict = {}

    def _run():
        try:
            result_holder["relation"] = con.sql(sql)
            result_holder["columns"] = result_holder["relation"].columns
            result_holder["rows"] = result_holder["relation"].fetchall()
        except Exception as e:  # noqa: BLE001 - re-raised in the calling thread below
            result_holder["error"] = e

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    thread.join(timeout)

    if thread.is_alive():
        con.interrupt()
        thread.join(timeout=2)
        raise QueryTimeoutError(f"Query exceeded {timeout}s timeout and was interrupted.")

    if "error" in result_holder:
        raise result_holder["error"]

    return result_holder["columns"], result_holder["rows"]
