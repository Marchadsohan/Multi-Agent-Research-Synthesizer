"""
main.py
───────
Orchestration entry point for the Multi-Agent Research Synthesizer.

Pipeline:
  User Query
      │
      ▼
  ┌──────────────────┐
  │  Fetcher Agent   │  → ArXiv API → PDF/Abstract → ChromaDB
  └──────────────────┘
      │  paper_metadata[]
      ▼
  ┌──────────────────┐
  │ Extractor Agent  │  → ChromaDB (RAG) → PaperExtract[]
  └──────────────────┘
      │  PaperExtract[]
      ▼
  ┌──────────────────┐
  │Synthesizer Agent │  → Synthesis Report (Markdown)
  └──────────────────┘
      │
      ▼
  Console + ./reports/<filename>.md

Usage:
    # Interactive mode (prompts for query)
    python main.py

    # Non-interactive mode
    python main.py --query "attention mechanisms in vision transformers"

    # Skip fetching (use existing ChromaDB contents)
    python main.py --query "..." --skip-fetch

    # Dry-run (fetch only, no synthesis)
    python main.py --query "..." --dry-run

Environment:
    Copy .env.example to .env and populate OPENAI_API_KEY before running.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# Max pipeline-level retries when the API is overloaded (503 UNAVAILABLE)
_PIPELINE_RETRY_LIMIT = 5
_PIPELINE_RETRY_WAIT  = 30  # seconds between retries

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule

from agents.extractor import ExtractorAgent, PaperExtract
from agents.fetcher import FetcherAgent
from agents.synthesizer import SynthesizerAgent
from utils.logger import get_logger

log = get_logger(__name__)
console = Console()


# ─────────────────────────────────────────────────────────────────────────────
# Pipeline state — passed between agents
# ─────────────────────────────────────────────────────────────────────────────

class PipelineState:
    """
    Carries data flowing through the three-agent pipeline.

    Attributes:
        query: Original user research query.
        fetcher_output: Raw dict returned by the Fetcher AgentExecutor.
        paper_metadata: Extracted list of paper metadata dicts.
        extracts: List of structured PaperExtract objects.
        final_report: Markdown report string from the Synthesizer.
        elapsed_seconds: Per-stage timing information.
    """

    def __init__(self, query: str) -> None:
        self.query: str = query
        self.fetcher_output: Dict[str, Any] = {}
        self.paper_metadata: List[Dict[str, Any]] = []
        self.extracts: List[PaperExtract] = []
        self.final_report: str = ""
        self.elapsed_seconds: Dict[str, float] = {}

    def summary(self) -> str:
        """Return a human-readable pipeline summary."""
        lines = [
            f"Query         : {self.query}",
            f"Papers fetched: {len(self.paper_metadata)}",
            f"Papers extracted: {len(self.extracts)}",
            f"Report length : {len(self.final_report):,} chars",
        ]
        for stage, t in self.elapsed_seconds.items():
            lines.append(f"  ⏱  {stage}: {t:.1f}s")
        return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# Stage runners
# ─────────────────────────────────────────────────────────────────────────────

def run_fetcher(state: PipelineState) -> None:
    """
    Execute the Fetcher Agent and populate ``state.paper_metadata``.

    Args:
        state: Shared pipeline state object (mutated in place).
    """
    console.rule("[bold blue]Stage 1 — Fetcher Agent[/bold blue]")
    t0 = time.monotonic()

    agent = FetcherAgent()
    result = agent.run(state.query)

    state.fetcher_output = result

    # The AgentExecutor returns {"output": "...", "intermediate_steps": [...]}
    # The actual metadata is embedded in intermediate steps or the output string.
    # We recover it from the last ingest_papers tool call result.
    paper_metadata = _extract_paper_metadata(result)
    state.paper_metadata = paper_metadata

    state.elapsed_seconds["Fetcher"] = time.monotonic() - t0
    console.print(
        Panel(
            f"✅ Fetched and ingested [bold]{len(paper_metadata)}[/bold] papers",
            border_style="green",
        )
    )


def run_extractor(state: PipelineState) -> None:
    """
    Execute the Extractor Agent and populate ``state.extracts``.

    Args:
        state: Shared pipeline state object (mutated in place).
    """
    console.rule("[bold blue]Stage 2 — Extractor Agent[/bold blue]")
    t0 = time.monotonic()

    agent = ExtractorAgent()
    state.extracts = agent.run(state.paper_metadata)

    state.elapsed_seconds["Extractor"] = time.monotonic() - t0
    console.print(
        Panel(
            f"✅ Extracted details from [bold]{len(state.extracts)}[/bold] papers",
            border_style="green",
        )
    )


def run_synthesizer(state: PipelineState) -> None:
    """
    Execute the Synthesizer Agent and populate ``state.final_report``.

    Args:
        state: Shared pipeline state object (mutated in place).
    """
    console.rule("[bold blue]Stage 3 — Synthesizer Agent[/bold blue]")
    t0 = time.monotonic()

    agent = SynthesizerAgent()
    state.final_report = agent.run(
        topic=state.query,
        extracts=state.extracts,
        save_to_disk=True,
    )

    state.elapsed_seconds["Synthesizer"] = time.monotonic() - t0
    console.print(
        Panel(
            f"✅ Report generated ([bold]{len(state.final_report):,}[/bold] characters)",
            border_style="green",
        )
    )


# ─────────────────────────────────────────────────────────────────────────────
# Metadata recovery helper
# ─────────────────────────────────────────────────────────────────────────────

def _extract_paper_metadata(
    fetcher_result: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    Pull paper metadata out of the Fetcher AgentExecutor result.

    The AgentExecutor stores tool outputs inside ``intermediate_steps`` as
    ``(AgentAction, tool_output)`` tuples. We scan for the last ``ingest_papers``
    tool call and return its ``paper_metadata`` list.

    Args:
        fetcher_result: Raw dict from :meth:`FetcherAgent.run`.

    Returns:
        List of paper metadata dicts; empty list if extraction fails.
    """
    intermediate = fetcher_result.get("intermediate_steps", [])

    for action, tool_output in reversed(intermediate):
        tool_name = getattr(action, "tool", "")
        if tool_name == "ingest_papers":
            if isinstance(tool_output, dict):
                return tool_output.get("paper_metadata", [])
            if isinstance(tool_output, str):
                try:
                    data = json.loads(tool_output)
                    return data.get("paper_metadata", [])
                except json.JSONDecodeError:
                    pass

    # Fallback: try to parse the final output string
    output_str: str = fetcher_result.get("output", "{}")
    try:
        data = json.loads(output_str)
        return data.get("paper_metadata", [])
    except (json.JSONDecodeError, TypeError):
        log.warning(
            "Could not extract paper_metadata from Fetcher output. "
            "Using empty list — Extractor will have no papers to process."
        )
        return []


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    """Return the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Multi-Agent Research Synthesizer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--query", "-q",
        type=str,
        default=None,
        help="Research query (prompted interactively if omitted)",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        default=False,
        help=(
            "Skip the Fetcher stage and use existing ChromaDB contents. "
            "Requires --paper-ids."
        ),
    )
    parser.add_argument(
        "--paper-ids",
        nargs="*",
        default=None,
        metavar="ID",
        help="ArXiv paper IDs to use when --skip-fetch is set.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Run only the Fetcher stage; skip Extractor and Synthesizer.",
    )
    parser.add_argument(
        "--no-display",
        action="store_true",
        default=False,
        help="Suppress rich Markdown rendering of the final report.",
    )
    return parser


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main(argv: Optional[List[str]] = None) -> int:
    """
    Orchestrate the three-agent pipeline end-to-end.

    Args:
        argv: Command-line arguments (defaults to ``sys.argv``).

    Returns:
        Exit code (0 = success, 1 = error).
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    # ── Banner ────────────────────────────────────────────────────────────────
    console.print(
        Panel.fit(
            "[bold magenta]Multi-Agent Research Synthesizer[/bold magenta]\n"
            "[dim]Fetcher → Extractor → Synthesizer[/dim]",
            border_style="magenta",
        )
    )

    # ── Query input ───────────────────────────────────────────────────────────
    query: str = args.query or console.input(
        "[bold yellow]Enter your research query:[/bold yellow] "
    ).strip()

    if not query:
        console.print("[red]Error:[/red] Research query cannot be empty.")
        return 1

    state = PipelineState(query=query)
    overall_start = time.monotonic()

    for attempt in range(1, _PIPELINE_RETRY_LIMIT + 1):
      try:
        _run_pipeline(args, state)
        break   # success — exit retry loop
      except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        return 130
      except Exception as exc:
        exc_str = str(exc)
        is_unavailable = "503" in exc_str or "UNAVAILABLE" in exc_str.upper()
        if is_unavailable and attempt < _PIPELINE_RETRY_LIMIT:
            console.print(
                f"[yellow]⚠ API overloaded (attempt {attempt}/{_PIPELINE_RETRY_LIMIT}). "
                f"Waiting {_PIPELINE_RETRY_WAIT}s before retry…[/yellow]"
            )
            time.sleep(_PIPELINE_RETRY_WAIT)
            # Reset state for clean retry
            state = PipelineState(query=query)
            continue
        log.exception("Pipeline failed with unhandled exception: %s", exc)
        console.print(f"[red bold]Pipeline error:[/red bold] {exc}")
        return 1

    # ── Results ───────────────────────────────────────────────────────────────
    total_elapsed = time.monotonic() - overall_start
    state.elapsed_seconds["Total"] = total_elapsed

    console.rule("[bold green]Pipeline Complete[/bold green]")
    console.print(state.summary())

    if not args.no_display and state.final_report:
        console.rule("[bold]Synthesis Report Preview[/bold]")
        preview = state.final_report[:3000]
        if len(state.final_report) > 3000:
            preview += "\n\n*(truncated — see full report in ./reports/)*"
        console.print(Markdown(preview))

    return 0


def _run_pipeline(args: argparse.Namespace, state: "PipelineState") -> None:
    """Execute stages 1-3, raising on any error so the caller can retry."""
    # ── Stage 1: Fetch ────────────────────────────────────────────────────
    if args.skip_fetch:
        if not args.paper_ids:
            raise ValueError("--skip-fetch requires --paper-ids to be provided.")
        console.rule("[dim]Skipping Fetcher (using provided paper IDs)[/dim]")
        state.paper_metadata = [
            {"paper_id": pid, "title": pid, "authors": "", "published": "", "arxiv_url": ""}
            for pid in args.paper_ids
        ]
    else:
        run_fetcher(state)

    if args.dry_run:
        console.print(
            Panel(
                f"[yellow]Dry-run complete. {len(state.paper_metadata)} papers ingested.[/yellow]",
                border_style="yellow",
            )
        )
        return

    if not state.paper_metadata:
        raise RuntimeError("No papers were ingested. Cannot continue to Extractor.")

    # ── Stage 2: Extract ──────────────────────────────────────────────────
    run_extractor(state)

    if not state.extracts:
        raise RuntimeError("Extraction produced no results.")

    # ── Stage 3: Synthesize ───────────────────────────────────────────────
    run_synthesizer(state)


if __name__ == "__main__":
    sys.exit(main())
