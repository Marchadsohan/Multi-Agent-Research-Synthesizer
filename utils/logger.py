"""
utils/logger.py
───────────────
Application-wide logging configuration powered by the standard library's
logging module + Rich for colourful console output.

Usage:
    from utils.logger import get_logger
    log = get_logger(__name__)
    log.info("Processing %d papers", n)
"""

from __future__ import annotations

import logging
import sys

from rich.logging import RichHandler


def get_logger(name: str) -> logging.Logger:
    """
    Return a named logger configured with Rich console output.

    The root logger is configured only once; subsequent calls simply retrieve
    child loggers inheriting that configuration.

    Args:
        name: Typically ``__name__`` of the calling module.

    Returns:
        A :class:`logging.Logger` instance.
    """
    root = logging.getLogger()
    if root.handlers:
        return logging.getLogger(name)

    # Lazy import to avoid circular dependency
    from utils.config import settings

    level = getattr(logging, settings.log_level, logging.INFO)
    root.setLevel(level)

    handler = RichHandler(
        rich_tracebacks=True,
        show_path=False,
        markup=True,
    )
    handler.setFormatter(logging.Formatter("%(message)s", datefmt="[%X]"))
    root.addHandler(handler)

    return logging.getLogger(name)
