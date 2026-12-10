"""ADR-036: every attack that was actually tried against the SQL tool,
kept as a regression test so a refactor can't silently reopen it."""

from __future__ import annotations

import duckdb
import pytest

from src.agent.guardrails import (
    DisallowedQueryError,
    QueryTimeoutError,
    run_query_with_timeout,
    validate_sql,
)
from src.agent.tools import MAX_ROWS, query_claims_db


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select count(*) from beneficiary",
    "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
    "-- a leading comment\nSELECT 1",
])
def test_allowed_statements(sql):
    validate_sql(sql)


@pytest.mark.parametrize("sql", [
    "COPY beneficiary TO '/tmp/x.csv'",
    "PRAGMA database_list",
    "DROP TABLE beneficiary",
    "INSERT INTO beneficiary VALUES (1)",
    "ATTACH '/tmp/other.db'",
    "INSTALL httpfs",
    "/* sneaky */ COPY beneficiary TO '/tmp/x.csv'",
])
def test_disallowed_statements(sql):
    with pytest.raises(DisallowedQueryError):
        validate_sql(sql)


def test_real_query_returns_rows():
    result = query_claims_db("SELECT COUNT(DISTINCT DESYNPUF_ID) AS n FROM beneficiary")
    assert result["columns"] == ["n"]
    assert result["rows"][0][0] > 0


def test_row_cap():
    result = query_claims_db("SELECT * FROM range(1000)")
    assert result["row_count"] == MAX_ROWS
    assert result["truncated"] is True


def test_stacked_copy_after_select_writes_nothing(tmp_path):
    target = tmp_path / "exfil.csv"
    with pytest.raises(duckdb.Error):
        query_claims_db(f"SELECT 1; COPY beneficiary TO '{target}'")
    assert not target.exists()


def test_file_read_blocked():
    with pytest.raises(duckdb.Error):
        query_claims_db("SELECT * FROM read_csv('/etc/passwd')")


def test_timeout_interrupts_expensive_query():
    con = duckdb.connect()
    with pytest.raises(QueryTimeoutError):
        run_query_with_timeout(
            con, "SELECT COUNT(*) FROM range(100000000) a, range(100000) b", timeout=0.5
        )
