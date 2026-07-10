"""
shared/helpers.py
──────────────────
Utility helpers used across all agent modules.

Functions
─────────
safe_parameters  — truncation-safe JSON serialisation of parameter dicts.
inject_kb        — run the full KB pipeline against a state dict (used by
                   agents that need KB enrichment outside the normal graph,
                   e.g. the decision agent's context_node).
"""
from __future__ import annotations

import json
from typing import Any

from models import AgentConfig, AgentState


def safe_parameters(params: Any, max_chars: int = 1500) -> str:
    """
    Serialise *params* to JSON, truncating when the payload is too large.

    Returns ``"{}"`` for falsy inputs.  Replaces all values with
    ``"[omitted]"`` when the full serialisation exceeds *max_chars*.
    """
    if not params:
        return "{}"
    try:
        raw = json.dumps(params, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "{}"
    if len(raw) <= max_chars:
        return raw
    # Truncate to first 10 keys so callers still see the key names.
    return json.dumps(
        {k: "[omitted]" for k in list(params.keys())[:10]},
        ensure_ascii=False,
    )


def _escape_prompt_braces(text: str) -> str:
    if not isinstance(text, str):
        return text
    return text.replace("{", "{{").replace("}", "}}")


def _extract_react_task_text(task: str) -> str:
    if not isinstance(task, str):
        return ""
    if "User query:" in task:
        return task.rsplit("User query:", 1)[-1].strip()
    return task.strip()


def inject_kb(
    state: AgentState,
    llm: Any,
    config: AgentConfig,
    task: str,
) -> AgentState:
    """
    Run the full KB pipeline (router → planner → retriever → extractor)
    against *state* and return an enriched copy.

    This is a **synchronous, best-effort** helper intended for agents that
    need KB context injected mid-graph (e.g. decision agent's context_node)
    rather than as a dedicated pipeline prefix.

    The KB pipeline classes are imported lazily to avoid circular imports at
    module load time.
    """
    knowledge_bases = getattr(config, "knowledge_bases", []) or []
    if not knowledge_bases:
        return state

    from multiagents.shared.kb.router import KBRouter
    from multiagents.shared.kb.query_planner import KBQueryPlanner
    from multiagents.shared.kb.retriever import RAGRetriever
    from multiagents.shared.kb.extractor import LLMExtractor

    default_kb_id = getattr(config, "default_kb_id", None)

    try:
        state = {**state, **KBRouter(llm, knowledge_bases, default_kb_id).route(state)}
        state = {**state, **KBQueryPlanner(llm, config, task).plan(state)}
        state = {**state, **RAGRetriever(agent_config=config).retrieve(state)}
        state = {**state, **LLMExtractor(llm, config, task).extract(state)}
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger("shared.helpers").warning(
            "inject_kb failed (best-effort — continuing without KB): %s", exc
        )

    return state

