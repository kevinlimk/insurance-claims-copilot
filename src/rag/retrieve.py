"""Phase 8: the retrieve-then-generate (RAG) loop over the guideline
vector store built in Phase 7. This is what Phase 9 exposes to the agent
as the `search_reference_docs` tool (see docs/DECISIONS.md ADR-010: RAG
is scoped to this one tool, not a synonym for the whole agent).

Two genuinely separable parts, same split as Phase 5:
  - retrieve() and build_rag_prompt() are deterministic, reusable
    pipeline code with no LLM call in them.
  - answer() calls the real Anthropic API when ANTHROPIC_API_KEY is set;
    otherwise it returns the constructed prompt for generation by
    another means (see docs/DECISIONS.md for how Phase 8's validation
    queries were answered without a key, same approach as Phase 5).
"""

from __future__ import annotations

import os
from pathlib import Path

import chromadb

CHROMA_DIR = Path(__file__).resolve().parents[2] / "data" / "processed" / "chroma_db"
COLLECTION_NAME = "guideline_docs"

# Placeholder cutoff, not a rigorously tuned threshold: observed distances
# for genuinely on-topic test queries clustered 0.72-1.03, while an
# intentionally out-of-scope query's best match was 1.29. This gap is
# based on a handful of manual test queries, not a calibrated evaluation
# set - Phase 12 should replace this with a threshold tuned against real
# labeled query/relevance pairs rather than five ad hoc examples.
NO_MATCH_DISTANCE_THRESHOLD = 1.15
NO_MATCH_MESSAGE = (
    "I don't have information on that in the underwriting guideline corpus. "
    "This system can only answer questions covered by its reference documents "
    "(CHF readmission risk, high-cost claimant management, diabetes chronic "
    "care, and general inpatient readmission review)."
)

RAG_PROMPT_TEMPLATE = """You are answering a question using ONLY the reference passages below - not general knowledge or assumptions.

Hard constraints:
- Answer only using facts stated in the passages below.
- Cite the source for every claim, in the form (source: <doc_title>, <section>).
- If the passages do not contain enough information to answer the question, say so explicitly rather than guessing or filling the gap with general knowledge.

Passages:
{passages}

Question: {query}"""


def retrieve(query: str, k: int = 3) -> list[dict]:
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    collection = client.get_collection(COLLECTION_NAME)
    res = collection.query(query_texts=[query], n_results=k)
    return [
        {"id": doc_id, "text": text, "metadata": meta, "distance": dist}
        for doc_id, text, meta, dist in zip(
            res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
        )
    ]


def build_rag_prompt(query: str, chunks: list[dict]) -> str:
    passages = "\n\n".join(
        f"[{c['metadata']['doc_title']} - {c['metadata']['section']}]\n{c['text']}"
        for c in chunks
    )
    return RAG_PROMPT_TEMPLATE.format(passages=passages, query=query)


def call_api(prompt: str) -> str:
    import anthropic  # imported lazily, same pattern as Phase 5

    client = anthropic.Anthropic()
    response = client.messages.create(
        model="claude-sonnet-4-5",
        max_tokens=400,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text


def answer(query: str, k: int = 3) -> dict:
    chunks = retrieve(query, k=k)

    if chunks[0]["distance"] > NO_MATCH_DISTANCE_THRESHOLD:
        return {
            "query": query,
            "chunks": chunks,
            "answer": NO_MATCH_MESSAGE,
            "generation_method": "no_match_threshold_short_circuit",
        }

    prompt = build_rag_prompt(query, chunks)
    result = {"query": query, "chunks": chunks, "prompt": prompt}
    if os.environ.get("ANTHROPIC_API_KEY"):
        result["answer"] = call_api(prompt)
        result["generation_method"] = "anthropic_api:claude-sonnet-4-5"
    return result


if __name__ == "__main__":
    import sys

    query = " ".join(sys.argv[1:]) or "When should a CHF patient be flagged for case management?"
    result = answer(query)
    print(f"QUERY: {result['query']}\n")
    print("RETRIEVED CHUNKS:")
    for c in result["chunks"]:
        print(f"  - {c['id']} (distance={c['distance']:.3f})")
    print()
    if "answer" in result:
        print("ANSWER:", result["answer"])
    else:
        print("No ANTHROPIC_API_KEY set - printing constructed prompt instead:\n")
        print(result["prompt"])
