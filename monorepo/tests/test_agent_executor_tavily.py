import json
from pathlib import Path

from agent_executor import _load_local_tool_definitions, _resolve_assigned_actions


def test_local_tool_definitions_include_tavily() -> None:
    defs = _load_local_tool_definitions()
    tavily = defs.get("tavily", [])
    assert tavily, "expected tavily definitions in tools_config fallback"
    actions = [item.get("action") for item in tavily if isinstance(item, dict)]
    assert "web_search" in actions


def test_resolve_assigned_actions_falls_back_to_available_actions() -> None:
    available = [{"action": "web_search"}, {"action": "other_action"}]
    resolved = _resolve_assigned_actions("tavily", [], available)
    assert resolved == ["web_search", "other_action"]

