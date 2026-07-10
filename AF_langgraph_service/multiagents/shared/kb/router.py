"""
shared/kb/router.py
────────────────────
KBRouter — LLM-based knowledge-base routing.

Decides which KB collection(s) are relevant for the current query.
Returns an empty list when KB is not needed (e.g. greetings, tool actions).

Design:
  • Single KB → shortcut (no LLM call needed).
  • Multiple KBs → LLM reads summaries and decides.
  • fallback_to_default is ONLY applied when the LLM is genuinely uncertain.
  • Returning empty selected_kb_ids means "KB not needed" — do NOT apply
    default_kb_id in that case.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from models import KBRouteDecision

from multiagents.core.logger import get_logger

logger = get_logger("shared.kb.router")


class KBRouter:
    """
    Routes the current query to the relevant KB collection(s).

    Parameters
    ----------
    llm : BaseLanguageModel
        LLM used for routing decisions.
    knowledge_bases : list[KBMeta]
        All available KB metadata objects (kb_id, collection_name, summary).
    default_kb_id : int | None
        Fallback KB ID used only when LLM sets fallback_to_default=True.
    """

    def __init__(
        self,
        llm: Any,
        knowledge_bases: List[Any],
        default_kb_id: Optional[int] = None,
    ) -> None:
        self._llm             = llm
        self._knowledge_bases = knowledge_bases
        self._default_kb_id   = default_kb_id

    # ── Public ────────────────────────────────────────────────────────────────

    def route(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """
        LangGraph node function — reads state, returns routing decision.

        Returns keys: ``selected_kb_ids``, ``collections``.
        """
        # Fast-path: exactly one KB → no LLM call needed.
        if len(self._knowledge_bases) == 1:
            kb = self._knowledge_bases[0]
            logger.info(
                "[KBRouter] single KB shortcut kb_id=%s collection=%s",
                kb.kb_id, kb.collection_name,
            )
            return {
                "selected_kb_ids": [kb.kb_id],
                "collections":     [kb.collection_name],
            }

        user_query = self._extract_user_query(state)
        kb_info    = self._build_kb_summary()

        prompt = (
            "You are a knowledge base routing system. Decide whether the user query "
            "requires searching any knowledge base.\n\n"
            f'User query: "{user_query}"\n\n'
            f"Available knowledge bases:\n{kb_info}\n\n"
            "Instructions:\n"
            "- Return the IDs of knowledge bases that contain information relevant "
            "to answering this query.\n"
            "- If the query is conversational (greeting, small talk, personal info), "
            "return empty selected_kb_ids and set fallback_to_default to false.\n"
            "- If the query asks about information that exists in one of the KBs above, "
            "return that KB's ID.\n"
            "- If the query is a direct action request (send email, book, calculate) "
            "that needs no background knowledge, return empty and set fallback_to_default "
            "to false.\n"
            "- Only set fallback_to_default to true if you are genuinely uncertain.\n\n"
            'Return JSON: {"selected_kb_ids": [...], '
            '"fallback_to_default": <true|false>, "reason": "<one line>"}'
        )

        try:
            decision: KBRouteDecision = (
                self._llm.with_structured_output(KBRouteDecision).invoke(prompt)
            )
        except Exception as exc:
            logger.error("[KBRouter] LLM call failed — returning no KB: %s", exc)
            return {"selected_kb_ids": [], "collections": []}

        valid_ids    = {kb.kb_id for kb in self._knowledge_bases}
        selected_ids = [i for i in decision.selected_kb_ids if i in valid_ids]

        # Apply default ONLY when LLM is explicitly uncertain.
        if decision.fallback_to_default and not selected_ids and self._default_kb_id:
            selected_ids = [self._default_kb_id]
            logger.info("[KBRouter] applying default_kb_id=%s", self._default_kb_id)

        collections = [
            kb.collection_name
            for kb in self._knowledge_bases
            if kb.kb_id in selected_ids
        ]

        logger.info(
            "[KBRouter] query='%s…' selected_kb_ids=%s collections=%s reason=%s",
            user_query[:80], selected_ids, collections, decision.reason,
        )
        return {"selected_kb_ids": selected_ids, "collections": collections}

    def as_node(self) -> Callable:
        """Return the callable suitable for graph.add_node()."""
        return self.route

    # ── Private helpers ───────────────────────────────────────────────────────

    def _extract_user_query(self, state: Dict[str, Any]) -> str:
        parameters = state.get("parameters", {}) or {}
        if isinstance(parameters, dict):
            candidate = str(parameters.get("user_query", "")).strip()
            if candidate:
                return candidate

        raw = ""
        messages = state.get("messages", [])
        if messages:
            last = messages[-1]
            raw  = getattr(last, "content", "") or ""

        if "User query:" in raw:
            return raw.rsplit("User query:", 1)[-1].strip()
        return raw.strip()

    def _build_kb_summary(self) -> str:
        return "\n".join(
            f"KB {kb.kb_id}: {kb.summary or 'No summary available'}"
            for kb in self._knowledge_bases
        )

