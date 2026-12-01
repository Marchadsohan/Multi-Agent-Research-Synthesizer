"""
agents/fetcher.py
─────────────────
The Fetcher Agent.

Responsibilities:
  1. Accept a natural-language research query.
  2. Use an LLM tool call to convert it into focused ArXiv search terms.
  3. Query the ArXiv API and retrieve the top N paper metadata records.
  4. Optionally download full PDFs; fall back to abstracts when disabled.
  5. Chunk and store every paper into ChromaDB via the vector store utility.
  6. Return a structured list of ingested paper metadata for downstream agents.

LangChain integration:
  The agent is implemented as a ReAct-style tool-calling agent backed by an
  OpenAI function-calling model. It has access to two @tool functions:
    • arxiv_search  — queries ArXiv and returns metadata
    • ingest_papers — downloads & stores papers into ChromaDB

Design notes:
  • Retry logic (via tenacity) wraps all network calls.
  • PDF extraction uses PyMuPDF (fitz); if extraction fails the abstract is used.
  • Ingestion is idempotent: re-running the same query does not duplicate chunks.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List

import arxiv
import pymupdf as fitz  # PyMuPDF (replaces legacy fitz import)
from langchain_classic.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.documents import Document
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI
from tenacity import retry, stop_after_attempt, wait_exponential

from utils.config import settings
from utils.logger import get_logger
from utils.text_splitter import split_documents
from utils.vector_store import ingest_documents

log = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# ArXiv helpers
# ─────────────────────────────────────────────────────────────────────────────

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=10))
def _query_arxiv(search_query: str, max_results: int) -> List[arxiv.Result]:
    """
    Execute an ArXiv search with retry on transient errors.

    Args:
        search_query: ArXiv query string (e.g., ``ti:transformer AND abs:attention``).
        max_results: Maximum number of results to fetch.

    Returns:
        A list of :class:`arxiv.Result` objects sorted by relevance.
    """
    client = arxiv.Client(page_size=max_results, delay_seconds=1, num_retries=3)
    search = arxiv.Search(
        query=search_query,
        max_results=max_results,
        sort_by=arxiv.SortCriterion.Relevance,
    )
    return list(client.results(search))


def _extract_pdf_text(pdf_path: Path) -> str:
    """
    Extract plain text from a PDF using PyMuPDF.

    Strips excessive whitespace and page-break artefacts.

    Args:
        pdf_path: Local path to the PDF file.

    Returns:
        Extracted text string, or empty string on failure.
    """
    try:
        doc = fitz.open(str(pdf_path))
        texts = []
        for page in doc:
            texts.append(page.get_text("text"))
        doc.close()
        raw = "\n".join(texts)
        # Collapse 3+ newlines → 2, strip trailing spaces
        return re.sub(r"\n{3,}", "\n\n", raw).strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("PDF extraction failed for %s: %s", pdf_path.name, exc)
        return ""


def _download_pdf(result: arxiv.Result, download_dir: Path) -> Path | None:
    """
    Download a paper PDF and return its local path.

    Args:
        result: An ArXiv result object.
        download_dir: Directory to save the PDF.

    Returns:
        Path to the downloaded file, or ``None`` on failure.
    """
    download_dir.mkdir(parents=True, exist_ok=True)
    safe_id = result.get_short_id().replace("/", "_").replace(".", "_")
    pdf_path = download_dir / f"{safe_id}.pdf"

    if pdf_path.exists():
        log.debug("PDF already cached: %s", pdf_path.name)
        return pdf_path

    try:
        result.download_pdf(dirpath=str(download_dir), filename=pdf_path.name)
        log.info("Downloaded PDF: %s", pdf_path.name)
        return pdf_path
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not download PDF for %s: %s", result.title, exc)
        return None


def _build_document_from_result(result: arxiv.Result) -> tuple[Document, dict]:
    """
    Build a LangChain Document and a metadata dict from an ArXiv result.

    If PDF download is enabled and succeeds, the full text is used as content;
    otherwise the abstract is used.

    Args:
        result: ArXiv search result.

    Returns:
        A tuple of (Document, paper_metadata_dict).
    """
    paper_id = result.get_short_id()
    authors = [a.name for a in result.authors]

    metadata: Dict[str, Any] = {
        "paper_id": paper_id,
        "title": result.title,
        "authors": ", ".join(authors[:5]),
        "published": str(result.published.date()),
        "arxiv_url": result.entry_id,
        "source": f"arxiv:{paper_id}",
    }

    content: str = result.summary  # default: abstract only

    if settings.arxiv_download_pdfs:
        pdf_path = _download_pdf(result, settings.paper_download_dir)
        if pdf_path:
            full_text = _extract_pdf_text(pdf_path)
            if full_text:
                content = full_text
                metadata["source_type"] = "pdf"
                metadata["pdf_path"] = str(pdf_path)
            else:
                metadata["source_type"] = "abstract_fallback"
        else:
            metadata["source_type"] = "abstract_fallback"
    else:
        metadata["source_type"] = "abstract"

    doc = Document(page_content=content, metadata=metadata)
    return doc, metadata


# ─────────────────────────────────────────────────────────────────────────────
# LangChain Tools
# ─────────────────────────────────────────────────────────────────────────────

@tool
def arxiv_search(query: str) -> List[Dict[str, Any]]:
    """
    Search ArXiv for academic papers matching the given query string.

    Use ArXiv query syntax where possible (e.g., ``ti:BERT abs:attention``).
    Returns a list of paper metadata dicts with keys: paper_id, title,
    authors, published, arxiv_url, abstract_snippet.

    Args:
        query: ArXiv search query.

    Returns:
        List of paper metadata dicts.
    """
    log.info("Fetcher ▸ ArXiv search: [italic]%s[/italic]", query)
    results = _query_arxiv(query, max_results=settings.arxiv_max_results)

    papers = []
    for r in results:
        papers.append(
            {
                "paper_id": r.get_short_id(),
                "title": r.title,
                "authors": [a.name for a in r.authors[:5]],
                "published": str(r.published.date()),
                "arxiv_url": r.entry_id,
                "abstract_snippet": r.summary[:300] + "...",
            }
        )

    log.info("Fetcher ▸ Found %d papers", len(papers))
    return papers


@tool
def ingest_papers(paper_ids: List[str]) -> Dict[str, Any]:
    """
    Download and ingest the specified ArXiv papers into ChromaDB.

    Fetches full text (or abstract) for each paper ID, chunks the text,
    and stores it in the vector store.  Returns ingestion statistics.

    Args:
        paper_ids: List of ArXiv paper IDs to ingest (e.g., ``["2305.10601"]``).

    Returns:
        A dict with keys ``ingested`` (count), ``total_chunks`` (int),
        and ``paper_metadata`` (list of metadata dicts).
    """
    log.info("Fetcher ▸ Ingesting %d papers into ChromaDB…", len(paper_ids))

    client = arxiv.Client(page_size=10, delay_seconds=1, num_retries=3)
    id_list = paper_ids
    search = arxiv.Search(id_list=id_list)
    results = list(client.results(search))

    all_metadata: List[Dict[str, Any]] = []
    total_chunks = 0

    for result in results:
        doc, metadata = _build_document_from_result(result)
        chunks = split_documents([doc])
        n = ingest_documents(chunks, paper_id=metadata["paper_id"])
        total_chunks += n
        all_metadata.append(metadata)
        time.sleep(0.5)  # polite delay between downloads

    summary = {
        "ingested": len(all_metadata),
        "total_chunks": total_chunks,
        "paper_metadata": all_metadata,
    }
    log.info(
        "Fetcher ▸ Ingestion complete — %d papers, %d chunks",
        summary["ingested"],
        summary["total_chunks"],
    )
    return summary


# ─────────────────────────────────────────────────────────────────────────────
# Fetcher Agent
# ─────────────────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are the Fetcher Agent in a multi-agent academic research pipeline.

Your job is to:
1. Translate the user's natural-language research query into an effective ArXiv search string.
   - Use ArXiv field codes: ti: (title), abs: (abstract), au: (author), cat: (category).
   - Combine terms with AND / OR where useful.
2. Call the `arxiv_search` tool with your query.
3. Select the most relevant papers (up to {max_results}) and extract their `paper_id` values.
4. Call the `ingest_papers` tool with those IDs.
5. Return a JSON object with:
   - "query_used": the ArXiv query string you used
   - "paper_metadata": the list of metadata dicts returned by ingest_papers
   - "total_chunks": total chunks stored

Be thorough but concise. If the query is ambiguous, pick the most specific interpretation.
"""


class FetcherAgent:
    """
    Wraps the Fetcher LangChain tool-calling agent.

    Attributes:
        executor: The underlying :class:`~langchain.agents.AgentExecutor`.
    """

    def __init__(self) -> None:
        llm = ChatGoogleGenerativeAI(
            model=settings.llm_model,
            temperature=settings.llm_temperature,
            google_api_key=settings.google_api_key,
        )

        tools = [arxiv_search, ingest_papers]

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    _SYSTEM_PROMPT.format(max_results=settings.arxiv_max_results),
                ),
                ("human", "{input}"),
                ("placeholder", "{agent_scratchpad}"),
            ]
        )

        agent = create_tool_calling_agent(llm=llm, tools=tools, prompt=prompt)
        self.executor = AgentExecutor(
            agent=agent,
            tools=tools,
            verbose=True,
            return_intermediate_steps=True,
            max_iterations=10,
            handle_parsing_errors=True,
        )
        log.info("FetcherAgent initialised (model: %s)", settings.llm_model)

    def run(self, query: str) -> Dict[str, Any]:
        """
        Execute the fetcher pipeline for a given research query.

        Args:
            query: Natural-language research query from the user.

        Returns:
            A dict containing ``query_used``, ``paper_metadata``, and
            ``total_chunks`` as described in the system prompt.
        """
        log.info("[bold cyan]═══ FETCHER AGENT ═══[/bold cyan]")
        result = self.executor.invoke({"input": query})
        return result
