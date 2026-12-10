"""Chunking (ADR-027) plus the retrieval eval as a regression gate
(ADR-037): if a change to chunking, embeddings or the threshold drops
retrieval quality below the recorded baseline, CI fails."""

from __future__ import annotations

from src.rag.build_vector_store import GUIDELINES_DIR, build_chunks, flatten_markdown_tables, parse_doc


def test_flatten_markdown_tables():
    text = "Intro\n| Tier | Criteria |\n|---|---|\n| **High** | cost >= p90 |\nOutro"
    assert flatten_markdown_tables(text) == "Intro\nTier: High; Criteria: cost >= p90.\nOutro"


def test_every_guideline_doc_parses_with_frontmatter():
    docs = sorted(GUIDELINES_DIR.glob("*.md"))
    assert len(docs) == 4
    for path in docs:
        frontmatter, sections = parse_doc(path)
        assert frontmatter["synthetic"] is True
        assert len(sections) >= 3


def test_chunk_ids_unique_and_tables_flattened():
    chunks = build_chunks()
    ids = [c["id"] for c in chunks]
    assert len(ids) == len(set(ids))
    assert not any("|---" in c["text"] for c in chunks)


def test_retrieval_eval_meets_baseline(vector_store):
    from src.eval.retrieval_eval import evaluate

    summary = evaluate()["summary"]
    assert summary["doc_accuracy_at_k"] == 1.0
    assert summary["refuse_accuracy"] == 1.0
    assert summary["section_accuracy_at_1"] >= 0.75


def test_out_of_scope_short_circuits_without_llm(vector_store):
    from src.rag.retrieve import NO_MATCH_MESSAGE, answer

    result = answer("What's the weather forecast for tomorrow?")
    assert result["answer"] == NO_MATCH_MESSAGE
    assert result["generation_method"] == "no_match_threshold_short_circuit"
