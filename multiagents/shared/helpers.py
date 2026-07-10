from __future__ import annotations

import json
from typing import Any

from models import AgentConfig, AgentState


def safe_parameters(params: Any, max_chars: int = 1500) -> str:
    """Safely serialise a parameters dict to JSON, truncating oversized payloads."""
    if not params:
        return "{}"
    raw = json.dumps(params, ensure_ascii=False)
    if len(raw) <= max_chars:
        return raw
    return json.dumps({k: "[omitted]" for k in list(params.keys())[:10]})


def inject_kb(state: AgentState, llm: Any, config: AgentConfig, task: str) -> AgentState:
    """Enrich state with knowledge-base retrieval results (best-effort)."""
    from agents import kb_router_node, kb_query_planner_node, rag_node, llm_extraction_node

    knowledge_bases = getattr(config, "knowledge_bases", []) or []
    if not knowledge_bases:
        return state
    state = {**state, **kb_router_node(state, llm, knowledge_bases)}
    state = {**state, **kb_query_planner_node(state, llm, config, task)}
    state = {**state, **rag_node(state, agent_config=config)}
    state = {**state, **llm_extraction_node(state, llm, config, task)}
    return state

