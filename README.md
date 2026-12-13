# Insurance Claims Copilot

A retrieval-augmented, tool-using LLM assistant for insurance claims and underwriting questions — built on CMS's synthetic Medicare claims data (DE-SynPUF) plus public-domain ICD-9-CM and HCPCS code references (this data predates ICD-10).

> Status: ✅ All 13 build phases complete. **Part 2 (hardening and productionization) in progress:** a SQL injection in the risk-model tools is fixed, risk probabilities are now calibrated, tool errors no longer crash the agent, and a 42-test pytest suite runs in CI. Real, honestly-reported gaps remain (tool-selection accuracy unmeasured, a 30-note pilot batch rather than a full corpus) — see `docs/DECISIONS.md` for every one of them, not just the successes.
>
> **Interview-prep note:** `docs/DECISIONS.md` Part 2 (ADR-040 onward) is written as a learning guide to deploying models: each entry explains the concept, the change, and the interview questions it prepares you for.

## Why This Project

Insurance underwriting and claims workflows involve messy, code-heavy data (ICD-9, HCPCS, NDC) and domain knowledge that's hard to search with keyword tools alone. This project explores whether a retrieval-augmented, agentic LLM system can answer natural-language questions by combining:

- **RAG** over code reference tables and underwriting guideline documents
- **Agentic tool-use** — querying a structured claims database and invoking a classical ML risk model, not just retrieving text
- **Evaluation** — a rubric/LLM-as-judge harness measuring groundedness and tool-selection accuracy, not just "it demoed fine"

## Data

- [CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-reports/medicare-claims-synthetic-public-use-files) — synthetic Medicare claims (Sample 1 of 20: beneficiary summary, inpatient, outpatient, prescription drug events), explicitly created by CMS for development/research use without real beneficiary data. Carrier (physician/professional) claims are intentionally excluded — see `src/ingestion/download_synpuf.py` for why.
- ICD-9-CM code descriptions (CMS, public domain; this 2008-2010 claims data predates the US ICD-10 transition in 2015).
- HCPCS Level II code descriptions sourced from a current CMS file, since no downloadable 2010-era master file remains available — see [`docs/DECISIONS.md`](docs/DECISIONS.md) for the measured coverage gap this creates.
- [Synthetic underwriting guideline documents](data/reference/guidelines/) — the actual RAG corpus for Phase 8. Explicitly disclosed as illustrative/synthetic in each file's frontmatter, not a real insurer's proprietary policy — informed by publicly known concepts (CMS's Hospital Readmissions Reduction Program, standard chronic-care-management measures).
- **Note:** This project does not bundle CPT codes/descriptions, which are copyrighted by the AMA. HCPCS Level II and ICD-9-CM are used instead for any redistributed code reference data.
- Claim narrative text in this project is LLM-synthesized (grounded in real synthetic claim codes) for portfolio purposes — no real claim notes exist in any public dataset. This is disclosed, not hidden.

Raw and processed data files are **not committed to this repo** (see `.gitignore`) — see the Setup section below for how to fetch and rebuild them locally.

## Design Decisions

Every non-obvious design/scope decision (why Carrier Claims were dropped,
why chronic condition flags needed remapping, why RAG is scoped to one
tool rather than the whole agent, etc.) is logged with reasoning and
rejected alternatives in [`docs/DECISIONS.md`](docs/DECISIONS.md).

## Architecture

**Data pipeline** (Phases 2–7 — each box is a runnable script, see Setup):

```mermaid
flowchart LR
    A[CMS DE-SynPUF<br/>download] --> B[Clean & type<br/>Parquet]
    B --> C[DuckDB store<br/>+ junction tables]
    D[ICD-9/HCPCS<br/>reference download] --> E[Reference<br/>Parquet tables]
    F[Guideline docs<br/>authored, synthetic] --> G[Chunk + embed<br/>Chroma]
    E -.decodes codes for.-> H[Claim note<br/>generation]
    B -.claims sampled.-> H
```

**Runtime — agent tool-use loop** (Phases 9–11):

```mermaid
flowchart TD
    U[User question] --> Agent[Agent<br/>native tool-use loop]
    Agent -->|SQL| SQL[query_claims_db<br/>read-only, allowlisted,<br/>timeout-guarded]
    Agent -->|semantic search| RAG[search_reference_docs<br/>Chroma retrieval + generation]
    Agent -->|prediction| Risk[predict_risk<br/>XGBoost]
    Agent -->|explanation| SHAP[get_feature_importance<br/>real SHAP values]
    SQL --> DB[(DuckDB)]
    RAG --> VS[(Chroma vector store)]
    Risk --> Model[(risk_model.json)]
    SHAP --> Model
    Agent --> Answer[Grounded answer<br/>with citations]
```

Every question can call any combination of the six tools (Part 2 added `lookup_code` and `search_claim_notes`, ADR-046) — see the CHF and risk-explanation examples validated in `docs/DECISIONS.md` (ADR-032, ADR-035) for real multi-tool traces.

The retrieval half (Phase 8, `src/rag/retrieve.py`) is runnable now: `python -m src.rag.retrieve "your question"` embeds the query, retrieves the top-k guideline chunks, and either calls the Anthropic API (if `ANTHROPIC_API_KEY` is set) or prints the constructed grounding prompt. Distances above a threshold short-circuit to an explicit "I don't have information on that" response before any LLM call, rather than relying solely on the model to notice irrelevant context.

The agent layer (Phase 9, `src/agent/`) wires the SQL store, RAG retrieval, and the risk model together as four tools via the Anthropic API's native tool-use — `python -m src.agent.agent "your question"` runs the full multi-turn loop when `ANTHROPIC_API_KEY` is set. The SQL tool opens its DuckDB connection `read_only=True` and caps result rows — a minimum safeguard, not the full guardrail set Phase 11 will add.

The risk model (Phase 10, `src/model/`) predicts whether a beneficiary's **2010** cost lands in the high-cost tier (>=90th percentile), trained only on **2008-2009** features to avoid leakage. Run `python -m src.model.train` to rebuild it (test AUC-ROC 0.745). Its output is **calibrated** with isotonic regression on a held-out split (ADR-041): the raw class-weighted scores averaged 42% against a 10% true rate, the calibrated ones average 9.9%. `predict_risk` reports that probability plus a population `predicted_risk_band`, deliberately named differently from the guideline document's cost tiers. `predict_risk` and `get_feature_importance` are separate tools deliberately — the agent is required to call the latter (real computed SHAP values) rather than narrate a guess when asked what's driving a score. See `docs/DECISIONS.md` for a real SHAP investigation (a counterintuitive negative attribution for a highly-correlated feature, resolved by checking SHAP's additivity guarantee rather than assuming a bug).

Phase 11's guardrails (`src/agent/guardrails.py`) exist because Phase 9's `read_only=True` connection turned out **not** to be sufficient on its own — tested directly rather than assumed, `COPY beneficiary TO '/tmp/x.csv'` actually wrote the full table to disk before an unrelated line of code happened to raise an exception that looked like a block. Closed with three independently-verified layers: `enable_external_access=False` (blocks COPY/ATTACH/file I/O), a SELECT/WITH-only statement allowlist (closes `PRAGMA` and anything engine-level config doesn't cover), and a wall-clock query timeout via `con.interrupt()` (verified against a real 5.5M×5.5M cross join). See `docs/DECISIONS.md` ADR-036.

## Project Structure

```
├── data/
│   ├── raw/            # downloaded CMS/CMS-adjacent source files (gitignored)
│   ├── processed/       # cleaned claims fact table, joined tables (gitignored)
│   └── reference/       # ICD-9/HCPCS code reference + synthetic guideline docs (gitignored)
├── src/
│   ├── ingestion/       # download + cleaning scripts
│   ├── rag/             # chunking, embedding, retrieval pipeline
│   ├── agent/            # tool definitions, agent orchestration
│   ├── model/            # risk model training/serving
│   └── eval/             # evaluation harness (retrieval, groundedness, tool-selection)
├── app/                 # Streamlit demo interface
├── notebooks/           # exploratory analysis
├── tests/
└── docs/                # architecture diagram, writeup assets
```

## Setup

```bash
git clone https://github.com/<your-username>/insurance-claims-copilot.git
cd insurance-claims-copilot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt        # pinned runtime deps (requirements-dev.txt adds pytest/ruff)
python -m src.ingestion.download_synpuf
python -m src.cleaning.clean_synpuf
python -m src.ingestion.download_reference
python -m src.cleaning.clean_reference
python -m src.database.build_db
python -m src.rag.build_vector_store
python -m src.model.train
python -m src.model.precompute     # scores + SHAP for every beneficiary, ~5 min (ADR-070)

streamlit run app/streamlit_app.py
```

The first two commands download and clean CMS DE-SynPUF Sample 1 (beneficiary summary, inpatient, outpatient, prescription drug events — ~776MB, ~6.8M rows) into `data/raw/` and `data/processed/`, both gitignored. The next two do the same for the ICD-9-CM and HCPCS Level II reference tables, and print a coverage report showing what share of codes actually used in the claims data resolve against each reference table. The next builds `data/processed/insurance_claims.duckdb` — the SQL tool backend Phase 9's agent queries against — from the cleaned Parquet files, rebuilt fresh on every run. The next chunks the guideline docs by section and embeds them into a Chroma vector store at `data/processed/chroma_db/` — the retrieval half of Phase 8/9's document-search tool — using Chroma's bundled local embedding model (no API key needed). `train` builds the XGBoost risk model. All scripts skip/overwrite deterministically, so re-running them is safe.

`precompute` scores and explains all 112,754 beneficiaries in one batch so the app reads a stored row instead of running the model per request. It is stamped with the model's fingerprint: rerun it after every `train`, or the app ignores the stale table and falls back to live scoring.

**Already built the data before Part 2?** Re-run `python -m src.model.train`: the risk model now also writes `data/processed/risk_calibration.json`, which `predict_risk` needs.

### Run with Docker

After building `data/processed/` with the Setup steps above:

```bash
docker build -t claims-copilot .
docker run -p 8080:8080 claims-copilot                                 # tools tab only
docker run -p 8080:8080 -e ANTHROPIC_API_KEY=sk-... claims-copilot   # agent tab too
```

Then open http://localhost:8080. The image bakes in the data and model artifacts; no key is ever baked in. See ADR-048.

### Deploy to Google Cloud Run

**Live demo:** https://claims-copilot-284036462997.us-west1.run.app (scales to zero, so the first visit after a quiet period takes a few seconds to start).

```bash
gcloud auth login
PROJECT_ID=<your-gcp-project> ./deploy/cloudrun.sh
```

Builds the image with Cloud Build, pushes it to Artifact Registry tagged with the git commit, and deploys a scale-to-zero Cloud Run service (2 GiB, max 2 instances). No API key is deployed by default; visitors paste their own, or pass `SERVER_KEY_SECRET=<secret-name>` to use one from Secret Manager. See ADR-049.

### Tests

```bash
pip install -r requirements-dev.txt
ruff check src app tests
pytest
```

The suite builds a small synthetic fixture database with the real pipeline code (no CMS download, no API key) and covers the SQL guardrails, the risk-model injection fix and calibration, leakage, the agent's error handling and the retrieval eval as a quality gate. GitHub Actions runs it on every pull request (`.github/workflows/ci.yml`). See ADR-044.

`streamlit run app/streamlit_app.py` launches the demo interface — an "Explore the Tools Directly" tab works with no API key at all (real SQL/retrieval/risk-model calls against the pipeline above), and an "Ask the Agent" tab for the full multi-tool loop, which needs an Anthropic API key entered in the sidebar (never stored — set for the browser session only).

## Evaluation Results

| Metric | Result | How it was measured |
|---|---|---|
| Retrieval doc accuracy @3 | **100%** dev (14/14), **100%** held-out test (13/13) | `python -m src.eval.retrieval_eval`, 38 labeled questions split dev/test (ADR-045) |
| Retrieval section recall @3 / accuracy @1 | **100% / 75%** dev, **100% / 53.8%** test | Same run; recall@3 is what reaches the LLM |
| Out-of-scope refusal | **100%** dev (5/5), **83.3%** test (5/6); 0% in-scope wrongly refused | Threshold 1.163 tuned on dev only (`--tune`); the one test miss is a near-domain question, see ADR-045 |
| Claim note groundedness | **63% (19/30) free of fabricated facts**; 0–1/30 strictly grounded | LLM judge (`claude-sonnet-5-5`, structured outputs) over all 30 notes, `python -m src.eval.groundedness_eval`. Agrees with the 8 earlier hand labels 8/8 on fabrication (1/8 with the original strict rubric); two runs flag the same 11 notes. Most fabrications describe CPT codes missing from the reference table. See ADR-052 |
| Risk model calibration | **Brier 0.205 → 0.082**; mean predicted 0.418 → 0.099 (actual 0.100) | `python -m src.model.train`, held-out test split, isotonic calibration — see ADR-041 |
| Agent tool-selection accuracy | **22/22** (first run 20/22: both misses were grader bugs, fixed and unit-tested) | `python -m src.eval.tool_selection_eval` against the live agent, 22 cases incl. 4 adversarial; 0 forbidden tool calls; ≈ $0.025 and median 4.0 s per question. See ADR-053 |
| Demo question latency | First words **14.9 s → 1.28 s**, full answer **14.9 s → 4.88 s** (p50, 5 runs each); repeat question **~1 ms**; score + SHAP panel **173 → 43 ms**; ~$0.057 → ~$0.013 per question | `python -m src.eval.latency_benchmark`, before = `main` in a separate worktree, same data and day. Router + fixed plan + one streamed call, precomputed scores, prompt and answer caching. See ADR-070 to ADR-077 |

Full reasoning is in `docs/DECISIONS.md` (ADR-037 for the original hand-judged pass, ADR-050 to ADR-055 for the live runs, ADR-070 to ADR-077 for latency and cost). Per-run summaries are committed in `docs/eval_runs/`.

**API key:** the code reads `ANTHROPIC_API_KEY`, or `COPILOT_ANTHROPIC_API_KEY` on platforms that reserve the standard name (ADR-050). The model is `COPILOT_CLAUDE_MODEL`, default `claude-sonnet-5-5`.

## Roadmap / Build Phases

- [x] Phase 1 — Environment & repo setup
- [x] Phase 2 — Data acquisition (CMS DE-SynPUF)
- [x] Phase 3 — Data cleaning & exploration
- [x] Phase 4 — Reference knowledge base construction
- [x] Phase 5 — Synthetic unstructured claim notes (30-note pilot batch; see `docs/DECISIONS.md` ADR-023 for how it was generated and the scaling path)
- [x] Phase 6 — Structured data store (SQL tool backend)
- [x] Phase 7 — Embeddings & vector store
- [x] Phase 8 — RAG retrieval pipeline
- [x] Phase 9 — Agentic tool-use layer
- [x] Phase 10 — Classical risk model as a tool
- [x] Phase 11 — Guardrails (SQL tool; RAG/risk-model tools and rate limiting not yet adversarially tested — see `docs/DECISIONS.md` ADR-036)
- [x] Phase 12 — Evaluation harness (retrieval, groundedness and tool selection all measured live — see Evaluation Results)
- [x] Phase 13 — Interface, deployment, packaging

## License

MIT — see [LICENSE](LICENSE).
