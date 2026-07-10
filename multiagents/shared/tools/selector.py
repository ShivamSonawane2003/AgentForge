from __future__ import annotations

from typing import List, Tuple

from multiagents.core.logger import get_logger

logger = get_logger("shared.tools.selector")

# Canonical alias map — generic terms expand to concrete tool-name fragments
_ALIAS_MAP: dict = {
    "email":      ["gmail", "send_gmail", "mail"],
    "mail":       ["gmail", "send_gmail", "email"],
    "gmail":      ["email", "mail", "send_gmail"],
    "search":     ["invoker.search", "web_search", "google_search"],
    "web_search": ["search", "invoker.search", "google_search"],
    "calendar":   ["gcalendar", "outlook_calendar", "schedule"],
    "sheet":      ["sheets", "google_sheets", "spreadsheet"],
    "sheets":     ["google_sheets", "spreadsheet", "sheet"],
}


def normalise(s: str) -> str:
    """Lowercase and unify separators for fuzzy tool-name comparison."""
    return s.lower().replace("-", "_").replace(" ", "_")


def tool_matches(tool_name: str, required: str) -> bool:
    """
    Return True when registered *tool_name* satisfies *required* from the plan.

    Priority (most → least specific):
      1. Exact match
      2. Normalised exact match
      3. Category prefix  — "gmail"  matches  "Gmail.send_gmail"
      4. Action suffix    — "send_gmail" matches "Gmail.send_gmail"
      5. Substring        — "send" in "gmail.send_gmail"
      6. Word-overlap     — "email" matches "Gmail.send_gmail" (mail ⊂ gmail)
    """
    tn = normalise(tool_name)
    rq = normalise(required)

    if tn == rq or tn.startswith(rq + ".") or tn.endswith("." + rq) or rq in tn:
        logger.debug("[tool_matches] tool=%s required=%s matched=True (standard)", tool_name, required)
        return True

    # Word-overlap: split on punctuation/underscore, skip very short tokens
    tn_words = {w for w in tn.replace(".", "_").split("_") if len(w) > 2}
    rq_words = {w for w in rq.replace(".", "_").split("_") if len(w) > 2}
    for rw in rq_words:
        for tw in tn_words:
            if rw in tw or tw in rw:
                logger.debug(
                    "[tool_matches] tool=%s required=%s matched=True (word-overlap rw=%s tw=%s)",
                    tool_name, required, rw, tw,
                )
                return True

    logger.debug("[tool_matches] tool=%s required=%s matched=False", tool_name, required)
    return False


def expand_aliases(required: str) -> List[str]:
    """Expand a generic required-tool name to a list of candidate variants."""
    rq = normalise(required)
    variants = [rq]
    for key, values in _ALIAS_MAP.items():
        if rq == key or rq.startswith(key + "_") or key in rq:
            variants.extend(values)
    seen: set = set()
    return [v for v in variants if not (v in seen or seen.add(v))]  # type: ignore[func-returns-value]


def filter_tools(
    all_tools: list,
    required_tools: List[str],
) -> Tuple[list, List[str]]:
    """
    Return *(matched_tools, unmatched_requirements)*.

    Uses alias expansion + 6-level fuzzy matching.
    Deduplicates matched tools by name.
    """
    if not required_tools:
        logger.debug("[filter_tools] no required_tools — returning empty")
        return [], []

    matched: list = []
    unmatched: List[str] = []
    for req in required_tools:
        variants = expand_aliases(req)
        hits = [
            t for t in all_tools
            if any(tool_matches(getattr(t, "name", ""), v) for v in variants)
        ]
        if hits:
            matched.extend(hits)
        else:
            unmatched.append(req)

    deduped = dedup_tools(matched)
    logger.info(
        "[filter_tools] required=%d matched=%d unmatched=%d",
        len(required_tools), len(deduped), len(unmatched),
    )
    return deduped, unmatched


def dedup_tools(tools: list) -> list:
    """Remove duplicate tools by name (same tool registered twice)."""
    seen: set = set()
    out = []
    for t in tools:
        key = getattr(t, "name", id(t))
        if key not in seen:
            seen.add(key)
            out.append(t)
    if len(out) < len(tools):
        logger.warning("[dedup_tools] removed %d duplicate(s)", len(tools) - len(out))
    return out

