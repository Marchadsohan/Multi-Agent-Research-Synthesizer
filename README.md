# 🔬 Multi-Agent Research Synthesizer

A production-ready Python system that autonomously fetches academic papers from ArXiv, extracts technical details via RAG, and synthesises a cohesive research report — all powered by a three-agent LangChain pipeline.

---

## Architecture

```
User Query
    │
    ▼
┌─────────────────────────────────────────┐
│          Fetcher Agent                  │
│  LLM → ArXiv API → PDF/Abstract        │
│  → ChromaDB (persistent vector store)  │
└─────────────────────────────────────────┘
    │  paper_metadata[]
    ▼
┌─────────────────────────────────────────┐
│          Extractor Agent                │
│  Multi-query RAG (ChromaDB)            │
│  → PaperExtract (methodology,          │
│    datasets, algorithms, benchmarks)   │
└─────────────────────────────────────────┘
    │  PaperExtract[]
    ▼
┌─────────────────────────────────────────┐
│         Synthesizer Agent               │
│  LCEL chain → Markdown report          │
│  → ./reports/<topic>_<timestamp>.md    │
└─────────────────────────────────────────┘
```

## Project Structure

```
multi_agent_research_synthesizer/
├── agents/
│   ├── __init__.py
│   ├── fetcher.py        # Stage 1 — ArXiv search + ChromaDB ingestion
│   ├── extractor.py      # Stage 2 — RAG extraction chain
│   └── synthesizer.py    # Stage 3 — Synthesis report generation
├── utils/
│   ├── __init__.py
│   ├── config.py         # Pydantic settings (env vars)
│   ├── logger.py         # Rich logging
│   ├── text_splitter.py  # Document chunking
│   └── vector_store.py   # ChromaDB + HuggingFace embeddings
├── data/
│   ├── chroma_db/        # Persistent vector store (auto-created)
│   └── papers/           # Downloaded PDFs (auto-created)
├── reports/              # Generated Markdown reports (auto-created)
├── main.py               # Orchestration entry point
├── requirements.txt
├── .env.example
└── .gitignore
```

## Quickstart

### 1. Clone & Install

```bash
# Create a virtual environment
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

### 2. Configure Environment

```bash
cp .env.example .env
# Edit .env and set GOOGLE_API_KEY (and any other settings)
```

### 3. Run

```bash
# Interactive mode
python main.py

# Non-interactive
python main.py --query "vision transformers for image segmentation"

# Windows PowerShell (UTF-8 output for Rich console symbols)
$env:PYTHONUTF8=1; .venv\Scripts\python.exe main.py --query "vision transformers for image segmentation"

# Use abstracts only (faster, no PDF download)
# Set ARXIV_DOWNLOAD_PDFS=false in .env

# Skip fetching — use already-ingested papers
python main.py --query "my topic" --skip-fetch --paper-ids 2010.11929 2303.17580
```

## Configuration

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_API_KEY` | — | **Required.** Google Gemini API key |
| `LLM_MODEL` | `gemini-1.5-flash` | Gemini model name (e.g. `gemini-3.5-flash-lite`) |
| `LLM_TEMPERATURE` | `0.0` | Temperature for extraction (0 = deterministic) |
| `EMBEDDING_MODEL` | `all-MiniLM-L6-v2` | HuggingFace sentence-transformer |
| `ARXIV_MAX_RESULTS` | `5` | Papers to fetch per query |
| `ARXIV_DOWNLOAD_PDFS` | `true` | Download full PDFs (vs. abstracts only) |
| `CHROMA_PERSIST_DIR` | `./data/chroma_db` | ChromaDB storage location |
| `CHROMA_COLLECTION` | `research_papers` | ChromaDB collection name |

## Agent Details

### Fetcher Agent (`agents/fetcher.py`)
- **Type**: Tool-calling ReAct agent (`create_tool_calling_agent`)
- **Tools**: `arxiv_search`, `ingest_papers`
- **Behaviour**: Translates the user query into ArXiv field-code syntax, searches, selects the top papers, downloads PDFs (with abstract fallback), chunks and upserts into ChromaDB

### Extractor Agent (`agents/extractor.py`)
- **Type**: LCEL chain (no agent loop — deterministic)
- **RAG**: Multi-query retrieval — 4 targeted queries per paper, deduplicated chunks
- **Output**: Structured `PaperExtract` dataclass with `methodology`, `datasets`, `algorithms`, `benchmarks`, `limitations`

### Synthesizer Agent (`agents/synthesizer.py`)
- **Type**: LCEL chain with optional batching + meta-merge pass
- **Output**: 9-section Markdown report saved to `./reports/`
- **Batching**: Papers > 5 are processed in batches then merged to avoid context overflow

## Swapping the LLM Provider

The LLM is instantiated in each agent. To switch providers:

```python
# Anthropic Claude
from langchain_anthropic import ChatAnthropic
llm = ChatAnthropic(model="claude-3-5-sonnet-20241022", ...)

# Google Gemini
from langchain_google_genai import ChatGoogleGenerativeAI
llm = ChatGoogleGenerativeAI(model="gemini-1.5-pro", ...)
```

## Notes

- **Idempotent ingestion**: Re-running the same query does not duplicate ChromaDB chunks (stable SHA-256 IDs).
- **PyTorch embeddings**: The `all-MiniLM-L6-v2` model runs entirely locally — no embedding API key required.
- **GPU support**: Change `"device": "cpu"` → `"device": "cuda"` in `utils/vector_store.py` if a GPU is available.
