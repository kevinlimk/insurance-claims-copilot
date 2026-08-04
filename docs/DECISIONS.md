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
