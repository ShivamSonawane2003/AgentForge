"""
multiagents/agent_factory.py
─────────────────────────────
Central dispatcher.  Receives an agent_type string + the AgentBuilder instance
and routes to the correct graph-builder function in the new modular architecture.

ROUTING TABLE
─────────────
  "none"     →  treated as "react" (defensive fallback — caller should handle this)
  "react"    →  multiagents.React_agent.build_react_graph
  "planner"  →  multiagents.planner.graph.build_planner_graph
  "reflex"   →  multiagents.reflex.graph.build_reflex_graph
  "decision" →  multiagents.decision.graph.build_decision_graph

Every build_*_graph() returns an uncompiled StateGraph.
The caller is responsible for executing it via builder.execute().
"""
from __future__ import annotations

from langgraph.graph import StateGraph

from multiagents.core.logger import get_logger

logger = get_logger("multiagents.agent_factory")


def build_multiagent_graph(agent_type: str, builder, task: str) -> StateGraph:
    """
    Main entry point — routes *agent_type* to the correct graph-builder.

    Parameters
    ----------
    agent_type : str
        One of "react" | "planner" | "reflex" | "decision".
        "none" should be handled by the caller (app.py default flow) before
        reaching here; if it does arrive it is silently treated as "react".
    builder : AgentBuilder
        Fully initialised AgentBuilder (has .llm, .tools, .config, .memory, …).
    task : str
        The user task string for this execution.

    Returns
    -------
    StateGraph
        An uncompiled LangGraph StateGraph ready to be compiled and invoked.
    """
    agent_type = (agent_type or "react").lower().strip()

    logger.info("[build_multiagent_graph] agent_type='%s'", agent_type)

    if agent_type == "none":
        logger.warning(
            "[build_multiagent_graph] agent_type='none' reached agent_factory — "
            "routing to react. Consider using builder.build_graph() directly for 'none'."
        )
        agent_type = "react"

    if agent_type == "react":
        from multiagents.React_agent import build_react_graph
        return build_react_graph(builder, task)

    if agent_type == "planner":
        from multiagents.planner.graph import build_planner_graph
        return build_planner_graph(builder, task)

    if agent_type == "reflex":
        from multiagents.reflex.graph import build_reflex_graph
        return build_reflex_graph(builder, task)

    if agent_type == "decision":
        from multiagents.decision.graph import build_decision_graph
        return build_decision_graph(builder, task)

    raise ValueError(
        f"[build_multiagent_graph] Unknown agent_type='{agent_type}'. "
        "Valid values: 'react', 'planner', 'reflex', 'decision'."
    )

