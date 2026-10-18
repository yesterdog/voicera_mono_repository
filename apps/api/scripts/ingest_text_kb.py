"""Ingest a folder of .txt files as ONE knowledge-base document for an org.

Run inside the API container (it uses the API's settings, Mongo and Chroma):

    docker exec -it voicera_oss_api python scripts/ingest_text_kb.py \
        --org 04f9d4 --title "Dog knowledge (Wikipedia + open datasets)" \
        /kb/dog_knowledge/data [--exclude github_dog_facts.txt]

Files may start with a "Title: / Source: / License:" header block (as written
by kb/dog_knowledge/fetch_dog_corpus.py); the Title becomes the chunk label
and the header itself is not embedded. Prints the new document_id — put it in
an agent's config.knowledge_base.document_ids.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import knowledge_service  # noqa: E402


def read_source(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    title = path.stem
    head, sep, body = text.partition("\n\n")
    header = dict(
        line.split(":", 1) for line in head.splitlines() if ":" in line
    )
    if sep and "Title" in header:
        title = header["Title"].strip()
        text = body
    return title, text.strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest .txt files as one KB document")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--org", required=True)
    parser.add_argument("--title", required=True)
    parser.add_argument("--exclude", action="append", default=[], help="file name to skip (repeatable)")
    args = parser.parse_args()

    files = sorted(p for p in args.folder.glob("*.txt") if p.name not in set(args.exclude))
    if not files:
        sys.exit(f"no .txt files in {args.folder}")
    sources = [s for s in (read_source(p) for p in files) if s[1]]
    chars = sum(len(t) for _, t in sources)
    print(f"Ingesting {len(sources)} sources ({chars:,} chars) as {args.title!r} for org {args.org} ...", flush=True)
    doc = knowledge_service.ingest_text_document(args.org, args.title, sources)
    print(f"document_id={doc['document_id']} status={doc.get('status')} chunks={doc.get('chunk_count')}")


if __name__ == "__main__":
    main()
