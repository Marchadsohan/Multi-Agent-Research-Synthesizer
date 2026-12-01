"""
test_setup.py
-------------
Quick sanity-check script -- verifies every import and dependency works
WITHOUT making any API calls or spending tokens.

Run:
    .venv\Scripts\python test_setup.py
"""
import sys
# Force UTF-8 on Windows
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

def check(label: str, fn):
    try:
        fn()
        print(f"  [OK]  {label}")
        return True
    except Exception as e:
        print(f"  [FAIL] {label}: {e}")
        return False

print("\n-- Dependency checks ------------------------------------------")

check("langchain-core",          lambda: __import__("langchain_core"))
check("langchain-openai",        lambda: __import__("langchain_openai"))
check("langchain-community",     lambda: __import__("langchain_community"))
check("langchain-google-genai",  lambda: __import__("langchain_google_genai"))
check("chromadb",                lambda: __import__("chromadb"))
check("sentence-transformers",   lambda: __import__("sentence_transformers"))
check("torch",                   lambda: __import__("torch"))
check("arxiv",                   lambda: __import__("arxiv"))
check("pymupdf (fitz)",          lambda: __import__("fitz"))
check("pydantic-settings",       lambda: __import__("pydantic_settings"))
check("rich",                    lambda: __import__("rich"))
check("tenacity",                lambda: __import__("tenacity"))
check("python-dotenv",           lambda: __import__("dotenv"))

print("\n-- Project module checks ---------------------------------------")
check("utils.config",            lambda: __import__("utils.config"))
check("utils.logger",            lambda: __import__("utils.logger"))
check("utils.vector_store",      lambda: __import__("utils.vector_store"))
check("utils.text_splitter",     lambda: __import__("utils.text_splitter"))
check("agents.fetcher",          lambda: __import__("agents.fetcher"))
check("agents.extractor",        lambda: __import__("agents.extractor"))
check("agents.synthesizer",      lambda: __import__("agents.synthesizer"))

print("\n-- Config check -----------------------------------------------")
from utils.config import settings
print(f"  LLM model    : {settings.llm_model}")
print(f"  Embedding    : {settings.embedding_model}")
print(f"  ChromaDB dir : {settings.chroma_persist_dir}")
print(f"  ArXiv results: {settings.arxiv_max_results}")
api_ok = settings.google_api_key and settings.google_api_key != "YOUR_API_KEY_HERE"
print(f"  Google API key: {'[SET]' if api_ok else '[NOT SET] -- edit .env'}")

print("\n-- ChromaDB smoke test ----------------------------------------")
def _chroma_smoke():
    from utils.vector_store import get_chroma_client
    client = get_chroma_client()
    col = client.get_or_create_collection("smoketest")
    client.delete_collection("smoketest")
check("ChromaDB create/delete collection", _chroma_smoke)

print("\n-- ArXiv API smoke test ---------------------------------------")
def _arxiv_smoke():
    import arxiv
    client = arxiv.Client(page_size=1, delay_seconds=0, num_retries=1)
    results = list(client.results(arxiv.Search(query="transformer attention", max_results=1)))
    assert len(results) == 1, "Expected 1 result"
    print(f"       Sample paper: '{results[0].title[:60]}...'")
check("ArXiv API (1 result)", _arxiv_smoke)

print("\nDone.\n")
