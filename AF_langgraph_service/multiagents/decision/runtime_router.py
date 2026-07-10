"""
decision/runtime_router.py — Route parsing and graph-path selection.

parse_router_output : parse raw LLM JSON → (route, complexity, risk, domains, reasoning, missing_params)
select_graph_path   : routing predicate functions used by StateGraph conditional edges.
"""
from __future__ import annotations

import json
from typing import Any, List, Tuple

from langchain_core.messages import HumanMessage

from models import AgentState
from multiagents.core.constants import (
    COMPLEXITY_HIGH,
    COMPLEXITY_MEDIUM,
    RISK_MEDIUM,
    ROUTE_FULL_PIPELINE,
    ROUTE_DIRECT,
    ROUTE_CLARIFY,
    ROUTE_ANALYSIS_ONLY,
    VALID_COMPLEXITY,
    VALID_RISK,
    VALID_ROUTES,
)
from multiagents.core.logger import get_logger, log_step
from multiagents.decision.complexity_classifier import enforce_route

logger = get_logger("decision.runtime_router")


def parse_router_output(
    raw_response: str,
    session_id: str = "",
) -> Tuple[str, str, str, List[str], str, List[str]]:
    """
    Parse the router LLM's raw JSON response.

    Returns
    -------
    (route, complexity, risk_level, domains, reasoning, missing_params)

    Falls back to safe defaults on any parse error.
    """
    route            = ROUTE_FULL_PIPELINE
    complexity       = COMPLEXITY_MEDIUM
    risk_level       = RISK_MEDIUM
    domains: List[str] = []
    reasoning        = ""
    missing_params: List[str] = []

    try:
        clean = raw_response.strip()
        if clean.startswith("```"):
            lines    = clean.splitlines()
            inner    = []
            in_block = False
            for ln in lines:
                if ln.startswith("```") and not in_block:
                    in_block = True
                    continue
                if ln.startswith("```") and in_block:
                    break
                if in_block:
                    inner.append(ln)
            clean = "\n".join(inner).strip()
        if clean.lower().startswith("json"):
            clean = clean[4:].strip()

        parsed = json.loads(clean)

        candidate_route = parsed.get("route", "").lower().strip()
        route = candidate_route if candidate_route in VALID_ROUTES else ROUTE_FULL_PIPELINE
        if candidate_route not in VALID_ROUTES:
            logger.warning(
                "[parse_router_output] unknown_route session=%r raw=%r fallback=%r",
                session_id, candidate_route, ROUTE_FULL_PIPELINE,
            )

        reasoning      = parsed.get("reasoning", "")
        missing_params = [str(p) for p in parsed.get("missing_parameters", [])]

        raw_complexity   = parsed.get("complexity", "").lower().strip()
        complexity       = raw_complexity if raw_complexity in VALID_COMPLEXITY else COMPLEXITY_MEDIUM
        if raw_complexity not in VALID_COMPLEXITY:
            logger.warning(
                "[parse_router_output] unknown_complexity session=%r raw=%r fallback=%r",
                session_id, raw_complexity, COMPLEXITY_MEDIUM,
            )

        raw_risk   = parsed.get("risk_level", "").lower().strip()
        risk_level = raw_risk if raw_risk in VALID_RISK else RISK_MEDIUM
        if raw_risk not in VALID_RISK:
            logger.warning(
                "[parse_router_output] unknown_risk session=%r raw=%r fallback=%r",
                session_id, raw_risk, RISK_MEDIUM,
            )

        domains = [str(d).lower().strip() for d in parsed.get("domains", [])]

    except (json.JSONDecodeError, ValueError) as parse_err:
        logger.warning(
            "[parse_router_output] json_parse_error session=%r error=%r raw_preview=%r fallback=full_pipeline",
            session_id, str(parse_err), raw_response[:200],
        )
        route     = ROUTE_FULL_PIPELINE
        reasoning = f"JSON parse error — defaulted to full_pipeline. Raw: {raw_response[:200]}"

    # Apply hard-invariant enforcement
    route, note = enforce_route(route, complexity, risk_level, session_id)
    if note:
        reasoning = f"{reasoning} {note}".strip()

    log_step(
        logger,
        stage="decision",
        event="parse_router_output",
        input_data={"raw_response": raw_response},
        output_data={
            "route": route,
            "complexity": complexity,
            "risk_level": risk_level,
            "domains": domains,
            "missing_params": missing_params,
            "reasoning": reasoning,
        },
        reasoning="Parsed router output and enforced decision invariants.",
        metadata={"session_id": session_id},
    )

    return route, complexity, risk_level, domains, reasoning, missing_params


# ─────────────────────────────────────────────────────────────────────────────
# Graph routing predicates
# ─────────────────────────────────────────────────────────────────────────────

def route_from_router(state: AgentState) -> str:
    """Conditional edge after the router node."""
    from langgraph.graph import END

    if state.get("status") == "error":
        return END

    route = state.get("route", ROUTE_FULL_PIPELINE)
    logger.info(
        "[route_from_router] route=%r complexity=%r risk=%r domains=%s",
        route,
        state.get("complexity_score", "?"),
        state.get("risk_level", "?"),
        state.get("domains", []),
    )

    if route == ROUTE_DIRECT:
        return "decider"
    if route == ROUTE_CLARIFY:
        return "clarify"
    return "context"


def route_after_context(state: AgentState) -> str:
    """Conditional edge after the context node."""
    from langgraph.graph import END
    return END if state.get("status") == "error" else "analyst"


def route_after_analyst(state: AgentState) -> str:
    """Conditional edge after the analyst node."""
    from langgraph.graph import END
    if state.get("status") == "error":
        return END
    return "decider" if state.get("route") == ROUTE_ANALYSIS_ONLY else "evaluator"

