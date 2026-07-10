from __future__ import annotations

import json
from typing import Any, Dict, List


def format_tool_calls(calls: List[Dict[str, Any]]) -> str:
    """Render a list of tool-call records as a human-readable string for aggregation prompts."""
    if not calls:
        return ""
    return "\n" + "\n".join(
        f"    [{c.get('tool_name')}] "
        f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
        f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
        for c in calls
    )


def available_tools_text(tools: list) -> str:
    """
    Sorted plain-text list of tool names.
    Injected into replanner prompts so it never hallucinates generic names like "email".
    """
    names = sorted({getattr(t, "name", "") for t in tools if getattr(t, "name", "")})
    return "\n".join(f"  - {n}" for n in names) or "  (none)"

