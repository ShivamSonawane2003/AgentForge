from __future__ import annotations

from typing import List

from models import AgentConfig, ResponseLength, responsebehaviour


def guardrail_system_block(config: AgentConfig) -> str:
    """
    Build the guardrail section of a system prompt from AgentConfig.guardrails.
    Returns an empty string when no guardrails are configured.
    """
    g = getattr(config, "guardrails", None)
    if g is None:
        return ""

    lines: List[str] = []
    restrictions: List[str] = []

    if g.no_financial_advice:
        restrictions.append("Do NOT provide financial advice.")
    if g.no_medical_advice:
        restrictions.append("Do NOT provide medical advice.")
    if g.no_legal_advice:
        restrictions.append("Do NOT provide legal advice.")
    if g.no_competitor_mentions:
        restrictions.append("Do NOT mention or compare competitors.")
    if g.no_personal_data:
        restrictions.append("Do NOT collect or repeat personal data.")
    if g.no_price_negotiations:
        restrictions.append("Do NOT negotiate prices.")

    if restrictions:
        lines.append("Restrictions:\n" + "\n".join(f"- {r}" for r in restrictions))

    uncertainty_map = {
        responsebehaviour.ASK_FOR_CLARIFICATION: "If uncertain, ask the user for clarification before proceeding.",
        responsebehaviour.ESCALATE_TO_HUMAN:      "If uncertain, escalate to a human agent immediately.",
        responsebehaviour.GIVE_BEST_GUESS:         "If uncertain, give your best guess and flag it as uncertain.",
        responsebehaviour.DECLINE_TO_ANSWER:       "If uncertain, decline to answer and explain why.",
    }
    lines.append(uncertainty_map.get(g.response_behaviour, ""))

    length_map = {
        ResponseLength.CONCISE:  "Keep responses concise and to the point.",
        ResponseLength.MODERATE: "Keep responses at a moderate length.",
        ResponseLength.DETAILED: "Provide detailed, thorough responses.",
    }
    lines.append(length_map.get(g.response_length, ""))

    return "\n".join(filter(None, lines))

