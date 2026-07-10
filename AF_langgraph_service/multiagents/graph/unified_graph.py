"""
graph/unified_graph.py — Unified dispatcher.

Routes an agent_type string to the correct graph-builder function.

ROUTING TABLE
─────────────
  "react"    →  build_react_graph(builder, task)
  "planner"  →  build_planner_graph(builder, task)
  "reflex"   →  build_reflex_graph(builder, task)
  "decision" →  build_decision_graph(builder, task)
  "none"     →  treated as "react" (defensive fallback)
"""
from __future__ import annotations

from langgraph.graph import StateGraph

from multiagents.core.logger import get_logger, log_step

logger = get_logger("shared.graph.unified")


def build_graph(agent_type: str, builder, task: str) -> StateGraph:
    """
    Unified entry point — routes *agent_type* to the correct builder.

    Parameters
    ----------
    agent_type : str
        One of "react" | "planner" | "reflex" | "decision".
        "none" should be handled by the default app.py flow before reaching here.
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
    logger.info("[build_graph] agent_type='%s'", agent_type)

    log_step(
        logger,
        stage="graph",
        event="dispatch",
        input_data={"agent_type": agent_type, "task": task},
        output_data={"selected_builder": agent_type},
        reasoning="Dispatching to the selected multiagent graph builder.",
    )

    if agent_type == "none":
        logger.warning(
            "[build_graph] agent_type='none' reached build_graph — routing to react. "
            "Consider using builder.build_graph() directly for 'none'."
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
        f"[build_graph] Unknown agent_type='{agent_type}'. "
        "Valid values: 'react', 'planner', 'reflex', 'decision'."
    )

