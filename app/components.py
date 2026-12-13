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

def risk_gauge(risk: dict, cutoffs: dict | None, height: int = 80) -> alt.Chart:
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

    track = alt.Chart(band_df).mark_bar(height=18, opacity=0.45, cornerRadius=4).encode(
        x=x, x2="end:Q", color=alt.Color("shade:N", scale=None, legend=None),
        tooltip=[alt.Tooltip("band:N", title="Band"),
                 alt.Tooltip("start:Q", format=".1%", title="From"),
                 alt.Tooltip("end:Q", format=".1%", title="To")],
    )
    marks_df = pd.DataFrame([
        {"what": "Population base rate", "value": base, "label": f"base rate {base:.0%}"},
        {"what": "This beneficiary", "value": p, "label": f"{p:.1%}"},
    ])
    base_rule = alt.Chart(marks_df.iloc[[0]]).mark_rule(strokeDash=[4, 3], strokeWidth=2).encode(
        x="value:Q", tooltip=[alt.Tooltip("what:N", title=" "), alt.Tooltip("value:Q", format=".1%", title="Value")],
    )
    # Labels sit above the track, base rate to the left of its line and the
    # beneficiary's value to the right of the marker, so they can't collide.
    base_text = alt.Chart(marks_df.iloc[[0]]).mark_text(
        dy=-20, dx=-4, align="right", fontSize=11, color=INK).encode(x="value:Q", text="label:N")
    point = alt.Chart(marks_df.iloc[[1]]).mark_point(
        shape="diamond", size=260, filled=True, color=RAISES_RISK if p > base else LOWERS_RISK,
        stroke="white", strokeWidth=1.5, opacity=1,
    ).encode(x="value:Q", tooltip=[alt.Tooltip("what:N", title=" "), alt.Tooltip("value:Q", format=".1%", title="Probability")])
    point_text = alt.Chart(marks_df.iloc[[1]]).mark_text(
        dy=-20, dx=6, align="left", fontSize=13, fontWeight="bold", color=INK).encode(x="value:Q", text="label:N")

    return alt.layer(track, base_rule, base_text, point, point_text).properties(height=height)


RISK_BAND_HELP = (
    "The band ranks this prediction against the whole population. It is **not** the "
    "underwriting guideline's cost tier, which is defined on *actual* trailing-12-month cost."
)


def risk_kpis(risk: dict, cols) -> None:
    """Three headline tiles; the explanations live in hover tooltips."""
    p, base = risk["high_cost_probability"], risk["population_base_rate"]
    cols[0].metric(
        "High-cost probability", f"{p:.1%}",
        help="Calibrated probability that this beneficiary's 2010 cost lands in the top 10% "
             "(≥ 90th percentile), predicted from 2008-2009 data only.",
    )
    cols[1].metric(
        "vs. base rate", f"{p / base:.1f}×",
        help=f"The population base rate is {base:.1%}: an average beneficiary's chance of being high-cost.",
    )
    cols[2].metric("Predicted risk band", risk["predicted_risk_band"].replace(" predicted risk", ""),
                   help=RISK_BAND_HELP)


def render_risk_gauge(risk: dict, cutoffs: dict | None = None, height: int = 80) -> None:
    st.markdown("**Where the score sits**", help=(
        "Diamond: this beneficiary. Dashed line: population base rate. The track is shaded by the "
        "model's population bands, darkest to lightest: below top 25%, top 10-25%, top 10%. Hover "
        "the track for the cutoffs. " + RISK_BAND_HELP))
    st.altair_chart(risk_gauge(risk, cutoffs, height), width="stretch")


def render_risk(risk: dict, cutoffs: dict | None = None) -> None:
    risk_kpis(risk, st.columns(3))
    render_risk_gauge(risk, cutoffs)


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
            "running": end,
            "text": f"{s['contribution']:+.2f}",
        })
        running = end
    return pd.DataFrame(rows)


def shap_waterfall(importance: dict, row_height: int = 30) -> alt.Chart:
    df = shap_waterfall_frame(importance)
    base = importance["base_value_log_odds"]
    output = importance.get("model_output_log_odds", float(df["end"].iloc[-1]))
    sort = alt.EncodingSortField(field="order", order="ascending")
    y = alt.Y("label:N", sort=sort, title=None, axis=alt.Axis(labelLimit=230, labelFontSize=11))
    color = alt.Color(
        "direction:N",
        scale=alt.Scale(domain=["Raises risk", "Lowers risk"], range=[RAISES_RISK, LOWERS_RISK]),
        legend=alt.Legend(orient="top", title=None),
    )
    tooltip = [alt.Tooltip("label:N", title="Feature = value"),
               alt.Tooltip("direction:N", title="Effect"),
               alt.Tooltip("contribution:Q", format="+.3f", title="SHAP (log-odds)"),
               alt.Tooltip("running:Q", format="+.3f", title="Score after this feature")]

    lo = min(df["start"].min(), df["end"].min(), base, output)
    hi = max(df["start"].max(), df["end"].max(), base, output)
    pad = 0.15 * (hi - lo or 1)
    bars = alt.Chart(df).mark_bar(height=max(10, row_height - 12), cornerRadius=3).encode(
        y=y, x=alt.X("start:Q", title="Model score (log-odds) →  higher = riskier", scale=alt.Scale(domain=[lo - pad, hi + pad], nice=False)),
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

    return alt.layer(ref_rules, bars, up, down).properties(height=row_height * len(df) + 40)


SHAP_HELP = (
    "**SHAP values** show how much each feature moved this beneficiary's score away from an "
    "average beneficiary's. Read top to bottom: start at the average (left dashed line), each bar "
    "pushes the score up (red) or down (blue), and you end at this beneficiary's score (right "
    "dashed line).\n\nUnits are **log-odds of the raw model score**, before calibration, so "
    "compare bars with each other rather than reading them as percentage points. A negative bar "
    "for heavy inpatient use is a pattern the model learned (and SHAP's credit-splitting between "
    "correlated features), not a claim about the world. Hover a bar for its exact value."
)


def render_shap(importance: dict, row_height: int = 30) -> None:
    base = importance["base_value_log_odds"]
    output = importance.get("model_output_log_odds")
    title = "**What's driving the score**"
    if output is not None:
        title += f" :gray[· average {base:+.2f} → this beneficiary {output:+.2f}]"
    st.markdown(title, help=SHAP_HELP)
    st.altair_chart(shap_waterfall(importance, row_height), width="stretch")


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


def cost_kpi(df: pd.DataFrame, col) -> None:
    totals = df.groupby("setting")["cost"].sum()
    breakdown = "  \n".join(f"{k}: ${totals.get(k, 0):,.0f}" for k in SETTING_COLORS)
    col.metric("Total claims paid", _money(df["cost"].sum()),
               help=f"All years on file (2007-2010).  \n{breakdown}")


def cost_chart(df: pd.DataFrame, height: int = 200) -> alt.Chart:
    return alt.Chart(df).mark_bar(cornerRadiusEnd=3, size=26).encode(
        x=alt.X("year:N", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("cost:Q", title=None, axis=alt.Axis(format="$~s")),
        color=alt.Color("setting:N", title=None, legend=alt.Legend(orient="top", labelFontSize=11),
                        scale=alt.Scale(domain=list(SETTING_COLORS), range=list(SETTING_COLORS.values()))),
        order=alt.Order("setting:N"),
        tooltip=["year:N", "setting:N", alt.Tooltip("claims:Q", title="Claims"),
                 alt.Tooltip("cost:Q", format="$,.0f", title="Paid")],
    ).properties(height=height)


COST_HELP = (
    "Paid amounts by year and setting, pulled directly by the app for context (not by the "
    "agent). The model's inputs are the 2008-2009 inpatient and outpatient claims; the 2007 "
    "bar is a stay that started in late 2007 and is counted in the model's \"2008-09\" "
    "features (ADR-060). Hover a bar for claim counts."
)


def render_cost_history(desynpuf_id: str, height: int = 200, df: pd.DataFrame | None = None) -> None:
    df = cost_history(desynpuf_id) if df is None else df
    st.markdown("**Claims paid by year**", help=COST_HELP)
    if df.empty:
        st.info("No claims on file for this beneficiary.")
        return
    st.altair_chart(cost_chart(df, height), width="stretch")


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
    first_clean = first.strip().lstrip("# ").strip()
    # Either the "<title> - <section>" context line, or a markdown heading
    # repeating the card's title or section (the card header shows both).
    if first_clean == f"{title} - {section}" or (
            first.lstrip().startswith("#") and first_clean in {title, section}):
        return _strip_leading_heading(rest, title, section) if rest.strip() else ""
    return text
    return text


def sql_frame(result: dict) -> pd.DataFrame:
    return pd.DataFrame(result["rows"], columns=result["columns"])


def _numeric_cols(df: pd.DataFrame) -> list:
    return [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]


def sql_chart(df: pd.DataFrame, height: int = 220) -> alt.Chart | None:
    """A bar chart for the one result shape that's safe to chart blindly:
    a label column and a numeric column, 2-40 rows. Anything else is a table."""
    numeric = _numeric_cols(df)
    if not (len(df.columns) == 2 and df.columns[1] in numeric and 2 <= len(df) <= 40):
        return None
    cat, val = df.columns
    money = bool(_MONEY_COL_RE.search(str(val)))
    return alt.Chart(df.assign(**{cat: df[cat].astype(str)})).mark_bar(cornerRadiusEnd=3, color=LOWERS_RISK).encode(
        x=alt.X(f"{cat}:N", sort=None, title=str(cat), axis=alt.Axis(labelAngle=0 if len(df) <= 12 else -45)),
        y=alt.Y(f"{val}:Q", title=str(val), axis=alt.Axis(format="$~s" if money else "~s")),
        tooltip=[f"{cat}:N", alt.Tooltip(f"{val}:Q", format="$,.0f" if money else ",")],
    ).properties(height=height)


def render_sql(result: dict, show_table: bool = True) -> None:
    df = sql_frame(result)
    if df.empty:
        st.info("The query returned no rows.")
        return
    numeric = _numeric_cols(df)
    money = [c for c in numeric if _MONEY_COL_RE.search(str(c))]
    if len(df) == 1 and 0 < len(numeric) <= 6 and len(df.columns) <= 8:
        cols = st.columns(len(numeric))
        for col, name in zip(cols, numeric):
            v = df[name].iloc[0]
            col.metric(str(name), _money(v) if name in money else f"{v:,.0f}" if float(v).is_integer() else f"{v:,.3f}")
    else:
        chart = sql_chart(df)
        if chart is not None:
            st.altair_chart(chart, width="stretch")
    if show_table:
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

def _short_input(tool_input: dict) -> str:
    text = ", ".join(f"{v}" for v in tool_input.values())
    text = " ".join(text.split())
    return text if len(text) <= 90 else text[:87] + "..."


def split_answer(answer: str) -> tuple[str, str]:
    """Split the agent's answer into the headline shown on the dashboard
    and the supporting points, shown smaller beneath it. The system
    prompt asks for a "Summary:" line first (ADR-061); older or
    off-format answers fall back to their first paragraph."""
    text = (answer or "").strip()
    m = re.match(
        r"^[*_#\s]*summary[*_]*\s*:\s*[*_]*\s*(.+?)(?:\n[*_#\s]*details[*_]*\s*:\s*[*_]*[ \t]*\n?(.*))?$",
        text, flags=re.IGNORECASE | re.DOTALL,
    )
    if m:
        return m.group(1).strip(), (m.group(2) or "").strip()
    head, _, rest = text.partition("\n\n")
    return head.strip(), rest.strip()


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
    st.markdown("**Raw tool inputs and outputs**")
    tabs = st.tabs([f"{i + 1}. {s['tool']}" for i, s in enumerate(trace)])
    for tab, s in zip(tabs, trace):
        with tab:
            st.json({"input": s["input"], "result": s["result"]}, expanded=1)


def _was_truncated(result: dict) -> bool:
    """The agent records each LLM call's stop reason; a final answer that
    ended on "max_tokens" was cut off, not finished."""
    stop_reasons = result.get("usage", {}).get("stop_reasons") or []
    return bool(stop_reasons) and stop_reasons[-1] == "max_tokens"


def _latest(trace: list[dict], tool: str) -> dict | None:
    hits = [s for s in trace if s["tool"] == tool and not s.get("is_error")]
    return hits[-1] if hits else None


def _run_kpi(result: dict, col) -> None:
    usage, trace = result["usage"], result["trace"]
    errors = sum(1 for s in trace if s.get("is_error"))
    tools = ", ".join(dict.fromkeys(s["tool"] for s in trace)) or "none"
    lines = [f"Route: {result.get('route', 'agent')}"
             + (" (served from answer cache)" if result.get("cache_hit") else "")]
    if result.get("ttft_s") is not None:
        lines.append(f"First words after {result['ttft_s']:.1f}s")
    lines.append(f"{len(trace)} tool calls ({errors} failed): {tools}")
    lines.append(f"{usage.get('llm_calls', 0)} LLM calls · {usage.get('input_tokens', 0):,} input "
                 f"(+{usage.get('cache_read_input_tokens', 0):,} from prompt cache) / "
                 f"{usage.get('output_tokens', 0):,} output tokens")
    lines.append(f"Model: {result.get('model')}")
    value = f"{result['latency_s']:.1f}s" if result["latency_s"] >= 0.1 else f"{result['latency_s'] * 1000:.0f} ms"
    col.metric("Answered in", value, help="  \n".join(lines))


DASHBOARD_PANEL_HEIGHT = 420


def render_agent_dashboard(result: dict, cutoffs: dict | None = None) -> None:
    """The agent result as a one-screen dashboard (ADR-061): headline KPIs,
    the answer's summary beside the charts it rests on, and everything
    secondary (full answer, guideline text, raw tables, trace) one click
    away in popovers, with explanations in hover tooltips."""
    trace = result["trace"]
    risk_step = _latest(trace, "predict_risk")
    shap_step = _latest(trace, "get_feature_importance")
    sql_step = _latest(trace, "query_claims_db")
    docs_step = _latest(trace, "search_reference_docs")
    notes_step = _latest(trace, "search_claim_notes")
    codes_step = _latest(trace, "lookup_code")

    risk = risk_step["result"] if risk_step else None
    importance = shap_step["result"] if shap_step else None
    bene = (risk or importance or {}).get("desynpuf_id")
    cost_df = None
    if bene:
        try:
            cost_df = cost_history(bene)
        except Exception:  # noqa: BLE001 - context panel only; never block the answer
            cost_df = None
    sql_df = sql_frame(sql_step["result"]) if sql_step else None
    sql_vis = sql_chart(sql_df) if sql_df is not None and not sql_df.empty else None

    # 1. KPI strip
    if risk:
        cols = st.columns(5)
        risk_kpis(risk, cols[:3])
        if cost_df is not None and not cost_df.empty:
            cost_kpi(cost_df, cols[3])
        _run_kpi(result, cols[4])
    else:
        kpis = [
            ("Guideline passages", len(docs_step["result"].get("chunks", [])) if docs_step else 0,
             "Retrieved by search_reference_docs; open them below."),
            ("Rows returned", len(sql_df) if sql_df is not None else 0, "Returned by query_claims_db."),
            ("Claim notes", len(notes_step["result"].get("notes", [])) if notes_step else 0,
             "Found by search_claim_notes; open them below."),
            ("Codes matched", len(codes_step["result"].get("matches", [])) if codes_step else 0,
             "Found by lookup_code."),
        ]
        kpis = [k for k in kpis if k[1]]  # only what this run actually produced
        cols = st.columns(max(4, len(kpis) + 1))
        for col, (label, value, help_text) in zip(cols, kpis):
            col.metric(label, value, help=help_text)
        _run_kpi(result, cols[len(kpis)])

    # 2. Main grid: answer summary beside the visuals
    summary, details = split_answer(result["answer"])
    if importance:
        c_answer, c_shap, c_side = st.columns([4, 5, 3])
    elif risk or sql_vis is not None or docs_step:
        c_answer, c_side = st.columns([5, 7])
        c_shap = None
    else:
        c_answer, c_shap, c_side = st.container(), None, None

    with c_answer, st.container(height=DASHBOARD_PANEL_HEIGHT, border=True):
        st.markdown("**Answer**", help=f"Written by {result['model']} from the tool results on this page. "
                    "Summary first; the smaller text is the supporting points and sources.")
        st.markdown(escape_markdown_dollars(summary))
        if details:
            st.caption(escape_markdown_dollars(details))
        if _was_truncated(result) and "cut off" not in result["answer"]:
            st.warning("This answer hit the output-token limit and was cut off.")
    if c_shap is not None:
        with c_shap, st.container(height=DASHBOARD_PANEL_HEIGHT, border=True):
            render_shap(importance, row_height=44 if len(importance["top_contributors"]) <= 6 else 34)
    if c_side is not None:
        with c_side, st.container(height=DASHBOARD_PANEL_HEIGHT, border=True):
            if risk:
                render_risk_gauge(risk, cutoffs, height=90)
                if cost_df is not None:
                    render_cost_history(bene, height=190 if importance else 220, df=cost_df)
            elif sql_vis is not None:
                st.markdown("**Claims query result**", help="Hover bars for values; the table and SQL are under *Claims data* below.")
                st.altair_chart(sql_chart(sql_df, height=DASHBOARD_PANEL_HEIGHT - 110), width="stretch")
            elif docs_step:
                # Nothing to chart: the guideline passages are the evidence,
                # so they take the panel (scrolling inside it if long).
                st.markdown("**Guideline passages**", help="Retrieved by search_reference_docs; "
                            "distance is semantic distance to your question (lower is closer).")
                render_reference_docs(docs_step["result"])

    # 3. Secondary details, one click away
    buttons = []
    if docs_step:
        n = len(docs_step["result"].get("chunks", []))
        buttons.append((f"Guidelines ({n})", ":material/policy:", lambda: render_reference_docs(docs_step["result"])))
    if sql_step:
        def _sql():
            render_sql(sql_step["result"])
            st.code(sql_step["input"].get("sql", ""), language="sql")
        buttons.append((f"Claims data ({len(sql_df)} row{'s' if len(sql_df) != 1 else ''})", ":material/table:", _sql))
    if notes_step:
        buttons.append(("Claim notes", ":material/description:", lambda: render_notes(notes_step["result"])))
    if codes_step:
        buttons.append(("Medical codes", ":material/medical_information:", lambda: render_codes(codes_step["result"])))
    if importance:
        def _shap_table():
            st.dataframe(shap_waterfall_frame(importance)[["label", "contribution", "running"]].rename(columns={
                "label": "Feature = value", "contribution": "SHAP (log-odds)", "running": "Score after"}),
                hide_index=True, width="stretch")
            st.markdown(SHAP_HELP)
        buttons.append(("SHAP values", ":material/bar_chart:", _shap_table))
    buttons.append((f"Tool trace ({len(trace)})", ":material/route:", lambda: render_trace(trace)))

    for col, (label, icon, body) in zip(st.columns(len(buttons)), buttons):
        with col.popover(label, icon=icon, width="stretch"):
            body()


def render_risk_profile(risk: dict, importance: dict, cutoffs: dict | None = None) -> None:
    """The tools tab's beneficiary view, same one-screen layout."""
    cost_df = cost_history(risk["desynpuf_id"])
    cols = st.columns(4)
    risk_kpis(risk, cols[:3])
    if not cost_df.empty:
        cost_kpi(cost_df, cols[3])
    c_shap, c_side = st.columns([7, 5])
    with c_shap, st.container(height=DASHBOARD_PANEL_HEIGHT + 20, border=True):
        render_shap(importance, row_height=34)
    with c_side, st.container(height=DASHBOARD_PANEL_HEIGHT + 20, border=True):
        render_risk_gauge(risk, cutoffs, height=90)
        render_cost_history(risk["desynpuf_id"], height=250, df=cost_df)


DASHBOARD_CSS = """
<style>
/* Tighter page chrome so a full dashboard fits a 14-inch laptop screen
   (about 1512x860 of browser viewport) without scrolling. ADR-061. */
[data-testid="stHeader"] {height: 2.4rem; background: transparent;}
.block-container {padding-top: 2.4rem; padding-bottom: 0.5rem; max-width: 100%;}
h1 {font-size: 1.55rem !important; padding: 0 !important;}
[data-testid="stMetricValue"] {font-size: 1.55rem;}
[data-testid="stMetric"] {padding: 0;}
[data-testid="stVerticalBlock"] {gap: 0.55rem;}
[data-testid="stTabs"] [data-baseweb="tab-list"] {margin-bottom: 0.2rem;}
</style>
"""


def inject_dashboard_css() -> None:
    st.markdown(DASHBOARD_CSS, unsafe_allow_html=True)
