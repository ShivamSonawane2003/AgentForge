from __future__ import annotations

"""
core/logger.py — Centralised logging configuration for the multiagents package.

LOG FILE STRATEGY
─────────────────
Four log files are created, one per agent family:

    logs/react.log     ← react.*    loggers (graph, nodes, prompts)
    logs/planner.log   ← planner.*  loggers (graph, planner_node, wave_executor,
                                              orchestrator, evaluator)
    logs/reflex.log    ← reflex.*   loggers (graph, reflex_supervisor, worker_executor)
    logs/decision.log  ← decision.* loggers (graph, complexity_classifier, runtime_router)

Shared / factory loggers (shared.*, multiagents.agent_factory, base.*) write to ALL
FOUR files so every run captures cross-cutting activity in context.

HOW IT WORKS
────────────
Python's logging module is *hierarchical*: a logger named "planner.graph" is
automatically a child of the "planner" logger.  We attach the rotating file
handler to the three root loggers ("planner", "reflex", "decision") and set
`propagate = False` only on those roots so logs do NOT bubble up to the root
logger (which would create unwanted console noise or extra files).

Child loggers (e.g. "planner.graph") keep `propagate = True` (the default),
so their records travel up to "planner" and are written by its file handler.
We never attach a *file* handler to a child logger — only a lightweight
console handler for local debug convenience.

USAGE (unchanged from before)
──────────────────────────────
    from multiagents.core.logger import get_logger
    logger = get_logger("planner.graph")          # → planner.log
    logger = get_logger("reflex.worker_executor") # → reflex.log
    logger = get_logger("decision.runtime_router")# → decision.log
    logger = get_logger("shared.memory")          # → all three logs
    logger = get_logger("multiagents.agent_factory") # → all three logs
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

# ── Log directory ─────────────────────────────────────────────────────────────
# Two levels up from this file  →  project_root/logs/

_LOG_BASE = Path(__file__).resolve().parent.parent.parent / "logs"

# ── Families: logger-name-prefix → log filename ───────────────────────────────
_FAMILIES: dict[str, str] = {
    "planner":  "planner.log",
    "reflex":   "reflex.log",
    "decision": "decision.log",
    "react":    "react.log",
}

# Loggers whose output should fan-out into ALL family log files
# (shared utilities, the factory dispatcher, etc.)
_SHARED_PREFIXES: tuple[str, ...] = ("shared.", "multiagents.agent_factory", "base.")

# Track which family root loggers have already been initialised
_initialised_roots: set[str] = set()


# ── Internal helpers ──────────────────────────────────────────────────────────

def _make_formatter() -> logging.Formatter:
    return logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _make_file_handler(log_dir: Path, filename: str) -> RotatingFileHandler:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / filename,
        maxBytes=10 * 1024 * 1024,  # 10 MB
        backupCount=5,
        encoding="utf-8",
    )
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(_make_formatter())
    return handler


def _make_console_handler() -> logging.StreamHandler:
    h = logging.StreamHandler()
    h.setLevel(logging.INFO)
    h.setFormatter(_make_formatter())
    return h


def _ensure_root_initialised(family: str, log_dir: Path) -> None:
    """
    Attach a RotatingFileHandler + console handler to the family root logger
    exactly once.  Root loggers do NOT propagate to the Python root logger.
    """
    if family in _initialised_roots:
        return

    root_log = logging.getLogger(family)
    if root_log.handlers:
        # Already set up (e.g. by a previous import in the same process)
        _initialised_roots.add(family)
        return

    root_log.setLevel(logging.DEBUG)
    root_log.addHandler(_make_file_handler(log_dir, _FAMILIES[family]))
    root_log.addHandler(_make_console_handler())
    root_log.propagate = False   # stop here — don't bubble to Python root logger
    _initialised_roots.add(family)


# ── Public API ────────────────────────────────────────────────────────────────

def get_logger(
    name: str,
    level: int = logging.DEBUG,
    log_dir: Optional[Path] = None,
) -> logging.Logger:
    """
    Return a configured logger for *name*.

    Parameters
    ----------
    name : str
        Dotted logger name.  The prefix determines which log file(s) receive
        the output:
          - "react.*"    → react.log
          - "planner.*"  → planner.log
          - "reflex.*"   → reflex.log
          - "decision.*" → decision.log
          - "shared.*", "base.*", or "multiagents.agent_factory"
                         → all four log files (fan-out)
          - anything else → console only (no file)

    level : int
        Logger level (default DEBUG).  The root file handler always captures
        DEBUG+; the console handler captures INFO+.

    log_dir : Path, optional
        Override the default log directory (project_root/logs/).

    Returns
    -------
    logging.Logger
    """
    directory = log_dir or _LOG_BASE
    log       = logging.getLogger(name)

    # Determine which family this logger belongs to
    family = _family_for(name)

    if family:
        # ── Normal family logger (planner, reflex, decision) ──────────────
        _ensure_root_initialised(family, directory)

        # Child loggers propagate to the family root — no file handler needed.
        # We add a console handler only if the child has none yet.
        if not log.handlers:
            log.setLevel(level)
            # propagate=True (default) → records go up to family root's file handler
        return log

    # ── Shared / cross-cutting logger (fan-out to all families) ──────────────
    if _is_shared(name):
        for fam in _FAMILIES:
            _ensure_root_initialised(fam, directory)

        if not log.handlers:
            log.setLevel(level)
            # Attach a file handler for each family so shared logs appear in all
            for fam, fname in _FAMILIES.items():
                log.addHandler(_make_file_handler(directory, fname))
            log.addHandler(_make_console_handler())
            log.propagate = False   # we handle all destinations ourselves

        return log

    # ── Unknown / unclassified logger — console only ──────────────────────────
    if not log.handlers:
        log.setLevel(level)
        log.addHandler(_make_console_handler())
        log.propagate = False

    return log


# ── Helpers ───────────────────────────────────────────────────────────────────

def _family_for(name: str) -> Optional[str]:
    """Return the family name if *name* belongs to a known family, else None."""
    for prefix in _FAMILIES:
        if name == prefix or name.startswith(prefix + "."):
            return prefix
    return None


def _is_shared(name: str) -> bool:
    """Return True if *name* is a shared/cross-cutting logger."""
    return any(name.startswith(p) for p in _SHARED_PREFIXES)


# ── Structured Logging ────────────────────────────────────────────────────────

def log_step(
    logger: logging.Logger,
    stage: str,
    event: str,
    input_data: dict | None = None,
    output_data: dict | None = None,
    reasoning: str | None = None,
    metadata: dict | None = None,
) -> None:
    """
    Log a structured step in agent processing.

    Parameters
    ----------
    logger : logging.Logger
        The logger instance to use.
    stage : str
        Processing stage (e.g., 'graph', 'react', 'decision', 'planner').
    event : str
        Event name within the stage (e.g., 'dispatch', 'prepare_input').
    input_data : dict, optional
        Input data for this step.
    output_data : dict, optional
        Output data from this step.
    reasoning : str, optional
        Textual explanation of what happened in this step.
    metadata : dict, optional
        Additional metadata (e.g., session_id).
    """
    import json

    msg_parts = [f"[{stage.upper()}/{event}]"]

    if reasoning:
        msg_parts.append(f"Reason: {reasoning}")

    if input_data:
        try:
            msg_parts.append(f"Input: {json.dumps(input_data, default=str)}")
        except (TypeError, ValueError):
            msg_parts.append(f"Input: {input_data}")

    if output_data:
        try:
            msg_parts.append(f"Output: {json.dumps(output_data, default=str)}")
        except (TypeError, ValueError):
            msg_parts.append(f"Output: {output_data}")

    if metadata:
        try:
            msg_parts.append(f"Metadata: {json.dumps(metadata, default=str)}")
        except (TypeError, ValueError):
            msg_parts.append(f"Metadata: {metadata}")

    log_message = " | ".join(msg_parts)
    logger.info(log_message)

