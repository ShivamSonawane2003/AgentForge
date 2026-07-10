from __future__ import annotations

from typing import Any, Optional


def make_logger_callback(
    run_id: Optional[str] = None,
    node_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    bot_id: Optional[str] = None,
    diagram_id: Optional[str] = None,
    loop: Any = None,
) -> Any:
    """
    Create an AgentStepLogger callback for LangChain/LangGraph executors.
    Returns None silently when the logger service is unavailable so callers
    can always do ``callbacks=[cb] if cb else []``.
    """
    try:
        from helpers.agent_logger_service import AgentStepLogger

        return AgentStepLogger(
            metadata={
                "run_id":    run_id,
                "node_id":   node_id,
                "agent_id":  agent_id,
                "bot_id":    bot_id,
                "diagram_id": diagram_id,
            },
            loop=loop,
        )
    except Exception:
        return None

