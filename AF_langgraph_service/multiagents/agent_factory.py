
from __future__ import annotations

from langgraph.graph import StateGraph

from multiagents.core.logger import get_logger

logger = get_logger("multiagents.agent_factory")

_VALID_TYPES = ("react", "planner", "reflex", "decision")


def build_multiagent_graph(agent_type: str, builder: object, task: str) -> StateGraph:
    """
    Route *agent_type* to the correct GraphBuilder and return an uncompiled graph.

    Parameters
    ----------
    agent_type : str
        One of "react" | "planner" | "reflex" | "decision".
        "none" is silently normalised to "react".
    builder : AgentBuilder
        Fully initialised builder (has .llm, .tools, .config, …).
    task : str
        The user task string for this execution.

    Returns
    -------
    StateGraph
        Uncompiled LangGraph StateGraph ready for .compile() + .ainvoke().
    """
    agent_type = (agent_type or "react").lower().strip()



    if agent_type not in _VALID_TYPES:
        raise ValueError(
            f"[agent_factory] Unknown agent_type='{agent_type}'. "
            f"Valid values: {_VALID_TYPES}."
        )

    logger.info("[agent_factory] routing agent_type='%s'", agent_type)

    match agent_type:

        # case "react":
        #     from multiagents.react.graph import ReactGraphBuilder
        #     return ReactGraphBuilder(builder, task).build()

        case "planner":
            from multiagents.planner.graph import PlannerGraphBuilder
            return PlannerGraphBuilder(builder, task).build()

        case "reflex":
            from multiagents.reflex.graph import ReflexGraphBuilder
            return ReflexGraphBuilder(builder, task).build()

        case "decision":
            from multiagents.decision.graph import DecisionGraphBuilder
            return DecisionGraphBuilder(builder, task).build()

        case _:
            # Unreachable — guarded by the _VALID_TYPES check above.
            raise ValueError(
                f"[agent_factory] Unhandled agent_type='{agent_type}'."
            )

