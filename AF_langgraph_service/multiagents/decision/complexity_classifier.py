"""
decision/complexity_classifier.py — Route enforcement rules.

Encapsulates the business logic that overrides the LLM's initial route choice
based on hard invariants (high risk → full pipeline, very_high complexity → no direct).
"""
from __future__ import annotations

from multiagents.core.constants import (
    COMPLEXITY_VERY_HIGH,
    RISK_HIGH,
    RISK_CRITICAL,
    ROUTE_ANALYSIS_ONLY,
    ROUTE_CLARIFY,
    ROUTE_DIRECT,
    ROUTE_FULL_PIPELINE,
)
from multiagents.core.logger import get_logger

logger = get_logger("decision.complexity_classifier")


def enforce_route(
    route: str,
    complexity: str,
    risk_level: str,
    session_id: str = "",
) -> tuple[str, str]:
    """
    Apply invariant route-enforcement rules.

    Returns *(enforced_route, enforcement_note)* where enforcement_note is
    empty when no change was made.

    Rules:
    1. HIGH or CRITICAL risk → full_pipeline (unless already clarify).
    2. VERY_HIGH complexity + DIRECT → upgrade to analysis_only.
    """
    note = ""

    if risk_level in (RISK_HIGH, RISK_CRITICAL) and route not in (ROUTE_CLARIFY,):
        if route != ROUTE_FULL_PIPELINE:
            note = f"[upgraded to full_pipeline: {risk_level} risk requires thorough evaluation]"
            logger.warning(
                "[enforce_route] session=%r reason=risk_level risk=%r original=%r new=full_pipeline",
                session_id, risk_level, route,
            )
            route = ROUTE_FULL_PIPELINE

    if complexity == COMPLEXITY_VERY_HIGH and route == ROUTE_DIRECT:
        extra = "[upgraded from direct: very_high complexity requires analysis]"
        note  = f"{note} {extra}".strip()
        logger.warning(
            "[enforce_route] session=%r reason=very_high_complexity original=direct new=analysis_only",
            session_id,
        )
        route = ROUTE_ANALYSIS_ONLY

    return route, note

