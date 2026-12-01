"""
agents/extractor.py
───────────────────
The Extractor Agent.

Responsibilities:
  1. Receive the list of ingested paper metadata from the Fetcher Agent.
  2. For each paper, perform targeted RAG queries against ChromaDB to surface:
       • Technical methodology and model architecture
       • Datasets used for training/evaluation
       • Core algorithms or loss functions proposed
       • Reported performance benchmarks
  3. Return a structured list of ``PaperExtract`` objects — one per paper —
     consumed by the Synthesizer Agent.

LangChain integration:
  Uses an LCEL (LangChain Expression Language) RAG chain:
    retriever | format_docs | prompt | llm | StrOutputParser

  Unlike the Fetcher, the Extractor does NOT need an agentic loop — it runs
  a deterministic chain for each paper, making it faster and cheaper.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnablePassthrough
from langchain_google_genai import ChatGoogleGenerativeAI

from utils.config import settings
from utils.logger import get_logger
from utils.vector_store import build_retriever

log = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Output schema
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PaperExtract:
    """
    Structured extraction result for a single academic paper.

    Attributes:
        paper_id: ArXiv short ID.
        title: Paper title.
        authors: Comma-separated author names.
        published: Publication date string.
        arxiv_url: Link to the ArXiv abstract page.
        methodology: Description of the technical approach and model architecture.
        datasets: Datasets used for training and/or evaluation.
        algorithms: Core algorithms, loss functions, or novel components.
        benchmarks: Reported performance metrics and comparisons.
        limitations: Explicitly stated limitations or future work.
        raw_llm_output: Full LLM response (for debugging / audit).
    """

    paper_id: str
    title: str
    authors: str
    published: str
    arxiv_url: str
    methodology: str = ""
    datasets: str = ""
    algorithms: str = ""
    benchmarks: str = ""
    limitations: str = ""
    raw_llm_output: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Return a plain dict representation."""
        return asdict(self)


# ─────────────────────────────────────────────────────────────────────────────
# Prompt
# ─────────────────────────────────────────────────────────────────────────────

_EXTRACTION_SYSTEM = """\
You are the Extractor Agent in an academic research pipeline.
You have been given relevant text chunks retrieved from a research paper.
Your job is to extract specific technical information from those chunks.

Respond ONLY with a valid JSON object — no markdown fences, no preamble.
The JSON must contain exactly these keys:
  "methodology"  : string — the technical approach, model architecture, key design decisions
  "datasets"     : string — datasets used for training and/or evaluation (name, size, task)
  "algorithms"   : string — novel algorithms, loss functions, training procedures described
  "benchmarks"   : string — quantitative results, metrics, comparisons to baselines
  "limitations"  : string — stated limitations, failure modes, or future work (empty string if none mentioned)

If a field cannot be determined from the provided text, write "Not specified in provided context."
"""

_EXTRACTION_HUMAN = """\
Paper title: {title}
Authors: {authors}

--- Retrieved context chunks ---
{context}
--- End of context ---

Extract the five fields described above as a JSON object.
"""


# ─────────────────────────────────────────────────────────────────────────────
# Document formatter
# ─────────────────────────────────────────────────────────────────────────────

def _format_docs(docs) -> str:
    """
    Concatenate retrieved document chunks into a single context string.

    Each chunk is separated by a horizontal rule so the LLM can distinguish
    boundaries.

    Args:
        docs: List of :class:`~langchain_core.documents.Document` objects.

    Returns:
        Formatted multi-chunk string.
    """
    parts = []
    for i, doc in enumerate(docs, start=1):
        src = doc.metadata.get("source", "?")
        idx = doc.metadata.get("chunk_index", "?")
        total = doc.metadata.get("chunk_total", "?")
        parts.append(
            f"[Chunk {i} | {src} | {idx}/{total}]\n{doc.page_content}"
        )
    return "\n\n────────────────────────────────────────\n\n".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# Extraction queries — multiple targeted queries per paper
# ─────────────────────────────────────────────────────────────────────────────

_EXTRACTION_QUERIES = [
    "methodology model architecture technical approach",
    "dataset training evaluation benchmark results",
    "algorithm loss function training procedure",
    "limitations future work failure modes",
]


# ─────────────────────────────────────────────────────────────────────────────
# Extractor Agent
# ─────────────────────────────────────────────────────────────────────────────

class ExtractorAgent:
    """
    Runs a targeted RAG extraction chain for each ingested paper.

    For each paper it performs several retrieval queries (covering methodology,
    datasets, algorithms, benchmarks) then sends the aggregated context to the
    LLM for structured extraction.

    Attributes:
        llm: The underlying :class:`~langchain_openai.ChatOpenAI` instance.
    """

    def __init__(self) -> None:
        self.llm = ChatGoogleGenerativeAI(
            model=settings.llm_model,
            temperature=settings.llm_temperature,
            google_api_key=settings.google_api_key,
        )
        log.info("ExtractorAgent initialised (model: %s)", settings.llm_model)

    def _build_chain(self, paper_id: str):
        """
        Build an LCEL extraction chain scoped to a single paper.

        The chain:
          1. Retrieves chunks from ChromaDB filtered to this paper's ID.
          2. Formats them into a context string.
          3. Runs the extraction prompt through the LLM.
          4. Parses the output as a string (JSON post-processed externally).

        Args:
            paper_id: ArXiv short ID to filter ChromaDB retrieval.

        Returns:
            An LCEL Runnable.
        """
        retriever = build_retriever(k=8, filter_paper_ids=[paper_id])
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", _EXTRACTION_SYSTEM),
                ("human", _EXTRACTION_HUMAN),
            ]
        )
        chain = (
            {
                "context": retriever | _format_docs,
                "title": RunnablePassthrough(),
                "authors": RunnablePassthrough(),
            }
            | prompt
            | self.llm
            | StrOutputParser()
        )
        return chain

    def _extract_single(
        self, metadata: Dict[str, Any]
    ) -> PaperExtract:
        """
        Run the extraction chain for one paper and parse the JSON response.

        Multi-query retrieval: runs all extraction queries and unions the
        retrieved chunks before calling the LLM — this gives broader coverage
        of the paper's content.

        Args:
            metadata: Paper metadata dict from the Fetcher Agent.

        Returns:
            A :class:`PaperExtract` populated with extracted fields.
        """
        paper_id = metadata["paper_id"]
        title = metadata.get("title", "Unknown Title")
        authors = metadata.get("authors", "Unknown Authors")

        log.info("Extractor ▸ Processing paper: [bold]%s[/bold]", title)

        # --- Multi-query retrieval: gather chunks for all query aspects ---
        retriever = build_retriever(k=5, filter_paper_ids=[paper_id])
        seen_ids: set[str] = set()
        all_docs = []

        for q in _EXTRACTION_QUERIES:
            docs = retriever.invoke(q)
            for doc in docs:
                # Deduplicate by chunk position to avoid inflating context
                uid = f"{doc.metadata.get('source','?')}::{doc.metadata.get('chunk_index','?')}"
                if uid not in seen_ids:
                    seen_ids.add(uid)
                    all_docs.append(doc)

        context = _format_docs(all_docs)
        log.debug(
            "Extractor ▸ %d unique chunks retrieved for '%s'",
            len(all_docs),
            paper_id,
        )

        # --- LLM extraction call ---
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", _EXTRACTION_SYSTEM),
                ("human", _EXTRACTION_HUMAN),
            ]
        )
        chain = prompt | self.llm | StrOutputParser()

        raw_output: str = chain.invoke(
            {"context": context, "title": title, "authors": authors}
        )

        # --- Parse JSON response ---
        extracted: Dict[str, str] = {}
        try:
            # Strip potential markdown fences the model might add despite instructions
            clean = raw_output.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
            extracted = json.loads(clean)
        except json.JSONDecodeError as exc:
            log.warning(
                "Extractor ▸ JSON parse failed for '%s': %s — using raw output",
                paper_id,
                exc,
            )
            # Fallback: store everything in methodology
            extracted = {"methodology": raw_output}

        return PaperExtract(
            paper_id=paper_id,
            title=title,
            authors=authors,
            published=metadata.get("published", ""),
            arxiv_url=metadata.get("arxiv_url", ""),
            methodology=extracted.get("methodology", ""),
            datasets=extracted.get("datasets", ""),
            algorithms=extracted.get("algorithms", ""),
            benchmarks=extracted.get("benchmarks", ""),
            limitations=extracted.get("limitations", ""),
            raw_llm_output=raw_output,
        )

    def run(self, paper_metadata_list: List[Dict[str, Any]]) -> List[PaperExtract]:
        """
        Extract structured information from all ingested papers.

        Args:
            paper_metadata_list: List of paper metadata dicts produced by the
                                 Fetcher Agent's ``ingest_papers`` tool.

        Returns:
            Ordered list of :class:`PaperExtract` objects (one per paper).
        """
        log.info(
            "[bold cyan]═══ EXTRACTOR AGENT ═══[/bold cyan] (%d papers)",
            len(paper_metadata_list),
        )
        extracts: List[PaperExtract] = []
        for meta in paper_metadata_list:
            extract = self._extract_single(meta)
            extracts.append(extract)

        log.info(
            "Extractor ▸ Extraction complete — %d papers processed", len(extracts)
        )
        return extracts
