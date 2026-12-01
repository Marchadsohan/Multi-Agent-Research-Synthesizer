"""
utils/text_splitter.py
──────────────────────
Shared text-chunking logic.

Academic papers are structured differently from general web text:
  • Abstract + sections can be very long
  • We want overlapping windows so retrieval is robust

This module provides a single helper that wraps LangChain's
RecursiveCharacterTextSplitter with project-appropriate defaults.
"""

from __future__ import annotations

from typing import List

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from utils.logger import get_logger

log = get_logger(__name__)

# Default chunking parameters (tune as needed)
_CHUNK_SIZE = 1_000      # characters per chunk
_CHUNK_OVERLAP = 150     # character overlap between consecutive chunks


def split_documents(
    documents: List[Document],
    chunk_size: int = _CHUNK_SIZE,
    chunk_overlap: int = _CHUNK_OVERLAP,
) -> List[Document]:
    """
    Split a list of documents into overlapping text chunks.

    Preserves all metadata from the source document in every derived chunk,
    adding ``chunk_index`` and ``chunk_total`` fields for traceability.

    Args:
        documents: Source documents (one per paper or section).
        chunk_size: Maximum number of characters per chunk.
        chunk_overlap: Number of characters shared between adjacent chunks.

    Returns:
        A flat list of chunked :class:`Document` objects.
    """
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        # Academic separators in preference order
        separators=["\n\n", "\n", ". ", " ", ""],
        length_function=len,
        is_separator_regex=False,
    )

    chunks = splitter.split_documents(documents)

    # Annotate chunks with their position within the parent document
    # group them by source for indexing
    source_counters: dict[str, int] = {}
    for chunk in chunks:
        src = chunk.metadata.get("source", "unknown")
        source_counters[src] = source_counters.get(src, 0) + 1

    idx_counters: dict[str, int] = {}
    for chunk in chunks:
        src = chunk.metadata.get("source", "unknown")
        idx = idx_counters.get(src, 0)
        chunk.metadata["chunk_index"] = idx
        chunk.metadata["chunk_total"] = source_counters[src]
        idx_counters[src] = idx + 1

    log.debug(
        "Split %d source doc(s) → %d chunks (size=%d, overlap=%d)",
        len(documents),
        len(chunks),
        chunk_size,
        chunk_overlap,
    )
    return chunks
