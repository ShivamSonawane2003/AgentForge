"""
shared/guardrails.py
─────────────────────
Topic guardrail for any agent graph.

GuardrailNode  — class that owns the LangGraph guardrail node and can wire
                 itself into any graph via wire_graph().

guardrail_system_block() — pure function that builds the guardrail section of
                           a system prompt from AgentConfig.guardrails.
                           Kept here (used by decision/prompts.py etc.).
"""
from __future__ import annotations

from typing import Any, List

from langgraph.graph import END, StateGraph

from models import AgentConfig, AgentState, ResponseLength, responsebehaviour 
from multiagents.core.logger import get_logger

logger = get_logger("shared.guardrails")


# ─────────────────────────────────────────────────────────────────────────────
# GuardrailNode class
# ─────────────────────────────────────────────────────────────────────────────

class GuardrailNode:
    """
    Topic guardrail node — redirects off-topic responses.

    Parameters
    ----------
    config : AgentConfig
        Used to read ``stay_on_topic`` and ``topic`` fields.
    """

    NODE_NAME = "guardrail"

    def __init__(self, config: Any) -> None:
        self._config = config

    # ── Public ────────────────────────────────────────────────────────────────

    @property
    def is_enabled(self) -> bool:
        return bool(getattr(self._config, "stay_on_topic", False))

    def run(self, state: AgentState) -> AgentState:
        """
        LangGraph node — inspect last message and redirect if off-topic.
        """
        if not self.is_enabled:
            return state

        messages = state.get("messages", [])
        topic    = getattr(self._config, "topic", "") or ""
        last_content = ""
        if messages:
            last_content = (getattr(messages[-1], "content", "") or "").lower()

        if "off-topic" in last_content or (topic and topic.lower() not in last_content):
            redirect = (
                f"I can only help with topics related to: {topic}. "
                "Please ask a question within that scope."
                if topic
                else "Please keep the conversation on topic."
            )
            from langchain_core.messages import AIMessage
            state["messages"] = messages + [AIMessage(content=redirect)]
            logger.info("[GuardrailNode] off-topic redirect applied")

        return state

    def as_node(self):
        """Return callable for graph.add_node()."""
        return self.run

    def wire_graph(self, graph: StateGraph, entry_node: str) -> None:
        """
        Append guardrail → END after *entry_node*.

        Parameters
        ----------
        entry_node : str
            The node whose output should be checked (typically "agent").
        """
        graph.add_node(self.NODE_NAME, self.run)
        graph.add_edge(entry_node,     self.NODE_NAME)
        graph.add_edge(self.NODE_NAME, END)
        logger.info("[GuardrailNode] wired after '%s'", entry_node)


# ─────────────────────────────────────────────────────────────────────────────
# Pure helper — system-prompt block builder
# ─────────────────────────────────────────────────────────────────────────────

def guardrail_system_block(config: AgentConfig) -> str:
    """
    Build the guardrail section of a system prompt from AgentConfig.guardrails.

    Returns an empty string when no guardrails are configured.
    Used by agent prompt builders (decision, planner, reflex).
    """
    g = getattr(config, "guardrails", None)
    if g is None:
        return ""

    lines: List[str] = []
    restrictions: List[str] = []

    if getattr(g, "no_financial_advice", False):
        restrictions.append("Do NOT provide financial advice.")
    if getattr(g, "no_medical_advice", False):
        restrictions.append("Do NOT provide medical advice.")
    if getattr(g, "no_legal_advice", False):
        restrictions.append("Do NOT provide legal advice.")
    if getattr(g, "no_competitor_mentions", False):
        restrictions.append("Do NOT mention or compare competitors.")
    if getattr(g, "no_personal_data", False):
        restrictions.append("Do NOT collect or repeat personal data.")
    if getattr(g, "no_price_negotiations", False):
        restrictions.append("Do NOT negotiate prices.")

    if restrictions:
        lines.append("Restrictions:\n" + "\n".join(f"- {r}" for r in restrictions))

    uncertainty_map = {
        responsebehaviour.ASK_FOR_CLARIFICATION: "If uncertain, ask the user for clarification before proceeding.",
        responsebehaviour.ESCALATE_TO_HUMAN:      "If uncertain, escalate to a human agent immediately.",
        responsebehaviour.GIVE_BEST_GUESS:         "If uncertain, give your best guess and flag it as uncertain.",
        responsebehaviour.DECLINE_TO_ANSWER:       "If uncertain, decline to answer and explain why.",
    }
    behaviour = getattr(g, "response_behaviour", None)
    if behaviour and behaviour in uncertainty_map:
        lines.append(uncertainty_map[behaviour])

    length_map = {
        ResponseLength.CONCISE:  "Keep responses concise and to the point.",
        ResponseLength.MODERATE: "Keep responses at a moderate length.",
        ResponseLength.DETAILED: "Provide detailed, thorough responses.",
    }
    length = getattr(g, "response_length", None)
    if length and length in length_map:
        lines.append(length_map[length])

    return "\n".join(filter(None, lines))

