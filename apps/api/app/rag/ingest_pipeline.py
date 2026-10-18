"""PDF bytes or plain text -> chunks -> embeddings -> Chroma upsert."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from openai import OpenAI

from app.rag.chunk_text import chunk_text
from app.rag.chroma_store import DEFAULT_COLLECTION, upsert_chroma
from app.rag.embed_chunks import embed_openai
from app.rag.pdf_to_text import extract_text_from_pdf

DEFAULT_CHUNK_SIZE = 1000
DEFAULT_OVERLAP = 200
DEFAULT_BATCH_SIZE = 100


class IngestPipelineError(Exception):
    """Raised when ingest cannot complete."""


@dataclass
class IngestResult:
    chunk_id_prefix: str
    filename: str
    characters_extracted: int
    num_chunks: int
    embedding_dim: int
    chroma_dir: str
    collection: str
    embedding_model: str


def ingest_pdf_bytes(
    *,
    pdf_bytes: bytes,
    filename: str,
    chunk_id_prefix: str,
    chroma_dir: Path,
    collection: str = DEFAULT_COLLECTION,
    embedding_model: str,
    openai_api_key: str,
    openai_base_url: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_OVERLAP,
    dimensions: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    org_id: str | None = None,
    document_id: str | None = None,
) -> IngestResult:
    """Full pipeline: PDF bytes -> text -> chunks -> embeddings -> Chroma upsert."""
    if not filename.lower().endswith(".pdf"):
        raise IngestPipelineError("Expected a .pdf file")
    if not pdf_bytes:
        raise IngestPipelineError("Empty file")

    suffix = Path(filename).suffix or ".pdf"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(pdf_bytes)

        text = extract_text_from_pdf(tmp_path)
        if not text.strip():
            raise IngestPipelineError(
                "No extractable text (empty or image-only PDF)."
            )
    finally:
        if tmp_path is not None and tmp_path.is_file():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return ingest_texts(
        sources=[(filename, text)],
        display_name=filename,
        chunk_id_prefix=chunk_id_prefix,
        chroma_dir=chroma_dir,
        collection=collection,
        embedding_model=embedding_model,
        openai_api_key=openai_api_key,
        openai_base_url=openai_base_url,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        dimensions=dimensions,
        batch_size=batch_size,
        org_id=org_id,
        document_id=document_id,
    )


def ingest_texts(
    *,
    sources: list[tuple[str, str]],
    display_name: str,
    chunk_id_prefix: str,
    chroma_dir: Path,
    collection: str = DEFAULT_COLLECTION,
    embedding_model: str,
    openai_api_key: str,
    openai_base_url: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_OVERLAP,
    dimensions: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    org_id: str | None = None,
    document_id: str | None = None,
    label_chunks: bool = False,
) -> IngestResult:
    """Chunk one or more ``(source_name, text)`` pairs into a single document.

    Each source is chunked separately so no chunk spans two sources, and each
    chunk records its own ``source_filename``. With ``label_chunks`` every
    chunk text is prefixed with ``[source_name]`` so the retrieved snippet
    says what it is about (useful for many short articles in one document).
    """
    if chunk_size < 1 or chunk_overlap < 0 or chunk_overlap >= chunk_size:
        raise IngestPipelineError(
            "Invalid chunk_size / chunk_overlap (overlap must be < chunk_size)"
        )
    api_key = (openai_api_key or "").strip()
    if not api_key:
        raise IngestPipelineError("KB_EMBEDDING_API_KEY is not configured")

    chunks: list[str] = []
    chunk_sources: list[str] = []
    characters = 0
    for source_name, text in sources:
        characters += len(text)
        for chunk in chunk_text(text, chunk_size, chunk_overlap):
            chunks.append(f"[{source_name}] {chunk}" if label_chunks else chunk)
            chunk_sources.append(source_name)
    if not chunks:
        raise IngestPipelineError("Chunking produced no segments")

    client = OpenAI(api_key=api_key, base_url=openai_base_url or None, max_retries=6)
    embeddings = embed_openai(
        client,
        chunks,
        model=embedding_model,
        batch_size=batch_size,
        dimensions=dimensions,
    )

    n = embeddings.shape[0]
    ids = [f"{chunk_id_prefix}_{i}" for i in range(n)]
    metadatas: list[dict] = []
    for i in range(n):
        meta: dict = {
            "chunk_index": i,
            "chunk_id_prefix": chunk_id_prefix,
            "source_filename": chunk_sources[i],
            "embedding_model": embedding_model,
        }
        if org_id is not None:
            meta["org_id"] = org_id
        if document_id is not None:
            meta["document_id"] = document_id
        metadatas.append(meta)

    upsert_chroma(
        chroma_dir=chroma_dir,
        collection_name=collection,
        embeddings=embeddings,
        texts=chunks,
        ids=ids,
        metadatas=metadatas,
        model_name=embedding_model,
    )

    return IngestResult(
        chunk_id_prefix=chunk_id_prefix,
        filename=display_name,
        characters_extracted=characters,
        num_chunks=n,
        embedding_dim=int(embeddings.shape[1]),
        chroma_dir=str(chroma_dir.resolve()),
        collection=collection,
        embedding_model=embedding_model,
    )
