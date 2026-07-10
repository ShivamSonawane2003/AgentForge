"""
shared/kb/query_planner.py
───────────────────────────
KBQueryPlanner — generates semantic search queries for KB retrieval.

Transforms the current user message + parameters into one or more targeted
search strings that will be passed to the vector retriever.  If the LLM
produces no queries a safe fallback is derived directly from the user message.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from langchain_core.prompts import ChatPromptTemplate

from models import ExtractedQuery, KBQueryOutput

from multiagents.core.logger import get_logger

logger = get_logger("shared.kb.query_planner")

# ─────────────────────────────────────────────────────────────────────────────
# Prompt template (stateless)
# ─────────────────────────────────────────────────────────────────────────────

_SYSTEM = (
    "You are an intelligent KB query planner for semantic search.\n\n"
    "TASK CONTEXT:\n{task_description}\n\n"
    "YOUR JOB:\n"
    "1. Analyse the user's input and parameters.\n"
    "2. Extract SEMANTIC search queries (what to search for conceptually).\n"
    "3. Keep queries natural and focused.\n\n"
    "RULES:\n"
    "- Extract the core concept/entity to search for.\n"
    "- Include manufacturer name and product code in the search text when present.\n"
    "- Keep queries precise and focused.\n"
    "- Return an empty list if no KB lookup is needed.\n"
    "Output VALID JSON only."
)

_HUMAN = (
    "User Input: {user_input}\n\n"
    "Parameters: {parameters}\n\n"
    "Extract semantic search queries."
)

_PLANNER_PROMPT = ChatPromptTemplate.from_messages([("system", _SYSTEM), ("human", _HUMAN)])


# ─────────────────────────────────────────────────────────────────────────────
# Class
# ─────────────────────────────────────────────────────────────────────────────

class KBQueryPlanner:
    """
    Generates semantic search queries from the current conversation state.

    Parameters
    ----------
    llm : BaseLanguageModel
    config : AgentConfig
    task : str
        Overall agent task (used as context in the prompt).
    """

    def __init__(self, llm: Any, config: Any, task: str) -> None:
        self._llm    = llm
        self._config = config
        self._task   = task
        self._chain  = _PLANNER_PROMPT | llm.with_structured_output(KBQueryOutput)

    # ── Public ────────────────────────────────────────────────────────────────

    def plan(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """
        LangGraph node function — read state, return query plan.

        Returns keys: ``kb_queries``, ``kb_query_reasoning``.
        """
        # Skip immediately when KB router already decided no KB is needed.
        if not state.get("collections") and not state.get("selected_kb_ids"):
            logger.info("[KBQueryPlanner] no collections selected — skipping.")
            return {
                "kb_queries":          [],
                "kb_query_reasoning":  "No KB collections selected.",
            }

        latest_message = self._extract_latest_message(state)

        try:
            result: KBQueryOutput = self._chain.invoke(
                {
                    "task_description": self._task,
                    "user_input":       latest_message,
                    "parameters":       json.dumps(state.get("parameters") or {}, indent=2),
                }
            )
        except Exception as exc:
            logger.error("[KBQueryPlanner] LLM call failed: %s", exc)
            result = KBQueryOutput(queries=[], overall_reasoning="LLM call failed.")

        queries: List[ExtractedQuery] = result.queries or []

        if not queries:
            queries = self._fallback_queries(latest_message)
            if queries:
                logger.warning(
                    "[KBQueryPlanner] LLM returned 0 queries; using fallback (%d).",
                    len(queries),
                )
            else:
                logger.info("[KBQueryPlanner] No KB lookup required.")

        for i, q in enumerate(queries, 1):
            logger.info("[KBQueryPlanner] query #%d: '%s'", i, q.search_text[:200])

        return {
            "kb_queries":         queries,
            "kb_query_reasoning": result.overall_reasoning,
        }

    def as_node(self) -> Callable:
        return self.plan

    # ── Private ───────────────────────────────────────────────────────────────

    def _extract_latest_message(self, state: Dict[str, Any]) -> str:
        parameters = state.get("parameters", {})
        if isinstance(parameters, dict):
            candidate = str(parameters.get("user_query", "")).strip()
            if candidate:
                return candidate

        messages = state.get("messages", [])
        if messages:
            last = messages[-1]
            return getattr(last, "content", "") or ""
        return ""

    def _fallback_queries(self, text: str) -> List[ExtractedQuery]:
        """Derive one fallback query from raw message text."""
        clean = (text or "").strip()
        if not clean or self._is_greeting(clean):
            return []
        return [
            ExtractedQuery(
                search_text=clean,
                reasoning="Fallback: LLM planner produced no queries.",
            )
        ]

    @staticmethod
    def _is_greeting(text: str) -> bool:
        normalized = " ".join(text.strip().lower().split())
        return normalized in {
            "hello", "hi", "hey", "start", "help",
            "good morning", "good evening", "good afternoon", "good night",
            "thanks", "thank you",
        }

