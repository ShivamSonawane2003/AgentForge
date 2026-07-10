from __future__ import annotations

from typing import List

from multiagents.core.logger import get_logger

logger = get_logger("shared.memory")


def load_memory_text(memory: object, user_input: str = "") -> str:
    """Best-effort extraction of memory context as plain text."""
    if memory is None:
        return ""
    try:
        variables = memory.load_memory_variables({"input": user_input or ""}) or {}
    except Exception as exc:
        logger.debug("[load_memory_text] load_memory_variables failed: %s", exc)
        return ""

    chunks: List[str] = []
    for key in ("chat_history", "history", "long_term_memory"):
        value = variables.get(key)
        if not value:
            continue
        if isinstance(value, str):
            chunks.append(value)
        elif isinstance(value, list):
            for item in value:
                content = getattr(item, "content", None)
                if content:
                    chunks.append(str(content))
                elif item is not None:
                    chunks.append(str(item))
        else:
            chunks.append(str(value))

    return "\n".join(s for s in chunks if s).strip()


def save_memory_turn(memory: object, user_input: str, output_text: str) -> None:
    """Best-effort persistence of the latest conversational turn."""
    if memory is None:
        return
    try:
        memory.save_context({"input": user_input or ""}, {"output": output_text or ""})
    except Exception as exc:
        logger.debug("[save_memory_turn] save_context failed: %s", exc)

