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


import chromadb

from src.config import CHROMA_DIR, CLAUDE_MODEL, get_api_key, make_client, response_text

COLLECTION_NAME = "guideline_docs"

# Tuned, not hand-picked (ADR-045): chosen on the dev split of
# src/eval/datasets/retrieval.jsonl with `python -m src.eval.retrieval_eval
# --tune` as the midpoint of the gap between the farthest in-scope query
# (1.107) and the closest out-of-scope one (1.219). The original 1.15 was
# eyeballed from five ad hoc queries. Measured on the untouched test
# split, not on the data it was tuned on.
NO_MATCH_DISTANCE_THRESHOLD = 1.163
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


def search_claim_notes(query: str, desynpuf_id: str | None = None, k: int = 5) -> dict:
    """Semantic search over the synthetic claim notes (ADR-046). Returns
    the matching notes themselves, with no LLM step: notes are evidence for
    the agent to reason over, not a corpus to summarize."""
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    collection = client.get_collection("claim_notes")
    where = None
    if desynpuf_id:
        from src.model.predict import validate_desynpuf_id

        where = {"desynpuf_id": validate_desynpuf_id(desynpuf_id)}
    n_results = min(k, collection.count())
    if n_results == 0:
        return {"query": query, "notes": []}
    res = collection.query(query_texts=[query], n_results=n_results, where=where)
    return {
        "query": query,
        "notes": [
            {**meta, "note_text": text, "distance": round(dist, 3)}
            for text, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0])
        ],
        "disclosure": "Claim notes are LLM-synthesized from real synthetic claim codes (ADR-011), not real notes.",
    }


def build_rag_prompt(query: str, chunks: list[dict]) -> str:
    passages = "\n\n".join(
        f"[{c['metadata']['doc_title']} - {c['metadata']['section']}]\n{c['text']}"
        for c in chunks
    )
    return RAG_PROMPT_TEMPLATE.format(passages=passages, query=query)


def call_api(prompt: str) -> str:

    client = make_client()
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4000,  # thinking tokens count toward this cap (ADR-051)
        messages=[{"role": "user", "content": prompt}],
    )
    return response_text(response)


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
    if get_api_key():
        result["answer"] = call_api(prompt)
        result["generation_method"] = f"anthropic_api:{CLAUDE_MODEL}"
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
        print("No API key set (ANTHROPIC_API_KEY or COPILOT_ANTHROPIC_API_KEY) - printing constructed prompt instead:\n")
        print(result["prompt"])
