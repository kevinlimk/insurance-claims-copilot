"""Visual renderers for the copilot's tool outputs (ADR-060).

Every tool already returns structured JSON. The first version of the demo
showed that JSON (or the LLM's markdown retelling of it) as text. This
module draws each tool's output directly instead: the numbers on screen
come from the tool, not from the model's paraphrase of the tool, so the
charts can't drift from the data.

Charts use Altair, which ships with Streamlit, so no new dependency.
Colors: diverging blue/red for "lowers / raises risk" (polarity), a
categorical order for claim settings (identity), and grays for the risk
bands (ordered context, deliberately not alarm colors).
"""

from __future__ import annotations

import re

import altair as alt
import duckdb
import pandas as pd
import streamlit as st

from src.config import DB_PATH

RAISES_RISK = "#eb6263"
LOWERS_RISK = "#338ced"
NEUTRAL = "#8a8a8a"
# Annotation ink: mid-gray reads on both the light and dark Streamlit themes
# (Altair text marks default to black, which vanishes on dark).
INK = "#a3a3a3"
SETTING_COLORS = {"Inpatient": "#338ced", "Outpatient": "#e76624", "Prescription drugs": "#00a888"}

FEATURE_LABELS = {
    "age": "Age",
    "sex_male": "Male",
    "sp_alzhdmta": "Alzheimer's / dementia",
    "sp_chf": "Congestive heart failure",
    "sp_chrnkidn": "Chronic kidney disease",
    "sp_cncr": "Cancer",
    "sp_copd": "COPD",
    "sp_depressn": "Depression",
    "sp_diabetes": "Diabetes",
    "sp_ischmcht": "Ischemic heart disease",
    "sp_osteoprs": "Osteoporosis",
    "sp_ra_oa": "Rheumatoid / osteoarthritis",
    "sp_strketia": "Stroke / TIA",
    "ip_claims_08_09": "Inpatient claims (prior)",
    "ip_cost_08_09": "Inpatient cost (prior)",
    "op_claims_08_09": "Outpatient claims (prior)",
    "op_cost_08_09": "Outpatient cost (prior)",
}

_MONEY_COL_RE = re.compile(r"(cost|amt|pmt|paid|spend|payment|reimb|total)", re.IGNORECASE)


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------

def escape_markdown_dollars(text: str) -> str:
    """Streamlit's markdown treats a pair of `$` as LaTeX math, so
    "$152,720: inpatient $136,000" rendered as garbled italic math. The
    copilot never needs math, so escape every unescaped dollar sign."""
    return re.sub(r"(?<!\\)\$", r"\\$", text or "")


def _money(v: float) -> str:
    """Compact dollars so metric tiles don't truncate in narrow columns."""
    if abs(v) >= 1_000_000:
        return f"${v / 1_000_000:.1f}M"
    if abs(v) >= 10_000:
        return f"${v / 1_000:.1f}k"
    return f"${v:,.0f}"


def _feature_value(feature: str, value) -> str:
    if isinstance(value, bool) or feature.startswith("sp_") or feature == "sex_male":
        return "yes" if value else "no"
    if "cost" in feature:
        return f"${value:,.0f}"
    return f"{value:,.0f}"


# --------------------------------------------------------------------------
# Risk score
# --------------------------------------------------------------------------

def risk_gauge(risk: dict, cutoffs: dict | None) -> alt.Chart:
    """A bullet chart: the beneficiary's calibrated probability as a marker
    on a track shaded by the population risk bands, with the base rate
    marked. A number like 15.6% means little on its own; next to the base
    rate (10%) and the band cutoffs it reads instantly."""
    p = risk["high_cost_probability"]
    base = risk["population_base_rate"]
    top25 = (cutoffs or {}).get("top_25_pct")
    top10 = (cutoffs or {}).get("top_10_pct")
    upper = max(0.4, round(p * 1.25 + 0.05, 1))

    bands = []
    if top25 and top10:
        bands = [
            {"band": "Below top 25%", "start": 0.0, "end": top25, "shade": "#5a5a5a"},
            {"band": "Top 10-25%", "start": top25, "end": top10, "shade": "#7d7d7d"},
            {"band": "Top 10%", "start": top10, "end": upper, "shade": "#a3a3a3"},
        ]
    else:
        bands = [{"band": "Risk scale", "start": 0.0, "end": upper, "shade": "#6b6b6b"}]
    band_df = pd.DataFrame(bands)
    x = alt.X("start:Q", scale=alt.Scale(domain=[0, upper]),
              axis=alt.Axis(format="%", title=None, grid=False, tickCount=5))

    track = alt.Chart(band_df).mark_bar(height=22, opacity=0.45, cornerRadius=4).encode(
        x=x, x2="end:Q", color=alt.Color("shade:N", scale=None, legend=None),
        tooltip=[alt.Tooltip("band:N", title="Band"),
                 alt.Tooltip("start:Q", format=".1%", title="From"),
                 alt.Tooltip("end:Q", format=".1%", title="To")],
    )
    band_labels = alt.Chart(band_df).mark_text(dy=-22, fontSize=11, color=INK).encode(
        x=alt.X("mid:Q"), text="band:N",
    ).transform_calculate(mid="(datum.start + datum.end) / 2")

    marks_df = pd.DataFrame([
        {"what": "Population base rate", "value": base, "label": f"base rate {base:.0%}"},
        {"what": "This beneficiary", "value": p, "label": f"{p:.1%}"},
    ])
    base_rule = alt.Chart(marks_df.iloc[[0]]).mark_rule(strokeDash=[4, 3], strokeWidth=2).encode(
        x="value:Q", tooltip=[alt.Tooltip("what:N", title=" "), alt.Tooltip("value:Q", format=".1%", title="Value")],
    )
    base_text = alt.Chart(marks_df.iloc[[0]]).mark_text(dy=26, fontSize=11, color=INK).encode(x="value:Q", text="label:N")
    point = alt.Chart(marks_df.iloc[[1]]).mark_point(
        shape="diamond", size=260, filled=True, color=RAISES_RISK if p > base else LOWERS_RISK,
        stroke="white", strokeWidth=1.5, opacity=1,
    ).encode(x="value:Q", tooltip=[alt.Tooltip("what:N", title=" "), alt.Tooltip("value:Q", format=".1%", title="Probability")])
    point_text = alt.Chart(marks_df.iloc[[1]]).mark_text(dy=26, fontSize=13, fontWeight="bold", color=INK).encode(
        x="value:Q", text="label:N")

    return alt.layer(track, band_labels, base_rule, base_text, point, point_text).properties(height=95)


def render_risk(risk: dict, cutoffs: dict | None = None) -> None:
    p, base = risk["high_cost_probability"], risk["population_base_rate"]
    c1, c2 = st.columns(2)
    c1.metric("High-cost probability", f"{p:.1%}", help="Calibrated probability that 2010 cost lands in the top 10%.")
    c2.metric("vs. population base rate", f"{p / base:.1f}x", f"base rate {base:.1%}", delta_color="off")
    st.badge(f"Predicted risk band: {risk['predicted_risk_band'].replace(' predicted risk', '')}",
             icon=":material/leaderboard:", color="gray")
    st.altair_chart(risk_gauge(risk, cutoffs), width="stretch")
    st.caption(
        "Predicted from 2008-2009 data. The band ranks this prediction against the whole "
        "population; it is not the underwriting guideline's cost tier, which is based on "
        "actual trailing-12-month cost."
    )


# --------------------------------------------------------------------------
# SHAP explanation
# --------------------------------------------------------------------------

def shap_waterfall_frame(importance: dict) -> pd.DataFrame:
    """Rows for a SHAP waterfall: each feature's bar starts where the
    previous one ended, from the base value (an average beneficiary) to
    this beneficiary's model output. Uses the tool's own totals so the
    bars add up exactly."""
    base = importance["base_value_log_odds"]
    steps = [
        {"label": f"{FEATURE_LABELS.get(c['feature'], c['feature'])} = {_feature_value(c['feature'], c['value'])}",
         "contribution": c["shap_contribution"]}
        for c in importance["top_contributors"]
    ]
    other = importance.get("other_features_contribution")
    if other is not None:
        steps.append({"label": "All other features", "contribution": other})

    rows, running = [], base
    for i, s in enumerate(steps):
        start, end = running, running + s["contribution"]
        rows.append({
            "order": i, "label": s["label"], "start": start, "end": end,
            "contribution": s["contribution"],
            "direction": "Raises risk" if s["contribution"] > 0 else "Lowers risk",
            "text": f"{s['contribution']:+.2f}",
        })
        running = end
    return pd.DataFrame(rows)


def shap_waterfall(importance: dict) -> alt.Chart:
    df = shap_waterfall_frame(importance)
    base = importance["base_value_log_odds"]
    output = importance.get("model_output_log_odds", float(df["end"].iloc[-1]))
    sort = alt.EncodingSortField(field="order", order="ascending")
    y = alt.Y("label:N", sort=sort, title=None, axis=alt.Axis(labelLimit=260, labelFontSize=12))
    color = alt.Color(
        "direction:N",
        scale=alt.Scale(domain=["Raises risk", "Lowers risk"], range=[RAISES_RISK, LOWERS_RISK]),
        legend=alt.Legend(orient="top", title=None),
    )
    tooltip = [alt.Tooltip("label:N", title="Feature"),
               alt.Tooltip("contribution:Q", format="+.3f", title="SHAP (log-odds)")]

    lo = min(df["start"].min(), df["end"].min(), base, output)
    hi = max(df["start"].max(), df["end"].max(), base, output)
    pad = 0.15 * (hi - lo or 1)
    bars = alt.Chart(df).mark_bar(height=18, cornerRadius=3).encode(
        y=y, x=alt.X("start:Q", title="Model score (log-odds)", scale=alt.Scale(domain=[lo - pad, hi + pad], nice=False)),
        x2="end:Q", color=color, tooltip=tooltip,
    )
    # Value labels sit just past the end of each bar: right of a bar that
    # raises the score, left of one that lowers it.
    up = alt.Chart(df[df["contribution"] > 0]).mark_text(align="left", dx=4, fontSize=11, color=INK).encode(
        y=y, x="end:Q", text="text:N")
    down = alt.Chart(df[df["contribution"] <= 0]).mark_text(align="right", dx=-4, fontSize=11, color=INK).encode(
        y=y, x="end:Q", text="text:N")

    refs = pd.DataFrame([
        {"x": base, "what": "Average beneficiary (base value)"},
        {"x": output, "what": "This beneficiary (model output)"},
    ])
    ref_rules = alt.Chart(refs).mark_rule(strokeWidth=1.5, strokeDash=[5, 3], color=NEUTRAL).encode(
        x="x:Q", tooltip=[alt.Tooltip("what:N", title=" "), alt.Tooltip("x:Q", format="+.3f", title="Log-odds")])

    return alt.layer(ref_rules, bars, up, down).properties(height=36 * len(df) + 50)


def render_shap(importance: dict) -> None:
    base = importance["base_value_log_odds"]
    output = importance.get("model_output_log_odds")
    if output is not None:
        st.markdown(
            f"Average beneficiary **{base:+.2f}** → this beneficiary **{output:+.2f}** "
            f":gray[(raw model score, log-odds; dashed lines)]"
        )
    st.altair_chart(shap_waterfall(importance), width="stretch")
    st.caption(
        "SHAP values: how much each feature moved this beneficiary's score away from an average "
        "beneficiary's. Read top to bottom from the average to this beneficiary's score. Units are "
        "log-odds of the raw model score (before calibration), so compare bars with each other, "
        "not as percentage points."
    )


# --------------------------------------------------------------------------
# Claims history (pulled by the UI, labelled as such)
# --------------------------------------------------------------------------

_COST_HISTORY_SQL = """
    SELECT year(CLM_FROM_DT) AS year, 'Inpatient' AS setting, COUNT(*) AS claims, SUM(CLM_PMT_AMT) AS cost
    FROM inpatient WHERE DESYNPUF_ID = ? GROUP BY 1
    UNION ALL
    SELECT year(CLM_FROM_DT), 'Outpatient', COUNT(*), SUM(CLM_PMT_AMT)
    FROM outpatient WHERE DESYNPUF_ID = ? GROUP BY 1
    UNION ALL
    SELECT year(SRVC_DT), 'Prescription drugs', COUNT(*), SUM(TOT_RX_CST_AMT)
    FROM rx WHERE DESYNPUF_ID = ? GROUP BY 1
    ORDER BY 1, 2
"""


def cost_history(desynpuf_id: str) -> pd.DataFrame:
    """Claims cost by year and setting for one beneficiary. The ID is
    validated and bound as a parameter on a locked-down connection, the
    same as every tool (ADR-040)."""
    from src.model.predict import validate_desynpuf_id

    bene = validate_desynpuf_id(desynpuf_id)
    con = duckdb.connect(str(DB_PATH), read_only=True, config={"enable_external_access": False})
    try:
        df = con.execute(_COST_HISTORY_SQL, [bene, bene, bene]).df()
    finally:
        con.close()
    df["year"] = df["year"].astype(int).astype(str)
    return df


def render_cost_history(desynpuf_id: str) -> None:
    df = cost_history(desynpuf_id)
    if df.empty:
        st.info("No claims on file for this beneficiary.")
        return
    totals = df.groupby("setting")["cost"].sum()
    cols = st.columns(len(SETTING_COLORS) + 1)
    cols[0].metric("Total paid", _money(df["cost"].sum()), help=f"${df['cost'].sum():,.0f} across all years")
    for col, setting in zip(cols[1:], SETTING_COLORS):
        col.metric(setting.replace("Prescription drugs", "Rx drugs"), _money(totals.get(setting, 0)),
                   help=f"${totals.get(setting, 0):,.0f}")
    chart = alt.Chart(df).mark_bar(cornerRadiusEnd=3, size=34).encode(
        x=alt.X("year:N", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("cost:Q", title="Paid amount", axis=alt.Axis(format="$,.0f")),
        color=alt.Color("setting:N", title=None, legend=alt.Legend(orient="top"),
                        scale=alt.Scale(domain=list(SETTING_COLORS), range=list(SETTING_COLORS.values()))),
        order=alt.Order("setting:N"),
        tooltip=["year:N", "setting:N", alt.Tooltip("claims:Q", title="Claims"),
                 alt.Tooltip("cost:Q", format="$,.0f", title="Paid")],
    ).properties(height=240)
    st.altair_chart(chart, width="stretch")


# --------------------------------------------------------------------------
# Guideline retrieval, SQL, codes, notes
# --------------------------------------------------------------------------

def render_reference_docs(result: dict) -> None:
    if result.get("generation_method") == "no_match_threshold_short_circuit":
        st.warning(result.get("answer", "No sufficiently relevant guideline passage found."))
    for c in result.get("chunks", []):
        meta = c.get("metadata") or c  # agent tool returns flat doc_title/section (ADR-054)
        title = meta.get("doc_title", c.get("id", "Guideline"))
        section = meta.get("section", "")
        with st.container(border=True):
            st.markdown(f"**{escape_markdown_dollars(title)}**  \n:gray[{escape_markdown_dollars(section)} · "
                        f"distance {c['distance']:.2f} (lower is closer)]")
            body = _strip_leading_heading(c.get("text", ""), title, section)
            for part in split_flattened_tables(body):
                if isinstance(part, pd.DataFrame):
                    # A markdown table, not st.dataframe: policy text needs to
                    # wrap, and a grid cuts long cells off.
                    st.markdown(escape_markdown_dollars(_markdown_table(part)))
                elif part.strip():
                    st.markdown(escape_markdown_dollars(part))


# "Key: value; Key: value." - a cell boundary is "; " followed by a short
# capitalized label and ": ", so a "; " inside a value doesn't split it.
_CELL_SPLIT_RE = re.compile(r"; (?=[A-Z][\w /()-]{0,38}: )")
_TABLE_ROW_RE = re.compile(r"^[A-Z][\w /()-]{0,38}: .+(; [A-Z][\w /()-]{0,38}: .+)+\.$")


def _parse_row(line: str) -> dict:
    cells = {}
    for cell in _CELL_SPLIT_RE.split(line[:-1] if line.endswith(".") else line):
        key, _, value = cell.partition(": ")
        cells[key.strip()] = value.strip()
    return cells


def _markdown_table(df: pd.DataFrame) -> str:
    def cell(v) -> str:
        return str(v).replace("|", "\\|")

    header = "| " + " | ".join(f"**{cell(c)}**" for c in df.columns) + " |"
    rule = "|" + "|".join("---" for _ in df.columns) + "|"
    rows = ["| " + " | ".join(cell(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join([header, rule, *rows])


def split_flattened_tables(text: str) -> list:
    """Turn guideline tables back into tables for display.

    At indexing time each markdown table row is rewritten as a sentence,
    "Tier: High; Criteria: ...; Recommended Action: ...", because sentence
    embeddings retrieve prose far better than pipe syntax (see
    build_vector_store.flatten_markdown_tables). That's right for the
    embedding and wrong for a reader, so runs of two or more such lines
    with the same keys are rebuilt into a DataFrame here."""
    parts, prose, rows = [], [], []

    def flush_rows():
        if len(rows) >= 2 and all(r.keys() == rows[0].keys() for r in rows):
            if prose:
                parts.append("\n".join(prose))
                prose.clear()
            parts.append(pd.DataFrame(rows))
        else:
            prose.extend("; ".join(f"{k}: {v}" for k, v in r.items()) + "." for r in rows)
        rows.clear()

    for line in text.split("\n"):
        if _TABLE_ROW_RE.match(line.strip()):
            rows.append(_parse_row(line.strip()))
            continue
        if rows:
            flush_rows()
        prose.append(line)
    if rows:
        flush_rows()
    if prose:
        parts.append("\n".join(prose))
    return parts


def _strip_leading_heading(text: str, title: str, section: str) -> str:
    """Chunks start with a "<doc title> - <section>" line (added at indexing
    time so the embedding knows the context), which the card header
    already shows."""
    text = text.lstrip()
    first, _, rest = text.partition("\n")
    if first.strip().lstrip("# ").strip() == f"{title} - {section}":
        return rest.lstrip()
    return text


def render_sql(result: dict) -> None:
    df = pd.DataFrame(result["rows"], columns=result["columns"])
    if df.empty:
        st.info("The query returned no rows.")
        return
    numeric = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]
    money = [c for c in numeric if _MONEY_COL_RE.search(str(c))]

    if len(df) == 1 and 0 < len(numeric) <= 6 and len(df.columns) <= 8:
        cols = st.columns(len(numeric))
        for col, name in zip(cols, numeric):
            v = df[name].iloc[0]
            col.metric(str(name), f"${v:,.0f}" if name in money else f"{v:,.0f}" if float(v).is_integer() else f"{v:,.3f}")
    elif len(df.columns) == 2 and len(numeric) >= 1 and df.columns[1] in numeric and 2 <= len(df) <= 40:
        cat, val = df.columns
        chart = alt.Chart(df.assign(**{cat: df[cat].astype(str)})).mark_bar(cornerRadiusEnd=3, color=LOWERS_RISK).encode(
            x=alt.X(f"{cat}:N", sort=None, title=str(cat), axis=alt.Axis(labelAngle=0 if len(df) <= 12 else -45)),
            y=alt.Y(f"{val}:Q", title=str(val), axis=alt.Axis(format="$,.0f" if val in money else ",.0f")),
            tooltip=[f"{cat}:N", alt.Tooltip(f"{val}:Q", format="$,.0f" if val in money else ",")],
        ).properties(height=220)
        st.altair_chart(chart, width="stretch")

    column_config = {c: st.column_config.NumberColumn(format="dollar") for c in money}
    st.dataframe(df, hide_index=True, width="stretch", column_config=column_config)
    if result.get("truncated"):
        st.caption(f"Truncated to {len(df)} rows.")


def render_codes(result: dict) -> None:
    if not result.get("matches"):
        st.info(f"No codes found for {result.get('query')!r}.")
        return
    st.dataframe(pd.DataFrame(result["matches"]), hide_index=True, width="stretch")


def render_notes(result: dict) -> None:
    if result.get("disclosure"):
        st.caption(result["disclosure"])
    if not result.get("notes"):
        st.info("No matching notes.")
    for n in result.get("notes", []):
        with st.container(border=True):
            st.markdown(f"**{n.get('claim_type', '').title()} claim {n.get('claim_id', '')}** · "
                        f"`{n.get('desynpuf_id', '')}` :gray[· distance {n.get('distance')}]")
            st.markdown(escape_markdown_dollars(n.get("note_text", "")))


# --------------------------------------------------------------------------
# Agent run: evidence panels and trace
# --------------------------------------------------------------------------

TOOL_TITLES = {
    "predict_risk": "Risk score",
    "get_feature_importance": "What's driving the score",
    "query_claims_db": "Claims data",
    "search_reference_docs": "Underwriting guidelines",
    "lookup_code": "Medical codes",
    "search_claim_notes": "Claim notes",
}


def _short_input(tool_input: dict) -> str:
    text = ", ".join(f"{v}" for v in tool_input.values())
    text = " ".join(text.split())
    return text if len(text) <= 90 else text[:87] + "..."


def render_evidence(trace: list[dict], cutoffs: dict | None = None) -> None:
    """One panel per successful tool call, drawn from the tool's own
    output. Risk and SHAP come first because they're the most visual."""
    ok = [s for s in trace if not s.get("is_error")]
    if not ok:
        st.info("The agent answered without calling any tools.")
        return
    priority = list(TOOL_TITLES)
    ok.sort(key=lambda s: priority.index(s["tool"]) if s["tool"] in priority else len(priority))

    bene_ids_shown = set()
    for step in ok:
        tool, result = step["tool"], step["result"]
        title = TOOL_TITLES.get(tool, tool)
        with st.container(border=True):
            st.markdown(f"##### {title}")
            st.caption(f"`{tool}` · {escape_markdown_dollars(_short_input(step['input']))}")
            if tool == "predict_risk":
                render_risk(result, cutoffs)
                bene_ids_shown.add(result["desynpuf_id"])
            elif tool == "get_feature_importance":
                render_shap(result)
            elif tool == "query_claims_db":
                render_sql(result)
                with st.expander("SQL"):
                    st.code(step["input"].get("sql", ""), language="sql")
            elif tool == "search_reference_docs":
                render_reference_docs(result)
            elif tool == "lookup_code":
                render_codes(result)
            elif tool == "search_claim_notes":
                render_notes(result)
            else:
                st.json(result)

    for bene in sorted(bene_ids_shown):
        with st.container(border=True):
            st.markdown("##### Claims cost history")
            st.caption(f"`{bene}` · pulled directly by the app for context, not by the agent")
            render_cost_history(bene)


def render_trace(trace: list[dict]) -> None:
    if not trace:
        st.caption("No tool calls.")
        return
    table = pd.DataFrame([
        {
            "#": i + 1,
            "Status": "error" if s.get("is_error") else "ok",
            "Tool": s["tool"],
            "Input": _short_input(s["input"]),
            "Latency (ms)": round(1000 * s.get("latency_s", 0)),
        }
        for i, s in enumerate(trace)
    ])
    st.dataframe(table, hide_index=True, width="stretch")
    with st.expander("Raw tool inputs and outputs (JSON)"):
        tabs = st.tabs([f"{i + 1}. {s['tool']}" for i, s in enumerate(trace)])
        for tab, s in zip(tabs, trace):
            with tab:
                st.json({"input": s["input"], "result": s["result"]}, expanded=1)


def _was_truncated(result: dict) -> bool:
    """The agent records each LLM call's stop reason; a final answer that
    ended on "max_tokens" was cut off, not finished."""
    stop_reasons = result.get("usage", {}).get("stop_reasons") or []
    return bool(stop_reasons) and stop_reasons[-1] == "max_tokens"


def render_agent_result(result: dict, cutoffs: dict | None = None) -> None:
    """The full agent result: run stats, the answer beside the evidence it
    was built from, then the tool trace."""
    usage = result["usage"]
    trace = result["trace"]
    errors = sum(1 for s in trace if s.get("is_error"))
    m = st.columns(5)
    m[0].metric("Tool calls", len(trace), f"{errors} failed" if errors else None, delta_color="inverse")
    m[1].metric("LLM calls", usage["llm_calls"])
    m[2].metric("Input tokens", f"{usage['input_tokens']:,}")
    m[3].metric("Output tokens", f"{usage['output_tokens']:,}")
    m[4].metric("Latency", f"{result['latency_s']:.1f}s")

    left, right = st.columns([5, 6], gap="large")
    with left:
        st.markdown("### Answer")
        with st.container(border=True):
            st.markdown(escape_markdown_dollars(result["answer"]))
            if _was_truncated(result) and "cut off" not in result["answer"]:
                st.warning("This answer hit the output-token limit and was cut off.")
        st.caption(f"Written by {result['model']} from the tool results shown alongside.")
    with right:
        st.markdown("### Evidence")
        render_evidence(trace, cutoffs)

    st.markdown("### Tool trace")
    render_trace(trace)
