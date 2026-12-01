"""
utils/config.py
───────────────
Centralised configuration loader.

All settings are drawn from environment variables (optionally loaded from a
.env file at the project root). Pydantic's BaseSettings validates types and
surfaces missing required variables with descriptive errors.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings  # pip: pydantic-settings

# Load .env from the project root (two levels up from this file)
load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")


class Settings(BaseSettings):
    """Project-wide settings with sensible defaults."""

    # ── LLM ──────────────────────────────────────────────────────────────────
    google_api_key: str = Field(default="", alias="GOOGLE_API_KEY")
    llm_model: str = Field(default="gemini-1.5-flash", alias="LLM_MODEL")
    llm_temperature: float = Field(default=0.0, alias="LLM_TEMPERATURE")

    # ── Embeddings ────────────────────────────────────────────────────────────
    embedding_model: str = Field(
        default="all-MiniLM-L6-v2", alias="EMBEDDING_MODEL"
    )

    # ── ChromaDB ─────────────────────────────────────────────────────────────
    chroma_persist_dir: Path = Field(
        default=Path("./data/chroma_db"), alias="CHROMA_PERSIST_DIR"
    )
    chroma_collection: str = Field(
        default="research_papers", alias="CHROMA_COLLECTION"
    )

    # ── ArXiv ────────────────────────────────────────────────────────────────
    arxiv_max_results: int = Field(default=5, alias="ARXIV_MAX_RESULTS")
    arxiv_download_pdfs: bool = Field(default=True, alias="ARXIV_DOWNLOAD_PDFS")
    paper_download_dir: Path = Field(
        default=Path("./data/papers"), alias="PAPER_DOWNLOAD_DIR"
    )

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO", alias="LOG_LEVEL"
    )

    @field_validator("chroma_persist_dir", "paper_download_dir", mode="before")
    @classmethod
    def _make_absolute(cls, v: str | Path) -> Path:
        """Resolve relative paths relative to the current working directory."""
        return Path(v).resolve()

    model_config = {"populate_by_name": True, "extra": "ignore"}


# Module-level singleton — import this everywhere.
settings = Settings()
