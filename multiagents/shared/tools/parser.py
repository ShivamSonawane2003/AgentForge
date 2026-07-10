from __future__ import annotations

from typing import Any, Dict, Optional

from multiagents.core.logger import get_logger

logger = get_logger("shared.tools.parser")


def extract_structured(tool_result: Any) -> Optional[Dict]:
    """
    Extract *structuredContent* or *result* from an MCP tool response.

    Handles both plain dict responses and (AgentAction, observation) tuples
    produced by LangChain's intermediate_steps.
    """
    try:
        observation = (
            tool_result[1]
            if isinstance(tool_result, tuple) and len(tool_result) == 2
            else tool_result
        )
        if isinstance(observation, dict):
            return observation.get("structuredContent") or observation.get("result")
    except Exception as exc:
        logger.debug("[extract_structured] failed: %s", exc)
    return None

