"""Chunk the synthetic guideline docs and embed them into a Chroma
vector store - the retrieval half of Phase 8/9's `search_reference_docs`
tool.

Chunking strategy: split by markdown `##` section headers rather than a
generic fixed-size chunker. The guideline corpus is small (4 short,
already well-structured docs) and every doc uses consistent section
headers (Purpose, Risk Criteria, Recommended Action, Rationale, ...), so
section boundaries are more semantically meaningful chunks than arbitrary
character windows would be.

Embeddings: Chroma's default embedding function (a small ONNX model it
downloads automatically) - no API key, no cost, no extra heavy
dependency like torch. A legitimate default for this corpus size, not a
workaround; see docs/DECISIONS.md.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
import chromadb
import yaml

from src.config import CHROMA_DIR, PROCESSED_DIR, PROJECT_ROOT

GUIDELINES_DIR = PROJECT_ROOT / "data" / "reference" / "guidelines"
COLLECTION_NAME = "guideline_docs"
NOTES_COLLECTION_NAME = "claim_notes"

FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)
SECTION_RE = re.compile(r"^## (.+)$", re.MULTILINE)


def flatten_markdown_tables(text: str) -> str:
    """Rewrite markdown tables as natural-language sentences.

    Raw table syntax (|, ---, **) embeds poorly with sentence-embedding
    models trained mostly on prose - verified directly: a query semantically
    matching a table's content ranked outside the top 5 results until this
    flattening was applied. One row per sentence, using the header cells as
    labels, is far closer to how the same information would appear in prose.
    """
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("|") and i + 1 < len(lines) and set(lines[i + 1].strip()) <= set("|-: "):
            headers = [h.strip().strip("*") for h in line.strip().strip("|").split("|")]
            i += 2  # skip header row and separator row
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip().strip("*") for c in lines[i].strip().strip("|").split("|")]
                sentence = "; ".join(f"{h}: {c}" for h, c in zip(headers, cells))
                out.append(sentence + ".")
                i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def parse_doc(path: Path) -> tuple[dict, list[tuple[str, str]]]:
    """Return (frontmatter_dict, [(section_heading, section_text), ...])."""
    raw = path.read_text()
    match = FRONTMATTER_RE.match(raw)
    if not match:
        raise ValueError(f"{path} has no YAML frontmatter")
    frontmatter = yaml.safe_load(match.group(1))
    body = match.group(2).strip()

    # The title line (# ...) plus any text before the first ## header
    # becomes its own "Overview" chunk.
    first_split = SECTION_RE.split(body)
    overview = first_split[0].strip()
    sections = [("Overview", overview)] if overview else []

    # SECTION_RE.split gives [pre-text, heading1, body1, heading2, body2, ...]
    for i in range(1, len(first_split), 2):
        heading = first_split[i].strip()
        text = first_split[i + 1].strip()
        sections.append((heading, text))

    return frontmatter, sections


def build_chunks() -> list[dict]:
    chunks = []
    for path in sorted(GUIDELINES_DIR.glob("*.md")):
        frontmatter, sections = parse_doc(path)
        for heading, text in sections:
            chunks.append({
                "id": f"{path.stem}::{heading}",
                "text": f"{frontmatter['title']} - {heading}\n\n{flatten_markdown_tables(text)}",
                "metadata": {
                    "source_file": path.name,
                    "doc_title": frontmatter["title"],
                    "section": heading,
                    "synthetic": frontmatter.get("synthetic", False),
                },
            })
    return chunks


def main() -> None:
    chunks = build_chunks()
    print(f"Built {len(chunks)} chunks from {len(list(GUIDELINES_DIR.glob('*.md')))} guideline docs")

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))

    # Rebuilt fresh every run - deterministic function of the source docs.
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass
    collection = client.create_collection(COLLECTION_NAME)

    collection.add(
        ids=[c["id"] for c in chunks],
        documents=[c["text"] for c in chunks],
        metadatas=[c["metadata"] for c in chunks],
    )
    print(f"Indexed into Chroma collection '{COLLECTION_NAME}' at {CHROMA_DIR}")

    for chunk in chunks:
        print(f"  - {chunk['id']}")

    build_claim_notes_index(client)


def build_claim_notes_index(client) -> None:
    """Index the synthetic claim notes (Phase 5) into their own collection
    for the search_claim_notes tool (ADR-046). Kept separate from the
    guideline collection on purpose: notes are evidence about one
    beneficiary, guidelines are policy, and mixing them would let a note
    outrank the policy text for a policy question."""
    import pandas as pd

    notes_path = PROCESSED_DIR / "claim_notes.parquet"
    try:
        client.delete_collection(NOTES_COLLECTION_NAME)
    except Exception:
        pass
    if not notes_path.exists():
        print("[skip] claim_notes.parquet not found - search_claim_notes will have nothing to search")
        return

    notes = pd.read_parquet(notes_path)
    collection = client.create_collection(NOTES_COLLECTION_NAME)
    collection.add(
        ids=[str(c) for c in notes["claim_id"]],
        documents=notes["note_text"].tolist(),
        metadatas=[
            {"claim_id": str(r.claim_id), "desynpuf_id": r.desynpuf_id, "claim_type": r.claim_type,
             "date_from": str(r.date_from)}
            for r in notes.itertuples()
        ],
    )
    print(f"Indexed {len(notes)} claim notes into Chroma collection '{NOTES_COLLECTION_NAME}'")


if __name__ == "__main__":
    sys.exit(main())
