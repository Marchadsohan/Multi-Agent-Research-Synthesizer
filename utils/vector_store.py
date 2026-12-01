"""
utils/vector_store.py
─────────────────────
ChromaDB wrapper providing:
  • A singleton persistent client
  • Utility functions for upserting document chunks
  • A retriever factory consumed by the Extractor Agent

The embedding function uses a local HuggingFace sentence-transformer model
(via PyTorch) so no external embedding API key is required.
"""

from __future__ import annotations

import hashlib
from typing import List

import chromadb
from chromadb.config import Settings as ChromaSettings
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document
from langchain_core.vectorstores import VectorStoreRetriever
from langchain_huggingface import HuggingFaceEmbeddings

from utils.config import settings
from utils.logger import get_logger

log = get_logger(__name__)


# ── Embedding model (PyTorch-backed, runs locally) ────────────────────────────

def _build_embedding_function() -> HuggingFaceEmbeddings:
    """
    Instantiate a HuggingFace sentence-transformer embedding model.

    The model is downloaded on first use and cached by the transformers library.
    Subsequent calls are fast (served from disk cache).

    Returns:
        A LangChain-compatible :class:`HuggingFaceEmbeddings` instance.
    """
    log.info("Loading embedding model: [bold]%s[/bold]", settings.embedding_model)
    return HuggingFaceEmbeddings(
        model_name=settings.embedding_model,
        model_kwargs={"device": "cpu"},   # change to "cuda" if GPU is available
        encode_kwargs={"normalize_embeddings": True},
    )


_embeddings: HuggingFaceEmbeddings | None = None


def get_embeddings() -> HuggingFaceEmbeddings:
    """Return the module-level embedding singleton (lazy initialisation)."""
    global _embeddings
    if _embeddings is None:
        _embeddings = _build_embedding_function()
    return _embeddings


# ── ChromaDB client ───────────────────────────────────────────────────────────

def get_chroma_client() -> chromadb.ClientAPI:
    """
    Return a persistent ChromaDB client writing to the configured directory.

    Returns:
        A :class:`chromadb.ClientAPI` instance.
    """
    settings.chroma_persist_dir.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(
        path=str(settings.chroma_persist_dir),
        settings=ChromaSettings(anonymized_telemetry=False),
    )


# ── LangChain Chroma vector store ─────────────────────────────────────────────

def get_vector_store() -> Chroma:
    """
    Return a LangChain Chroma vector store bound to the persistent collection.

    Creates the collection if it does not exist.

    Returns:
        A :class:`~langchain_community.vectorstores.Chroma` instance.
    """
    return Chroma(
        client=get_chroma_client(),
        collection_name=settings.chroma_collection,
        embedding_function=get_embeddings(),
    )


# ── Ingestion helpers ─────────────────────────────────────────────────────────

def _stable_id(text: str, paper_id: str, chunk_index: int) -> str:
    """
    Generate a deterministic document ID from content + position.

    Using a stable ID allows safe re-ingestion without duplicates.

    Args:
        text: The chunk text (used for hashing).
        paper_id: Unique identifier of the source paper.
        chunk_index: Position of this chunk within the paper.

    Returns:
        A hex digest string.
    """
    payload = f"{paper_id}::{chunk_index}::{text[:64]}"
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def ingest_documents(
    documents: List[Document],
    paper_id: str,
) -> int:
    """
    Upsert a list of LangChain :class:`Document` objects into ChromaDB.

    Each document is assigned a stable ID so the operation is idempotent —
    re-running the pipeline does not create duplicate chunks.

    Args:
        documents: Chunked documents to store.
        paper_id: Identifier of the originating paper (used for ID generation
                  and stored in metadata for filtering).

    Returns:
        Number of chunks stored.
    """
    store = get_vector_store()

    ids = [_stable_id(doc.page_content, paper_id, i) for i, doc in enumerate(documents)]

    # Attach paper_id to every chunk's metadata for later filtering
    for doc in documents:
        doc.metadata.setdefault("paper_id", paper_id)

    store.add_documents(documents=documents, ids=ids)
    log.info("Stored [bold]%d[/bold] chunks for paper '%s'", len(documents), paper_id)
    return len(documents)


# ── Retrieval helpers ─────────────────────────────────────────────────────────

def build_retriever(
    k: int = 6,
    filter_paper_ids: List[str] | None = None,
) -> VectorStoreRetriever:
    """
    Build a LangChain retriever over the vector store.

    Args:
        k: Number of chunks to return per query.
        filter_paper_ids: Optional list of paper IDs to restrict search scope.
                          If ``None``, the entire collection is searched.

    Returns:
        A :class:`~langchain_core.vectorstores.VectorStoreRetriever`.
    """
    store = get_vector_store()
    search_kwargs: dict = {"k": k}

    if filter_paper_ids:
        # ChromaDB where-filter — match any of the listed IDs
        search_kwargs["filter"] = {
            "paper_id": {"$in": filter_paper_ids}
        }

    return store.as_retriever(search_type="similarity", search_kwargs=search_kwargs)
