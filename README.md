# Insurance Claims Copilot

A retrieval-augmented, tool-using LLM assistant for insurance claims and underwriting questions — built on CMS's synthetic Medicare claims data (DE-SynPUF) plus public-domain ICD-10-CM and HCPCS code references.

> Status: 🚧 Early build — see Phases below. This README is updated as each phase lands.

## Why This Project

Insurance underwriting and claims workflows involve messy, code-heavy data (ICD-10, HCPCS, NDC) and domain knowledge that's hard to search with keyword tools alone. This project explores whether a retrieval-augmented, agentic LLM system can answer natural-language questions by combining:

- **RAG** over code reference tables and underwriting guideline documents
- **Agentic tool-use** — querying a structured claims database and invoking a classical ML risk model, not just retrieving text
- **Evaluation** — a rubric/LLM-as-judge harness measuring groundedness and tool-selection accuracy, not just "it demoed fine"

## Data

- [CMS DE-SynPUF](https://www.cms.gov/data-research/statistics-trends-reports/medicare-claims-synthetic-public-use-files) — synthetic Medicare claims (inpatient, outpatient, carrier, prescription drug events), explicitly created by CMS for development/research use without real beneficiary data.
- ICD-10-CM code descriptions (CMS/NCHS, public domain).
- HCPCS Level II code descriptions (CMS, public domain).
- **Note:** This project does not bundle CPT codes/descriptions, which are copyrighted by the AMA. HCPCS Level II and ICD-10 are used instead for any redistributed code reference data.
- Claim narrative text in this project is LLM-synthesized (grounded in real synthetic claim codes) for portfolio purposes — no real claim notes exist in any public dataset. This is disclosed, not hidden.

Raw and processed data files are **not committed to this repo** (see `.gitignore`) — see the Setup section below for how to fetch and rebuild them locally.

## Architecture

_(diagram to be added in `docs/` once Phase 13 lands)_

Planned flow: user question → agent decides retrieval vs. SQL tool vs. risk-model tool (or combination) → grounded answer with citations.

## Project Structure

```
├── data/
│   ├── raw/            # downloaded CMS/CMS-adjacent source files (gitignored)
│   ├── processed/       # cleaned claims fact table, joined tables (gitignored)
│   └── reference/       # ICD-10/HCPCS code reference + synthetic guideline docs (gitignored)
├── src/
│   ├── ingestion/       # download + cleaning scripts
│   ├── rag/             # chunking, embedding, retrieval pipeline
│   ├── agent/            # tool definitions, agent orchestration
│   └── eval/             # evaluation harness (Ragas / LLM-as-judge)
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
pip install -r requirements.txt
```

_(Data download and rebuild instructions will be added in `src/ingestion/README.md` once Phase 2 lands.)_

## Evaluation Results

_(table to be added once Phase 12 lands)_

## Roadmap / Build Phases

- [ ] Phase 1 — Environment & repo setup
- [ ] Phase 2 — Data acquisition (CMS DE-SynPUF)
- [ ] Phase 3 — Data cleaning & exploration
- [ ] Phase 4 — Reference knowledge base construction
- [ ] Phase 5 — Synthetic unstructured claim notes
- [ ] Phase 6 — Structured data store (SQL tool backend)
- [ ] Phase 7 — Embeddings & vector store
- [ ] Phase 8 — RAG retrieval pipeline
- [ ] Phase 9 — Agentic tool-use layer
- [ ] Phase 10 — Classical risk model as a tool
- [ ] Phase 11 — Guardrails
- [ ] Phase 12 — Evaluation harness
- [ ] Phase 13 — Interface, deployment, packaging

## License

MIT — see [LICENSE](LICENSE).
