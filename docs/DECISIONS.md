# Design Decisions

Lightweight ADR (architecture decision record) log for this project. Each
entry captures a decision, why it was made, and what alternatives were
rejected — written to be defensible in an interview, not just a changelog.
This includes decisions that look "obvious" in hindsight (library choices,
standard conventions), not only surprising ones — the goal is to never be
caught flat-footed by a "why did you..." question, however basic.

Entries are numbered in the order decided, not necessarily the order they
appear in the roadmap.

---

## ADR-000: Never commit raw or processed data to git, even synthetic/public data

**Phase:** 1 — Environment & repo setup

**Decision:** `data/raw/*` and `data/processed/*` are gitignored; only
`.gitkeep` placeholders are committed. All data is fetched/rebuilt by
scripts, never stored as binary blobs in the repo.

**Why:** This is standard practice regardless of whether the data is
sensitive — it keeps the repo small and makes "how do I get the data"
reproducible-by-script rather than reproducible-by-downloading-a-large-
binary-from-git-history. It's also the correct default reflex even though
DE-SynPUF itself is CMS-published synthetic data with no real PHI, since
later phases pull other reference data (e.g., CPT code descriptions,
deliberately excluded — see README — because they're copyrighted by the
AMA) where blanket "never commit data" is the safer default than deciding
file-by-file.

**Alternatives rejected:** Committing small reference files (e.g., ICD/
HCPCS lookup tables) directly since they're small and public-domain —
rejected in favor of one consistent rule for the whole `data/` directory,
so there's never an ambiguous case to adjudicate later.

---

## ADR-001: Use CMS DE-SynPUF Sample 1 only (not all 20 samples)

**Phase:** 2 — Data acquisition

**Decision:** Pull only Sample 1 of the 20 available DE-SynPUF samples.

**Why:** Sample 1 alone is a synthetic 5% Medicare sample — ~116K
beneficiaries, three years of claims. That's enough volume to demonstrate
a production-realistic SQL store, RAG corpus, and agent pipeline without
multiplying download time, disk footprint, and iteration latency across
every later phase for no interview-relevant benefit. Pulling more samples
would only matter if the project needed to demonstrate scale-out
techniques (partitioned loading, distributed processing) as its central
thesis, which it doesn't — the thesis is the agentic RAG/tool-use
architecture and its evaluation.

**Alternatives rejected:** Downloading multiple/all samples for "more
realistic scale" — rejected as effort spent on the wrong axis of realism
for this project's goals.

---

## ADR-002: Exclude Carrier Claims from the dataset

**Phase:** 2 — Data acquisition

**Decision:** Do not download/process the Carrier Claims files (physician/
professional line-item claims), even though CMS provides them as part of
Sample 1.

**Why:** Carrier Claims are ~2.4GB / 4.7M rows — the majority of the full
~3.1GB / 11.5M-row Sample 1 download — and are the claim type least
connected to this project's underwriting/workers'-comp framing (they're
physician-visit-level billing detail, not the inpatient/outpatient/Rx
claims that map to underwriting risk questions). Dropping them cuts total
data to ~776MB / ~6.8M rows and keeps every downstream phase (cleaning,
embeddings, SQL store) faster to iterate on.

**Alternatives rejected:** Keeping full data "for realism" — rejected
because the added realism doesn't serve this project's actual demo
questions (underwriting risk, readmission, claims cost), and the iteration
cost was concrete and immediate.

**Verification:** Confirmed which files fall under Carrier Claims and
their actual downloaded size (2.4GB across 1A/1B) before deciding, rather
than assuming from the README description alone.

---

## ADR-003: 2010 Beneficiary Summary download URL contains a CMS site typo

**Phase:** 2 — Data acquisition

**Context:** The CMS Sample 1 download page's link for the "2010
Beneficiary Summary File" points to a URL containing `sample_20` in its
path, while every other Sample 1 link and the visible link text say
"Sample 1."

**Decision:** Use the URL as-is (verified working), documented inline in
`src/ingestion/download_synpuf.py` with the reasoning below, rather than
guessing at a "corrected" URL.

**Why/Verification:** Downloaded the file and inspected it directly: the
CSV inside the zip is named `DE1_0_2010_Beneficiary_Summary_File_Sample_1.csv`
with ~112K rows — consistent with the 2008 (116K) and 2009 (114.5K) Sample
1 files, with the small decline explained by beneficiary deaths over the
window. This confirms the content is genuinely Sample 1 data; the `_20` in
the URL is a cosmetic bug on CMS's own site, not a sign we're pulling the
wrong sample.

---

## ADR-004: Read raw CSVs as strings first, cast types explicitly

**Phase:** 3 — Cleaning

**Decision:** Load every raw CSV with `dtype=str` and `keep_default_na`
disabled, then explicitly cast specific columns to date/float/bool —
rather than letting pandas infer dtypes on load.

**Why:** Several ID-like fields are alphanumeric (e.g. provider number
`2600GD`), which pandas' automatic numeric inference would silently
mangle (e.g. coercing to `NaN` or truncating). Reading everything as raw
strings first and casting deliberately makes every type conversion an
explicit, auditable decision instead of an implicit pandas guess.

---

## ADR-005: Remap chronic condition flags from CMS's 1/2 coding to real booleans

**Phase:** 3 — Cleaning

**Context:** `SP_CHF`, `SP_DIABETES`, and the other chronic condition
columns are coded `1` = has condition, `2` = does not — not `1`/`0`.

**Decision:** Explicitly map `{"1": True, "2": False}` rather than treating
the raw values as booleans directly.

**Why:** In Python, `2` is truthy. Treating the raw values as booleans
without remapping would make every beneficiary appear to have every
chronic condition — a silent, high-impact correctness bug that would
propagate into every downstream phase (risk model features, RAG-retrieved
"beneficiary has CHF" claims, everything). Caught by inspecting actual raw
values before writing the cleaning code, not after.

---

## ADR-006: Keep `BENE_DEATH_DT` as a nullable date, never imputed

**Phase:** 3 — Cleaning

**Decision:** Leave blank `BENE_DEATH_DT` values as `NaT` (null date).

**Why:** A blank death date means the beneficiary is alive — it is
meaningful information, not a missing-data problem to fill in. ~98.4% of
beneficiary-year rows have a null death date, which is expected (most
people don't die in a given year) and should never be treated as a data
quality issue to "fix."

---

## ADR-007: Stack the three yearly beneficiary files long, with a `year` column

**Phase:** 3 — Cleaning

**Decision:** Concatenate the 2008/2009/2010 beneficiary summary files into
one long table with an explicit `year` column, rather than keeping three
separate wide tables or trying to force them into one row per beneficiary.

**Why:** Chronic condition flags, coverage months, and reimbursement
totals are genuinely time-varying per CMS's own documentation — a
beneficiary's data legitimately differs by year. A long table with `year`
maps directly onto how Phase 6's SQL store and Phase 9's agent will
actually need to query this ("what was this beneficiary's status as of
2009?"), rather than requiring a reshape later.

---

## ADR-008: Consolidate sparse diagnosis/procedure/HCPCS columns into list columns

**Phase:** 3 — Cleaning

**Decision:** Collapse `ICD9_DGNS_CD_1..10`, `ICD9_PRCDR_CD_1..6`, and
`HCPCS_CD_1..45` into single list-valued columns (`diagnosis_codes`,
`procedure_codes`, `hcpcs_codes`) per claim, dropping the original wide
columns.

**Why:** Most claims only populate 2-4 of the 10 diagnosis slots (and a
handful of the 45 HCPCS slots) — the wide format is mostly blanks. A
list-valued column is what Phase 4/5's code-lookup and note-generation
steps actually need to consume (iterate over "the codes on this claim"),
and is far more usable for a human or an LLM reading a claim record than
10-45 sparse columns.

---

## ADR-009: Output cleaned data as Parquet, not CSV

**Phase:** 3 — Cleaning

**Decision:** Write cleaned data to `data/processed/*.parquet` instead of
CSV.

**Why:** Parquet preserves the types established during cleaning (dates,
booleans, list columns) instead of flattening everything back to strings
on every reload, and loads meaningfully faster for the repeated
read-heavy work of Phases 4-13. This only matters because Phase 3 does
real, deliberate type work — writing back to CSV would throw that away.

---

## ADR-010: RAG is scoped to document retrieval only — not a synonym for the whole agent

**Phase:** 8/9 — RAG pipeline / Agentic tool-use (design decision, not yet implemented)

**Decision:** "RAG" refers specifically to the retrieve-then-generate
pipeline over the reference/guideline document corpus (one callable tool:
`search_reference_docs`). The SQL claims-database tool and the classical
risk-model tool are agent tool-use, but are not RAG, even though the
project is colloquially "a RAG project."

**Why:** Precision here matters for an interview: "I built a RAG system"
and "I built an agent that has RAG as one of several tools" signal
different levels of system design, and conflating them under
questioning would undercut the more accurate (and more impressive) claim.

---

## ADR-011: Synthetic claim notes are disclosed and grounding-constrained, not presented as realistic

**Phase:** 5 — Synthetic unstructured claim notes (design decision, not yet implemented)

**Decision:** LLM-generated claim notes will be explicitly disclosed as
synthetic (already stated in the top-level README), generated under a
hard constraint that the model may vary style/tone but not introduce facts
beyond the decoded structured claim fields it's given. The project will
not claim these notes are realistic in the sense of matching real
adjuster note style (terse, abbreviation-heavy, inconsistent).

**Why:** An LLM prompted to "sound like a claims adjuster" with no real
reference material will default to clean, generic professional prose —
not the terse, jargon-heavy, inconsistent style of real notes. Claiming
realism would be an overclaim vulnerable to immediate pushback. Framing
the notes instead as "known-grounded synthetic text usable as evaluation
ground truth" is both more honest and more defensible, since the hard
grounding constraint is also what makes these notes usable for Phase 12's
groundedness evaluation.

---

## ADR-012: Risk-driver explanations must come from computed feature importance, not LLM narration

**Phase:** 10 — Classical risk model as a tool (design decision, not yet implemented)

**Decision:** When a user asks "what's driving this risk score," the agent
must call a dedicated tool that returns real computed feature attribution
(e.g. SHAP values) from the trained model — it may not narrate a guess
about which input features mattered based on eyeballing them.

**Why:** Letting the LLM guess at feature importance from raw inputs is an
unverified hallucination wearing an explanation's clothing — it might be
right by chance, but nothing computed it. This is a known agentic-RAG
failure mode (ungrounded post-hoc narration) worth naming proactively in
an interview as evidence of production-grade thinking rather than
demo-grade.

---

## ADR-013: Use `requests` over stdlib `urllib` for downloads

**Phase:** 2 — Data acquisition

**Decision:** Add `requests` as a dependency for `download_synpuf.py`
rather than using `urllib.request` from the standard library.

**Why:** `requests` gives a materially cleaner streaming-download API
(`stream=True` + `iter_content()` for large files without loading them
fully into memory) and simpler error handling (`raise_for_status()`)
than the boilerplate `urllib` would need for the same behavior. The
project already depends on pandas/numpy, so one more well-maintained,
ubiquitous dependency is a negligible cost against meaningfully more
readable code.

**Alternatives rejected:** stdlib `urllib.request` — avoids one
dependency, but the extra boilerplate for streaming and redirects wasn't
worth it for a script this short and this often re-read.

---

## ADR-014: Send a browser-like User-Agent header on CMS download requests

**Phase:** 2 — Data acquisition

**Context:** Requests to CMS's download URLs with no `User-Agent` header
(or a generic script default) fail, even though the files themselves are
public with valid, stable URLs.

**Decision:** Set an explicit `User-Agent` header
(`"Mozilla/5.0 (insurance-claims-copilot data ingestion)"`) on every
download request.

**Why:** Discovered directly by testing raw requests against the CMS URLs
before finalizing the script — CMS's servers appear to reject requests
lacking a recognizable User-Agent, a common basic anti-scraper heuristic.
This isn't a stylistic choice; without it, the script doesn't work at all.

---

## ADR-015: Downloads are idempotent — skip files already present on disk

**Phase:** 2 — Data acquisition

**Decision:** `download()` checks whether the destination zip already
exists before fetching, and skips re-downloading if so.

**Why:** Re-running the ingestion script — after adding a file to the
manifest, recovering from an interrupted run, or just re-verifying
everything's in place — shouldn't re-fetch multi-hundred-MB files that are
already there. Makes the script safe to run repeatedly during
development, which matters in practice: it was re-run at least twice
already while iterating on the file manifest.

**Alternatives rejected:** Always re-download (simplest code, wastes
bandwidth/time on every re-run); checksum-verify before skipping (more
robust against partial/corrupt files, but unnecessary complexity for
files sourced from a single stable, trusted government host).

---

## ADR-016: Use `pyarrow` as the Parquet engine

**Phase:** 3 — Cleaning

**Decision:** Add `pyarrow` as a dependency to support `DataFrame.to_parquet()`.

**Why:** pandas has no built-in Parquet writer — it requires either
`pyarrow` or `fastparquet` as a backend. `pyarrow` is pandas' documented
default/recommended engine and the more actively maintained of the two,
so it was the default choice rather than an evaluated tradeoff.

---

## ADR-017: Separate `src/ingestion/` and `src/cleaning/` into distinct packages

**Phase:** 2 / 3 — Data acquisition / Cleaning

**Decision:** Keep "fetch raw files" (`src/ingestion/download_synpuf.py`)
and "parse/type/consolidate" (`src/cleaning/clean_synpuf.py`) as separate
modules rather than one combined script.

**Why:** Matches the project structure already declared in the README
(ingestion / rag / agent / eval as distinct concerns), and means each
concern can be re-run, tested, or replaced independently — e.g., fixing a
bug in the cleaning logic and re-running it doesn't require re-downloading
776MB of source data.

---

## ADR-018: EDA notebook aggregates a reusable total-cost-per-beneficiary metric

**Phase:** 3 — Cleaning & exploration

**Decision:** `notebooks/01_eda.ipynb` computes total claims cost per
beneficiary (inpatient + outpatient + Rx combined) and reports cost
concentration (top-decile share of spend), rather than treating this as
purely descriptive and leaving it out of scope for Phase 3.

**Why:** This is the natural precursor to Phase 10's risk model target
("high-cost claimant"). Finding: the top 10% of beneficiaries by total
cost account for 44.4% of total spend across the 2008-2010 window — a
realistic concentration pattern (not a sign of a synthetic-data artifact)
and a reasonable basis for defining the risk model's positive class later
(e.g. top-decile total cost). Establishing this aggregation once here
means Phase 10 reuses it instead of re-deriving the same logic.

**Tooling:** Added `jupyter`, `ipykernel`, `matplotlib`, and `seaborn` as
dependencies for this notebook — standard, default choices for Python EDA
with no evaluated alternative (e.g. plotly was not needed since this
notebook produces static, one-time exploratory plots, not an interactive
dashboard).

**Correction (Phase 6):** The 44.4% figure here was wrong - see ADR-025.
The corrected figure is 47.3%.

---

## ADR-019: Use ICD-9-CM, not ICD-10-CM, for the reference knowledge base

**Phase:** 4 — Reference knowledge base

**Decision:** Build the code reference tables from ICD-9-CM (CMS Version
28, effective October 1, 2010), not ICD-10-CM as the project's original
framing assumed.

**Why:** This project's claims data is 2008-2010 Medicare data. The US
didn't transition to ICD-10 until October 2015, so ICD-10 reference tables
would resolve zero codes against our actual claims. Version 28 was chosen
specifically because it's the revision in effect at the end of the
2008-2010 data window, making it the most temporally appropriate of the
available historical ICD-9-CM versions.

---

## ADR-020: Use the current HCPCS Level II file, not a period-accurate 2010 one

**Phase:** 4 — Reference knowledge base

**Context:** Unlike ICD-9-CM, CMS's public HCPCS Level II archive does not
retain a downloadable master code file from 2010 — only meeting-decision
documents that old, not the code table itself.

**Decision:** Use the current (2026 Q3) quarterly Alpha-Numeric HCPCS
file instead of attempting to source a period-accurate one.

**Why/Verification:** Measured the actual coverage gap rather than
assuming this was fine: of outpatient claims' HCPCS codes, 20.8% don't
resolve against the current file at face value — but breaking down the
misses shows 96.3% of them are all-numeric CPT (Level I) codes, which are
correctly and intentionally excluded from this reference already (see
README - CPT is AMA-copyrighted, not bundled). Only 3.7% of misses (165
codes) are genuine alphanumeric Level II gaps, plausibly explained by 16
years of code additions/retirements between 2010 and 2026. This is a
small, well-quantified, and honestly-reported limitation, not a hidden
one.

---

## ADR-021: `ICD9_PRCDR_CD_2` through `_6` are mislabeled diagnosis codes, not procedures

**Phase:** 3 (correction) / 4 — Cleaning / Reference knowledge base

**Context:** Initial Phase 4 coverage checks showed inpatient procedure
codes resolving against the ICD-9 procedure reference at only 38% -
low enough to investigate rather than accept as "incomplete reference
data."

**Investigation:** Cross-checked the unmatched codes directly: values
like `V1271`, `E8889`, and 5-digit codes like `71103` are not valid ICD-9
procedure codes at all (procedure codes are max 4 digits, no letter
prefixes) - they're valid ICD-9 *diagnosis* codes. Checking `ICD9_PRCDR_CD_1`
alone versus `ICD9_PRCDR_CD_2..6` separately confirmed it: slot 1 resolves
against the procedure reference at 99.7%, while slots 2-6 resolve against
the *diagnosis* reference at 99.1% (inpatient) and 99.5% (outpatient).
This is a systematic characteristic of CMS's DE-SynPUF synthesis process,
not randomness or a parsing bug on our end.

**Decision:** Corrected `src/cleaning/clean_synpuf.py` (originally from
Phase 3) so that `procedure_codes` contains only `ICD9_PRCDR_CD_1`, and
`ICD9_PRCDR_CD_2..6` values are folded into `diagnosis_codes`, where they
actually belong, instead of being presented under a misleading label.

**Why:** Leaving mislabeled diagnosis codes under `procedure_codes` would
have propagated a real correctness bug into every downstream phase - Phase
5's synthetic notes could describe a hypertension diagnosis as "the
procedure performed," and Phase 9's agent could cite it the same way.
Re-ran Phase 3's cleaning after the fix; inpatient procedure code coverage
against the reference table went from 38.0% to 99.7%, confirming the
diagnosis.

---

## ADR-022: Guideline docs are a deliberate exception to "never commit data"

**Phase:** 4 — Reference knowledge base

**Context:** ADR-000 established a blanket rule: never commit anything
under `data/` to git, including synthetic/public-domain data, to avoid
having to adjudicate exceptions file-by-file.

**Decision:** Carve out one explicit, narrow exception: the synthetic
underwriting guideline documents in `data/reference/guidelines/*.md` ARE
committed to git, via a negation rule added to `.gitignore` (verified
working with `git add`, not just assumed from `git check-ignore` output,
which can be misleading with negation patterns).

**Why:** These guideline docs are categorically different from everything
else `data/` holds. Everything else there is downloaded or derived from
an external source (CMS claims, CMS code references) and is correctly
excluded so the repo stays small and reproducible-by-script. The
guideline docs are original content authored specifically for this
project — they *are* the RAG corpus, not a byproduct of fetching one. If
they stayed gitignored, anyone reviewing the GitHub repo (an interviewer,
a recruiter) would see a description of a RAG system with no visible
corpus to inspect, which undercuts the whole point of having this be a
reviewable portfolio artifact.

**Alternatives rejected:** Keeping the blanket rule with no exceptions
(simpler, but hides the one thing in `data/` most worth being able to
read directly in the repo); moving the guideline docs to `docs/` instead
of `data/reference/guidelines/` (rejected because Phase 7/8's embedding
pipeline should read them from a `data/` path consistent with how it'll
eventually also read any real reference corpus, not a docs folder meant
for project documentation).

---

## ADR-023: Pilot batch of 30 claim notes generated via an interactive Claude session, not the API

**Phase:** 5 — Synthetic unstructured claim notes

**Context:** No `ANTHROPIC_API_KEY` was available in this environment
when Phase 5 was started. Rather than block the phase entirely, the
pipeline was split into two genuinely separable parts: (1) sampling
claims, decoding their codes via the Phase 4 reference tables, and
constructing the grounding-constrained prompt for each — all
deterministic, reusable code with no LLM call in it — and (2) the actual
note generation step.

**Decision:** Part (1) was built as real, reusable pipeline code
(`src/generation/generate_claim_notes.py`), run to produce 30 actual
prompts from real sampled claims. Part (2), for this first pilot batch
only, was performed by Claude directly inside the development session
(reading each constructed prompt and writing note text under the same
grounding constraint), then merged back via a small script
(`src/generation/merge_pilot_notes.py`).

**Why:** This keeps the parts of Phase 5 that matter for "did you build a
real pipeline" (sampling, decoding, prompt construction, the grounding
constraint itself) as genuine reusable code, rather than blocking on
credentials or fabricating a fake pipeline run. `call_api()` in
`generate_claim_notes.py` is already wired to call the real Anthropic API
the moment a key is set — the pilot batch's generation method is
recorded per-record (`generation_method` column) so it's never ambiguous
which notes came from which path, and regenerating/scaling up later
requires no pipeline changes, just an API key.

**Honest framing for an interview:** this pilot batch was hand-generated
by an LLM in an interactive session under the same constraints the
script enforces — not an automated, unattended pipeline run. That
distinction should be stated plainly if asked, not blurred.

---

## ADR-025: DuckDB (Phase 6) and the SQL data store

**Phase:** 6 — Structured data store

**Decision:** Use DuckDB as the SQL tool backend, built by
`src/database/build_db.py`, which loads the cleaned Parquet tables as-is
plus normalized junction tables exploded from the list-valued diagnosis/
procedure/HCPCS columns (`inpatient_diagnoses`, `outpatient_hcpcs`, etc.),
and a `total_cost_per_beneficiary` view.

**Why DuckDB:** Embedded, no server process, queries Parquet natively,
and is the natural fit for a file-based "SQL tool" an agent calls
directly - no infrastructure beyond the `.duckdb` file itself.

**Why junction tables instead of querying the list columns directly:**
DuckDB can query LIST columns (`UNNEST`, list functions), but an
LLM-generated SQL query is far more likely to produce a correct simple
join than to correctly use list functions inline. The junction tables are
the intended query surface for Phase 9's agent; the list-column tables
remain for pandas/Python consumers.

**Verification finding — a real bug caught by cross-checking two
independent implementations:** Building the `total_cost_per_beneficiary`
view and comparing it against the EDA notebook's already-published
90th-percentile/top-decile-share numbers (Phase 3, ADR-018) surfaced a
disagreement: $26,240/47.3% (SQL) versus $28,330/44.4% (notebook).
Investigated rather than assumed either was right: **12,982
beneficiaries (11.2% of the population) have zero claims across
inpatient, outpatient, and Rx entirely.** The notebook's `pd.concat`
approach only unioned beneficiaries present in at least one cost
groupby's index - true non-utilizers never appeared in any of the three
groupbys, so they were silently excluded from the analysis rather than
counted as $0. The SQL view was correct (it starts from `SELECT DISTINCT
DESYNPUF_ID FROM beneficiary`, then `LEFT JOIN`s cost, so non-utilizers
correctly show `total_cost = 0`).

**Fix:** Reindexed the notebook's `total_cost` frame against the full
beneficiary ID list before filling nulls with 0. Re-executed; the
notebook's numbers now match the SQL view exactly. Also updated the
`high_cost_claimant_management.md` guideline doc, which had cited the
wrong 44.4% figure.

**Why this matters:** Silently dropping ~11% of the population from a
"total cost" analysis is exactly the kind of error that looks fine until
someone builds a second, independent implementation of the same metric
and the two disagree - which is what happened here. Cross-checking a
metric across two different pipeline stages (notebook vs. SQL view)
rather than trusting either one in isolation is what caught it.

---

## ADR-026: Chroma with its default embedding function, no API key needed

**Phase:** 7 — Embeddings & vector store

**Decision:** Use Chroma as the vector store, with its bundled default
embedding function (a small ONNX model it downloads automatically) rather
than an API-based embedding model (OpenAI, Voyage).

**Why:** Same reasoning as Phase 5's API-key situation - no key was
configured in this environment, and this avoids blocking on one. Unlike
Phase 5, this isn't even a workaround: a local embedding model is a
completely standard, often-preferred choice for a corpus this size (20
chunks from 4 short docs), with zero marginal cost and no external
dependency at query time. Chroma itself needed no evaluation against
alternatives - it was already anticipated in the project's `.gitignore`
from Phase 1.

**Chunking:** Split by markdown `##` section headers rather than a
generic fixed-size/sliding-window chunker, since the corpus is small and
every doc already uses consistent section structure (Purpose, Criteria,
Recommended Action, Rationale) - section boundaries are more semantically
coherent chunks than arbitrary character windows for this specific
corpus shape.

---

## ADR-027: Markdown tables must be flattened to prose before embedding

**Phase:** 7 — Embeddings & vector store

**Context:** Testing retrieval quality with real queries (not just
confirming the build script ran) surfaced a genuine problem: a query
semantically matching the high-cost-claimant tier table's content
("what tier is a beneficiary in if their cost is very high?") didn't
return that chunk (`Risk Tiers`) in the top 5 results at all.

**Investigation:** Inspected the raw chunk text - it was the unmodified
markdown table (`| Tier | Criteria | ... |`, `|---|---|---|`, `**Low**`).
Markdown table syntax (pipes, dashes, bold markers) is noise to a
sentence-embedding model trained mostly on natural prose; it dilutes the
semantic signal relative to the same information written as sentences.

**Decision:** Added `flatten_markdown_tables()` to the chunking pipeline,
converting each table row into a sentence (`"Tier: Low; Criteria: ...;
Recommended Action: ..."`) using the header cells as labels, applied
before embedding.

**Verification:** Rebuilt the vector store and re-ran the same query.
`Risk Tiers` moved from outside the top 5 to rank 3 of 3 - meaning it
would now actually be included in a top-3 retrieval passed to the LLM,
where before it wouldn't have reached the agent's context at all for
this class of question. This is exactly the kind of RAG failure mode
that "the script ran successfully" would never catch - only testing
actual retrieval quality against real queries surfaced it.

---

## ADR-028: Distance-threshold short-circuit for out-of-scope questions

**Phase:** 8 — RAG retrieval pipeline

**Context:** Chroma's `query()` always returns the top-k nearest chunks
regardless of whether any of them are actually relevant - there's no
built-in "no good match" signal. Testing a deliberately out-of-scope
question ("What is the copay for an MRI of the knee?" - nothing in the
guideline corpus covers copays) confirmed this: it still returned 3
chunks, just with visibly worse distances (1.29-1.36) than genuinely
on-topic test queries (0.72-1.03).

**Decision:** `answer()` checks the top chunk's distance against a
threshold (`NO_MATCH_DISTANCE_THRESHOLD = 1.15`) before doing anything
else. Above it, the function returns a fixed "I don't have information
on that" message immediately - no prompt is built, no LLM is called.

**Why:** This is a stronger guarantee against hallucination on
out-of-scope questions than relying solely on the LLM to notice
irrelevance from the passages in-context and refuse on its own; it also
saves a wasted generation call. Verified directly: the copay query now
short-circuits with the refusal message with no LLM call involved at
all, while on-topic queries (CHF, diabetes) still flow through to prompt
construction normally.

**Honest limitation:** `1.15` is a placeholder, not a rigorously tuned
threshold - it's based on separation observed across roughly five manual
test queries, not a calibrated evaluation set. Phase 12 should replace it
with a threshold tuned against real labeled query/relevance pairs. Stated
explicitly in the code comment so this isn't mistaken for a validated
number if asked about it later.

---

## ADR-029: Phase 8 loop validated by manually generating the two on-topic answers

**Phase:** 8 — RAG retrieval pipeline

**Decision:** Same approach as Phase 5 (ADR-023): with no
`ANTHROPIC_API_KEY` available, `retrieve()` and `build_rag_prompt()` were
built and run for real against the actual vector store, and the
resulting prompts for two on-topic test queries (CHF case management
criteria, diabetes monitoring expectations) were answered directly in
the development session under the same grounding/citation constraints
the prompt enforces, to validate the full retrieve-then-generate loop
end to end.

**Verification:** Both manually-generated answers cited the correct
document/section for every claim and introduced no fact beyond what was
in the retrieved passages. The out-of-scope query didn't need manual
generation at all - it was correctly handled by ADR-028's threshold
short-circuit before reaching the prompt-construction step.

**Honest framing for an interview:** as with Phase 5, this validates the
retrieval and prompt-construction logic genuinely, but the generation
step itself was performed interactively, not via an automated API call -
`call_api()` is wired and ready the moment a key is set, but no
unattended run of the full loop has happened yet.

---

## ADR-030: Agent uses native tool-use, not fine-tuning; only 2 of 3 tools registered

**Phase:** 9 — Agentic tool-use layer

**Decision:** Tool selection is driven entirely by tool descriptions
(`src/agent/tools.py`) and the system prompt (`src/agent/agent.py`) via
the Anthropic API's native tool-use/function-calling - no fine-tuning
involved. Only `search_reference_docs` and `query_claims_db` are
registered; `predict_risk` is not, because Phase 10 hasn't been built.

**Why no fine-tuning:** Frontier models already have tool-use built in
from the provider's training; what actually needs engineering is the
tool description quality and the agentic loop structure (call, observe,
decide again), not a custom-trained router. Fine-tuning a model
specifically for tool routing is a legitimate production pattern at
scale, but would need a labeled dataset and training infra this project
has no use for at its volume - naming why it wasn't used matters as much
as the choice itself if asked.

**Why not stub out `predict_risk`:** A fake tool that always errors or
returns placeholder data would misrepresent what this system can
currently do. The dispatch architecture (`TOOL_DISPATCH`, a dict of
name -> callable) is built to add a third entry with no changes to the
orchestration loop once Phase 10 exists.

---

## ADR-031: Read-only DuckDB connection as Phase 9's minimum viable guardrail

**Phase:** 9 — Agentic tool-use layer

**Context:** `query_claims_db` executes arbitrary agent-generated SQL
text directly against a real database file. Phase 11 ("Guardrails") is
a separate, later phase - but shipping this tool with zero protection
until Phase 11 lands would be irresponsible even for a local portfolio
demo.

**Decision:** Open the DuckDB connection with `read_only=True`. Verified
directly, not assumed: attempting `DROP TABLE beneficiary` through the
tool raises `InvalidInputException: ... database ... attached in
read-only mode`, confirming the connection-level protection actually
works, not just that the flag was set.

**Why this isn't "doing Phase 11 early":** This is the minimum needed for
Phase 9 to exist responsibly (no writes/DDL possible at all), not the
full guardrail set. Row limits (`MAX_ROWS = 200`, also added here since
an unbounded agent-generated query is its own risk) and query timeouts
are lightweight extras included now; broader guardrails (blocking
expensive query patterns, rate limiting, input validation on the
document-search tool) remain Phase 11's scope.

---

## ADR-032: Phase 9 validated via a real multi-tool trace, generation still interactive

**Phase:** 9 — Agentic tool-use layer

**Decision:** Same pattern as Phases 5 and 8: with no `ANTHROPIC_API_KEY`
available, `run_agent()`'s orchestration loop can't run automatically,
but every component it depends on was built and tested for real -
`build_tool_schemas()`, `_schema_description()`, and both dispatch
functions were run directly against the actual database and vector
store, not mocked.

**Verification:** Manually walked through the "combine" scenario
sketched early in this project (CHF SQL lookup + guideline retrieval)
for two real beneficiaries: one with a single CHF admission (correctly
does not meet the elevated-risk threshold - the reasoning did not assume
the question's premise) and one with 5 real CHF admissions spanning
2007-2009 (correctly meets the 2-admissions-in-12-months criterion,
checked against the actual admission dates, not just cited the
threshold). Both used the real `query_claims_db`/`search_reference_docs`
functions end to end; only the top-level tool-selection decision and
final synthesis were performed interactively rather than by the live
API loop.

**Honest framing for an interview:** the tool schemas, dispatch
functions, safety measures, and system prompt are real and independently
verified; the actual multi-turn agentic loop (the model autonomously
deciding to call two tools in sequence via the API) has not yet been run
unattended. That's the one piece still gated on an API key.

---

## ADR-033: Risk model target/features split to avoid leakage

**Phase:** 10 — Classical risk model as a tool

**Decision:** Predict whether a beneficiary's **2010** cost alone lands
in the high-cost tier (>=90th percentile of the 2010 cost distribution),
using only features derived from **2008-2009** data (demographics,
chronic condition flags as of the 2009 beneficiary file, and 2008-2009
prior utilization counts/cost). Only beneficiaries with a 2010
beneficiary-summary record are included, to exclude beneficiaries who
died before the outcome period rather than have the model trivially
learn "died = low cost."

**Why:** The EDA's cost-concentration finding (Phase 3/6) used cumulative
2008-2010 cost - if both features and target were built from that same
window, the model would describe the training window, not predict a
future one. Splitting strictly by time (features before, target after)
is the difference between a model that's actually useful for
underwriting (predicting forward) and one that's quietly just curve-
fitting hindsight.

**Model:** XGBoost (`scale_pos_weight` set for the ~10% positive-class
imbalance) - a deliberate, defensible choice already listed as a skill on
the resume this project supports, not picked arbitrarily. Test AUC-ROC
0.739, average precision 0.258 against a 0.100 baseline - modest,
plausible numbers for this feature set, not suspiciously perfect (which
would itself suggest leakage). Top features by gain (diabetes flag,
prior outpatient claim count, ischemic heart disease, CHF) are
clinically sensible.

**Environment note:** `xgboost` failed to import on this Mac
(`libxgboost.dylib` couldn't load `libomp.dylib`) - a known macOS-specific
gap where pip's xgboost wheel doesn't bundle the OpenMP runtime. Fixed
with `brew install libomp`; worth knowing as a specific, common failure
mode rather than a mysterious environment issue if it recurs elsewhere.

---

## ADR-034: get_feature_importance is a separate tool from predict_risk

**Phase:** 10 — Classical risk model as a tool

**Decision:** Implements the design principle already committed to in
ADR-012, now actually built: `predict_risk` returns only a probability;
`get_feature_importance` is a distinct tool computing real SHAP values
for that specific beneficiary's prediction. The system prompt explicitly
forbids narrating a guess at what's driving a score without calling this
tool first.

**Verification:** Confirmed SHAP's additivity guarantee holds to
floating-point precision (`base_value + sum(shap_values)` matched the
model's raw margin output to ~5e-8) - proof the computation itself is
correct, independent of whether any individual attribution looks
intuitive.

---

## ADR-035: SHAP TreeExplainer needs interventional mode with correlated features

**Phase:** 10 — Classical risk model as a tool

**Context:** Testing `get_feature_importance` on a real beneficiary with
very high prior utilization surfaced something counterintuitive: their
$136,000 in prior inpatient cost - the single largest value of that
feature in the dataset - had a **negative** SHAP contribution, pushing
the predicted risk down. Investigated rather than accepted, since a
result that surprising is exactly the kind of thing worth checking (same
standard applied throughout this project - e.g. ADR-021, ADR-025,
ADR-027).

**Investigation:** First checked the raw data: bucketing beneficiaries by
prior inpatient cost showed a clear positive relationship overall (higher
prior cost -> higher actual high-cost rate, 8.7% to 18.4% across
buckets), so the negative sign wasn't reflecting the true global pattern.
Then checked the explainer configuration: the default was
`TreeExplainer` with no background data, which uses SHAP's
`tree_path_dependent` perturbation mode - a mode SHAP's own documentation
flags as prone to misattributing credit between correlated features,
which `ip_cost_08_09`, `ip_claims_08_09`, and `op_claims_08_09` clearly
are here (all measuring "how sick was this person in 2008-2009").
Switched to `feature_perturbation="interventional"` with an explicit
background sample. The negative sign persisted even after this fix.

**Resolution:** A single-feature perturbation test (holding everything
else fixed, zeroing just `ip_cost_08_09`) showed the prediction actually
*decreasing* - i.e. a naive "true" marginal effect that contradicted
SHAP's reported sign. But this comparison was itself invalid: Shapley
values are an *average marginal contribution across all possible
coalition orderings*, not a single-feature delta - they can legitimately
differ in sign from a naive one-at-a-time perturbation when features are
correlated/redundant, because Shapley value theory fairly splits credit
among redundant predictors rather than assigning it all to one. Verified
the computation itself was correct via SHAP's additivity property
(ADR-034), which held to floating-point precision.

**Conclusion:** Not a bug. `op_claims_08_09` (11 prior outpatient claims)
is most likely the feature the model treats as the primary utilization
signal for this beneficiary; once it's "in the coalition," the
model finds diminishing/negative marginal value in also having very high
`ip_cost_08_09`/`ip_claims_08_09` - a real, explainable consequence of
using three correlated utilization measures as separate features, not an
error in the SHAP computation. Worth being able to explain this exact
mechanism if a counterintuitive attribution is ever raised in an
interview, rather than being caught off guard by it.

---

## ADR-036: `read_only=True` alone did not prevent data exfiltration - closed with three independent layers

**Phase:** 11 — Guardrails

**Context:** Before adding anything, tested what Phase 9's `read_only=True`
DuckDB connection actually blocked, rather than assume it covered
everything a malicious or careless agent-generated query could do.

**Finding (the important one):** `COPY beneficiary TO '/tmp/exfiltrated.csv'`
executed successfully through `query_claims_db` and wrote the *entire*
beneficiary table (59.5MB, all 343,644 rows) to disk. The tool's dispatch
code happened to raise an `AttributeError` on a subsequent line (calling
`.limit()` on the `None` result `COPY` returns) - which looked like the
query had failed/been blocked, but the file was already written before
that line ran. Checking only "did an exception get raised" would have
produced a false sense of safety here; the fix required checking the
filesystem directly. `PRAGMA database_list` was also not blocked and
disclosed the database's absolute file path (low severity here, but a
real information-disclosure gap in the same category).

**Decision:** Three independent layers, each verified separately rather
than assumed to cover for the others:
1. `enable_external_access=False` on the connection - blocks COPY/ATTACH/
   file and network I/O at the DuckDB engine level. Verified: the same
   COPY attempt now raises `PermissionException` and writes nothing.
2. A statement-prefix allowlist (`guardrails.py`, `validate_sql()`) -
   only strings starting with `SELECT`/`WITH` (after stripping leading
   comments) reach DuckDB at all. Closes `PRAGMA` and anything else layer
   1 doesn't happen to cover, without needing to enumerate every
   dangerous command DuckDB might add.
3. A wall-clock query timeout (`run_query_with_timeout()`, 10s default)
   using a watchdog thread + `con.interrupt()`. Verified against a
   genuinely expensive query (`SELECT COUNT(*) FROM rx a, rx b` - a
   5.5M x 5.5M cross join DuckDB's own progress bar estimated would take
   minutes): correctly interrupted at the timeout, and the connection
   remained usable for subsequent queries afterward.

**Why this matters more than it might look:** This is the difference
between "I added a guardrails phase because the roadmap said to" and "I
tested my own system's claimed safety property, found it was false, and
fixed it with verified layers." The read-only flag *looked* like it
should be sufficient - `COPY`/`PRAGMA` aren't writes to the attached
database in the way `DROP`/`INSERT` are - and it would have been easy to
mark Phase 9's ADR-031 as "done" without ever finding this. Worth
naming directly if asked about this project's security posture: the
guardrail that mattered most wasn't designed in from a threat-modeling
exercise, it was found by actually attacking the tool.

**Not covered by this phase (explicitly out of scope, not silently
skipped):** rate limiting / cost controls beyond the existing `max_turns`
loop cap (Phase 9); guardrails on `search_reference_docs` or the risk-
model tools, which have a much smaller attack surface (no arbitrary
code/query execution) and weren't tested as adversarially here; a formal
threat model beyond the SQL tool. Logged as a gap, not assumed handled.

---

## ADR-037: Retrieval accuracy is fully automated; groundedness/tool-selection are judge-gated

**Phase:** 12 — Evaluation harness

**Decision:** `src/eval/retrieval_eval.py` (12 labeled query/expected-
section pairs, including 2 deliberate out-of-scope cases) is fully
automated with no LLM dependency - ground truth is known by construction
since the guideline docs were authored for this project. This is
deliberately the strongest evaluation in this phase for exactly that
reason. `src/eval/groundedness_eval.py` (auditing Phase 5's claim notes
against their grounding fields) genuinely needs an LLM judge, since
"does this free-text note state an unsupported fact" isn't checkable by
exact-match code.

**Retrieval results (real, reproducible - run `python -m
src.eval.retrieval_eval`):** doc-level accuracy 100% (10/10), exact-
section accuracy 75% (6/8 graded cases), refusal accuracy 100% (2/2
out-of-scope queries correctly triggered the no-match short-circuit).
Reported without cherry-picking - the two section-level misses are real
and visible in the output, not hidden because the doc-level number looks
better.

**Groundedness results (manually judged, no API key - see ADR-023-style
methodology):** scored 8 of the 30 pilot claim notes (fixed seed=42
sample) against the exact rubric `build_judge_prompt()` constructs.
**7/8 (87.5%) grounded.** One genuine failure: claim `542102280920155`'s
note states the gait abnormality is "consistent with a gait-related
rehabilitation need following a prior neurological event" - the
grounding fields list `stroke/TIA` only as a chronic-condition flag, not
as an event causally linked to this specific claim. The note asserts a
causal narrative the grounding data doesn't establish. This is a real
finding, not a hypothetical one: Phase 5's generation prompt (ADR-011)
constrained against introducing new facts, but didn't fully prevent
inferential causal framing across separate grounding fields (a chronic
condition flag + a diagnosis) - worth tightening the generation prompt
in a future pass, and worth citing directly as evidence the eval
methodology catches real problems rather than rubber-stamping every
note as grounded.

**Honest framing for an interview:** the judge prompt and sampling logic
are real, reusable code (`call_judge()` runs it live once a key exists);
the actual judgments were made by manually applying the identical rubric
to the printed prompts, sample size 8 of 30 - not by an automated,
unattended LLM-as-judge run. Tool-selection accuracy for the Phase 9
agent is not yet evaluated at all in this pass - the harness/labeled set
for it does not exist yet, which is a real gap in this phase, not an
oversight to gloss over.

---

## ADR-038: Streamlit demo split into a no-key section and an agent section

**Phase:** 13 — Interface, deployment, packaging

**Decision:** `app/streamlit_app.py` has two tabs: "Explore the Tools
Directly" (SQL, retrieval, risk model — all real pipeline calls, no API
key needed) and "Ask the Agent" (the full multi-tool loop, gated on an
Anthropic API key entered in the sidebar).

**Why:** Most of this system doesn't need an LLM at all — SQL queries,
vector retrieval, and the XGBoost model all run standalone. Gating the
*entire* demo behind an API key would hide working functionality behind
a wall nobody visiting the deployed app can get through without their
own key. Splitting it means anyone can see real, verifiable output
immediately; the agent tab is the one piece that needs a key, same
constraint as Phases 5/8/9/10/12.

**Key handling:** the sidebar's API key input is `type="password"`,
never logged or written to disk, and only set on `os.environ` for the
running session — standard, safe pattern for a portfolio demo, not
something requiring a backend or persistence layer.

---

## ADR-039: Streamlit app failed on first real browser test — `sys.path`, not the code logic

**Phase:** 13 — Interface, deployment, packaging

**Context:** Per this project's own standard (verify in a browser, don't
just trust the code), actually launched the app and hit a real error
immediately: `ModuleNotFoundError: No module named 'src'`.

**Cause:** The launch configuration ran `streamlit` with a working
directory that didn't put the project root on `sys.path` - a common
Streamlit gotcha, since it can be invoked from a different directory
than the one containing the app file, unlike a package that's always
imported the same way.

**Fix:** Added an explicit `sys.path.insert(0, ...)` at the top of
`streamlit_app.py` resolving the project root relative to the file's own
location, rather than relying on the invoking working directory being
correct. Re-tested in the browser after the fix: the app loaded, and all
three "Explore the Tools Directly" panels were clicked and produced real
output matching earlier validated results exactly (101,752 CHF
beneficiaries via SQL; the same CHF guideline chunks/distances via
retrieval; 67.2% high-cost probability and the same SHAP values via the
risk model) - confirmed in the actual rendered page, not assumed from
the code.

---

## ADR-024: CMS's synthetic data contains sex/diagnosis contradictions

**Phase:** 5 — Synthetic unstructured claim notes

**Context:** While writing the pilot batch of claim notes, several
sampled claims showed internally contradictory demographic/diagnosis
combinations - e.g. a beneficiary coded `male` with a diagnosis of
"acquired absence of both cervix and uterus," another male beneficiary
with "noninflammatory disorders of cervix," and a `female` beneficiary
with "benign prostatic hypertrophy without obstruction."

**Decision:** Notes for these claims state the coded diagnosis as-is,
without commentary or invented explanation for the contradiction - per
the hard grounding constraint (ADR-011), the note generation step is not
permitted to resolve or explain away inconsistencies in the source data,
only to narrate what's actually coded.

**Why/Verification:** This is very likely a real characteristic of how
CMS synthesized DE-SynPUF (marginal distributions preserved per-field,
not full cross-field clinical/demographic coherence) rather than a bug in
our pipeline - consistent with the same root cause already identified in
ADR-021 (mislabeled procedure code slots). Not "fixed," because there's
nothing to fix on our end: the sex field and diagnosis field are both
being passed through faithfully from the source data. Worth being able
to name this proactively if asked "did you check your data for internal
consistency" - yes, and here's a specific example of what wasn't
consistent and why that's expected for this dataset.
