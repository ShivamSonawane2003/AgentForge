"""
decision/graph.py — Graph wiring for the Decision agent.

Graph topology:
    [KB pipeline →]  router ──> clarify  → END
                            ──> context → analyst ──> evaluator → decider → END
                                                └──> decider → END  (analysis_only)
                            ──> decider → END   (direct)

Agents are stateless — no memory object.
Conversation history is injected by the caller via state["messages"].

DecisionGraphBuilder(BaseAgentGraph) is the primary entry point.
The module-level build_decision_graph() is kept for backward compatibility.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import END, StateGraph

from models import AgentState

from multiagents.base.agent_graph import BaseAgentGraph
from multiagents.core.constants import (
    ANALYST_TIMEOUT_SECS,
    COMPLEXITY_MEDIUM,
    COMPLEXITY_HIGH,
    DETAIL_MAX_CHARS,
    DETAIL_PREVIEW_CHARS,
    RISK_MEDIUM,
    ROUTE_ANALYSIS_ONLY,
    ROUTE_DIRECT,
    ROUTE_FULL_PIPELINE,
)
from multiagents.core.logger import get_logger
from multiagents.core.telemetry import make_logger_callback
from multiagents.decision.prompts import (
    build_analyst_plain_prompt,
    build_analyst_react_prompt,
    build_clarify_prompt,
    build_context_prompt,
    build_decider_prompt,
    build_evaluator_prompt,
    build_router_prompt,
)
from multiagents.decision.runtime_router import (
    parse_router_output,
    route_after_analyst,
    route_after_context,
    route_from_router,
)
from multiagents.shared.guardrails import guardrail_system_block
from multiagents.shared.helpers import inject_kb, safe_parameters
from multiagents.shared.kb.pipeline import KBPipeline
from multiagents.shared.tools.parser import extract_structured

logger = get_logger("decision.graph")


def build_decision_graph(builder: Any, task: str = "") -> StateGraph:
    """
    Build and return the self-routing Decision graph.

    Intelligence analysis (router outputs):
      complexity_score : low | medium | high | very_high
      risk_level       : low | medium | high | critical
      domains          : list of detected knowledge domains

    Route enforcement (invariants applied after LLM assessment):
      risk high/critical  → forced to full_pipeline
      complexity very_high + direct → upgraded to analysis_only
      router JSON parse failure → defaults to full_pipeline
    """
    build_t0   = time.perf_counter()
    llm        = builder.llm
    session_id = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
    tools      = getattr(builder, "tools", None) or []
    agent_name = getattr(builder, "agent_name", "Decision Agent")

    logger.info(
        "[decision] BUILD_START session=%r agent=%r tools=%d",
        session_id, agent_name, len(tools),
    )

    guardrails_text = ""
    config = getattr(builder, "config", None)
    if config:
        try:
            guardrails_text = guardrail_system_block(config)
        except Exception as exc:
            logger.warning("[decision] BUILD guardrail_system_block failed — continuing: %r", str(exc))

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    logger_callback = make_logger_callback(
        run_id=getattr(builder, "run_id", None),
        node_id=getattr(builder, "node_id", None),
        agent_id=getattr(builder, "agent_id", None),
        bot_id=getattr(builder, "bot_id", None),
        diagram_id=getattr(builder, "diagram_id", None),
        loop=loop,
    )

    # ── LLM chains ────────────────────────────────────────────────────────────
    router_chain    = build_router_prompt(agent_name, guardrails_text)    | llm | StrOutputParser()
    context_chain   = build_context_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
    evaluator_chain = build_evaluator_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
    decider_chain   = build_decider_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
    clarify_chain   = build_clarify_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()

    if tools:
        analyst_react_prompt = build_analyst_react_prompt(agent_name, guardrails_text)
        analyst_agent        = create_react_agent(llm, tools, analyst_react_prompt)
        analyst_executor     = AgentExecutor(
            agent=analyst_agent,
            tools=tools,
            verbose=True,
            handle_parsing_errors=(
                "Output format error. You MUST respond with exactly:\n"
                "Thought: <reasoning>\n"
                "Action: <one tool name>\n"
                "Action Input: <json object>\n"
                "One action only. No numbered lists. No multi-step plans."
            ),
            return_intermediate_steps=True,
            max_iterations=10,
            max_execution_time=600,
            callbacks=[logger_callback] if logger_callback else [],
        )
        logger.info("[decision] BUILD analyst_mode=react_executor tools=%s", [t.name for t in tools])
    else:
        analyst_executor    = None
        analyst_plain_chain = build_analyst_plain_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
        logger.info("[decision] BUILD analyst_mode=plain_chain no_tools=True")

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _trunc(text: Any, n: int = 120) -> str:
        s = str(text) if not isinstance(text, str) else text
        return s[:n] + "…" if len(s) > n else s

    def _ms(t0: float) -> float:
        return (time.perf_counter() - t0) * 1000

    def _to_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return str(value)

    def _log_detail(tag: str, payload: Any) -> None:
        text    = _to_text(payload)
        preview = _trunc(text, DETAIL_PREVIEW_CHARS)
        logger.info("[decision][detail] %s chars=%d preview=%r", tag, len(text), preview)
        if len(text) > DETAIL_MAX_CHARS:
            logger.debug("[decision][detail] %s full_truncated_to=%d body=%r", tag, DETAIL_MAX_CHARS, text[:DETAIL_MAX_CHARS])
        else:
            logger.debug("[decision][detail] %s full=%r", tag, text)

    def _log_node_start(node_name: str, state: AgentState, details: dict[str, Any] | None = None) -> None:
        logger.info(
            "[decision][%s] ENTRY session=%r route=%r complexity=%r risk=%r state_keys=%s",
            node_name,
            session_id,
            state.get("route"),
            state.get("complexity_score"),
            state.get("risk_level"),
            list(state.keys()),
        )
        if details:
            logger.debug(
                "[decision][%s] input_details=%s",
                node_name,
                _trunc(json.dumps(details, ensure_ascii=False, default=str), 1200),
            )

    def _log_node_exit(node_name: str, duration_ms: float, state: dict[str, Any]) -> None:
        logger.info(
            "[decision][%s] EXIT session=%r duration_ms=%.1f status=%r error=%r",
            node_name,
            session_id,
            duration_ms,
            state.get("status"),
            state.get("error"),
        )
        if state.get("status") == "error":
            logger.debug(
                "[decision][%s] error_payload=%s",
                node_name,
                _trunc(_to_text(state), 1200),
            )

    def _get_task(state: AgentState) -> str:
        t = state.get("task", "")
        if not t:
            for msg in state.get("messages", []):
                if isinstance(msg, HumanMessage) and msg.content:
                    t = msg.content
                    logger.warning("[decision] task_key_missing recovered_from=HumanMessage preview=%r", _trunc(t, 80))
                    break
        if not t:
            logger.error("[decision] task_not_found state_keys=%s", list(state.keys()))
        return t

    def _get_params_text(state: AgentState) -> str:
        return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

    def _domains_str(state: AgentState) -> str:
        d = state.get("domains", [])
        return ", ".join(d) if d else "general"

    def _carry(state: AgentState) -> dict:
        """Base envelope propagated by every node's return dict."""
        return {
            "session_id":          session_id,
            "agent_name":          "decision_agent",
            "updated_context":     state.get("updated_context", {}),
            "steps_taken":         state.get("steps_taken", []),
            "tool_calls":          state.get("tool_calls", []),
            "parameters_text":     state.get("parameters_text", ""),
            "accumulated_context": state.get("accumulated_context", ""),
            "replan_count":        state.get("replan_count", 0),
            "route":               state.get("route", ROUTE_FULL_PIPELINE),
            "route_reasoning":     state.get("route_reasoning", ""),
            "missing_params":      state.get("missing_params", []),
            "complexity_score":    state.get("complexity_score", COMPLEXITY_MEDIUM),
            "risk_level":          state.get("risk_level", RISK_MEDIUM),
            "domains":             state.get("domains", []),
            "context_summary":     state.get("context_summary", ""),
            "analysis":            state.get("analysis", ""),
            "evaluation":          state.get("evaluation", ""),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 1 — router_node
    # ══════════════════════════════════════════════════════════════════════════
    async def router_node(state: AgentState) -> dict:
        t0          = time.perf_counter()
        task        = _get_task(state)
        params_text = _get_params_text(state)
        tools_available = (
            f"Yes ({len(tools)} tool(s): {', '.join(t.name for t in tools)})"
            if tools else "No"
        )

        _log_node_start(
            "router",
            state,
            {
                "task_preview": task[:300],
                "tools_available": tools_available,
                "params_chars": len(params_text),
            },
        )

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  DECISION NODE 1 — ROUTER                                   ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  session         : %s\n"
            "  task            : %s\n"
            "  tools_available : %s\n"
            "  params_chars    : %d",
            session_id, task[:300], tools_available, len(params_text),
        )
        logger.debug(
            "[decision][router] LLM INPUT ──\n  task=%s\n  parameters=%s\n  tools_available=%s",
            task[:500], params_text[:300], tools_available,
        )

        if not task:
            return {
                **_carry(state),
                "status": "error", "result": None,
                "error": "No task provided in state.",
                "route": ROUTE_FULL_PIPELINE, "route_reasoning": "No task — cannot route.",
                "missing_params": [], "complexity_score": COMPLEXITY_MEDIUM,
                "risk_level": RISK_MEDIUM, "domains": [],
                "parameters_text": params_text,
                "messages": state.get("messages", []),
            }

        try:
            raw_response = await router_chain.ainvoke({
                "task":            task,
                "parameters":      params_text,
                "tools_available": tools_available,
            })
            _log_detail("router.llm_raw_response", raw_response)
        except Exception as exc:
            logger.error("[decision][router] llm_invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            return {
                **_carry(state),
                "status": "pending", "result": None, "error": None,
                "route": ROUTE_FULL_PIPELINE,
                "route_reasoning": f"Router LLM failed ({exc}); defaulting to full_pipeline.",
                "missing_params": [], "complexity_score": COMPLEXITY_HIGH,
                "risk_level": RISK_MEDIUM, "domains": [],
                "parameters_text": params_text,
                "steps_taken": state.get("steps_taken", []) + [{
                    "thought": "Router LLM call failed — defaulting to full_pipeline",
                    "action": "routing", "action_input": {"tools_available": tools_available},
                    "observation": str(exc),
                }],
                "messages": state.get("messages", []) + [HumanMessage(content=task)],
            }

        route, complexity, risk_level, domains, reasoning, missing_params = parse_router_output(
            raw_response, session_id=session_id
        )

        logger.info(
            "[decision][router] EXIT_OK ──\n"
            "  route       : %s\n"
            "  complexity  : %s\n"
            "  risk_level  : %s\n"
            "  domains     : %s\n"
            "  reasoning   : %s\n"
            "  missing     : %s\n"
            "  duration_ms : %.1f",
            route, complexity, risk_level, domains, reasoning[:200],
            missing_params, _ms(t0),
        )

        _log_node_exit("router", _ms(t0), {
            "status": "pending",
            "route": route,
            "complexity_score": complexity,
            "risk_level": risk_level,
            "domains": domains,
        })

        return {
            **_carry(state),
            "status": "pending", "result": None, "error": None,
            "route": route, "route_reasoning": reasoning,
            "missing_params": missing_params,
            "complexity_score": complexity, "risk_level": risk_level, "domains": domains,
            "parameters_text": params_text,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": f"Router: route='{route}' complexity='{complexity}' risk='{risk_level}' domains={domains}",
                "action": "routing",
                "action_input": {"task": task, "tools_available": tools_available, "complexity": complexity, "risk_level": risk_level, "domains": domains},
                "observation": reasoning,
            }],
            "messages": state.get("messages", []) + [HumanMessage(content=task)],
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 2 — clarify_node  (terminal)
    # ══════════════════════════════════════════════════════════════════════════
    async def clarify_node(state: AgentState) -> dict:
        t0             = time.perf_counter()
        task           = _get_task(state)
        missing_params = state.get("missing_params", [])
        missing_str    = "\n".join(f"- {p}" for p in missing_params) if missing_params else "Unspecified"

        _log_node_start(
            "clarify",
            state,
            {
                "task_preview": task[:200],
                "missing_params": missing_params,
                "risk_level": state.get("risk_level", RISK_MEDIUM),
                "domains": _domains_str(state),
            },
        )

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  DECISION NODE 2 — CLARIFY                                  ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  task           : %s\n"
            "  missing_params : %s\n"
            "  risk_level     : %s\n"
            "  domains        : %s",
            task[:200], missing_params, state.get("risk_level", RISK_MEDIUM), _domains_str(state),
        )

        try:
            clarification_text = await clarify_chain.ainvoke({
                "task":               task,
                "missing_parameters": missing_str,
                "risk_level":         state.get("risk_level", RISK_MEDIUM),
                "domains":            _domains_str(state),
            })
            _log_detail("clarify.llm_response", clarification_text)
            logger.info("[decision][clarify] OUTPUT ── %s", str(clarification_text)[:500])
        except Exception as exc:
            logger.error("[decision][clarify] llm_invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            clarification_text = (
                f"Cannot proceed — missing parameters: {missing_str}. "
                "Please provide the required information and retry."
            )

        logger.info("[decision][clarify] EXIT_OK session=%r duration_ms=%.1f", session_id, _ms(t0))
        _log_node_exit("clarify", _ms(t0), {"status": "clarification_needed", "error": None})
        return {
            **_carry(state),
            "status": "clarification_needed", "result": clarification_text, "error": None,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": "Clarification required before decision can be made",
                "action": "clarify",
                "action_input": {"missing_parameters": missing_params, "risk_level": state.get("risk_level", RISK_MEDIUM), "domains": state.get("domains", [])},
                "observation": clarification_text,
            }],
            "messages": state.get("messages", []) + [AIMessage(content=clarification_text)],
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 3 — context_node
    # ══════════════════════════════════════════════════════════════════════════
    async def context_node(state: AgentState) -> dict:
        t0          = time.perf_counter()
        task        = _get_task(state)
        params_text = _get_params_text(state)
        complexity  = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level  = state.get("risk_level", RISK_MEDIUM)
        domains_str = _domains_str(state)

        _log_node_start(
            "context",
            state,
            {
                "task_preview": task[:200],
                "complexity": complexity,
                "risk_level": risk_level,
                "domains": domains_str,
            },
        )

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  DECISION NODE 3 — CONTEXT                                  ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  task       : %s\n"
            "  complexity : %s\n"
            "  risk_level : %s\n"
            "  domains    : %s",
            task[:200], complexity, risk_level, domains_str,
        )

        enriched = state
        if config:
            try:
                enriched = inject_kb(state, llm, config, task)
                logger.info("[decision][context] KB enrichment done")
            except Exception as exc:
                logger.warning("[decision][context] kb_inject_failed session=%r error=%r", session_id, str(exc))
        context = enriched.get("updated_context", {}) or enriched.get("context", {})

        logger.debug(
            "[decision][context] LLM INPUT ──\n  task=%s\n  params=%s\n  complexity=%s  risk=%s  domains=%s",
            task[:300], params_text[:300], complexity, risk_level, domains_str,
        )

        try:
            context_summary = await context_chain.ainvoke({
                "task": task, "parameters": params_text,
                "complexity": complexity, "risk_level": risk_level, "domains": domains_str,
            })
            _log_detail("context.llm_response", context_summary)
            logger.info("[decision][context] OUTPUT ── %s", str(context_summary)[:500])
        except Exception as exc:
            logger.error("[decision][context] llm_invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            return {
                **_carry(state),
                "status": "error", "result": None, "error": str(exc),
                "context_summary": "", "updated_context": context,
                "parameters_text": params_text, "messages": state.get("messages", []),
            }

        logger.info("[decision][context] EXIT_OK session=%r summary_chars=%d duration_ms=%.1f", session_id, len(context_summary), _ms(t0))
        _log_node_exit("context", _ms(t0), {"status": "pending", "error": None})
        return {
            **_carry(state),
            "status": "pending", "result": None, "error": None,
            "context_summary": context_summary, "updated_context": context,
            "parameters_text": params_text,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": f"Context collected (complexity={complexity}, risk={risk_level}, domains={domains_str})",
                "action": "context_collection", "action_input": {"task": task},
                "observation": context_summary,
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 4 — analyst_node
    # ══════════════════════════════════════════════════════════════════════════
    async def analyst_node(state: AgentState) -> dict:
        t0              = time.perf_counter()
        task            = _get_task(state)
        context_summary = state.get("context_summary", "")
        complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level      = state.get("risk_level", RISK_MEDIUM)
        domains_str     = _domains_str(state)
        mode            = "react_executor" if analyst_executor is not None else "plain_chain"

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  DECISION NODE 4 — ANALYST                                  ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  mode            : %s\n"
            "  task            : %s\n"
            "  context_summary : %s\n"
            "  complexity      : %s\n"
            "  risk_level      : %s\n"
            "  domains         : %s",
            mode, task[:200], context_summary[:200],
            complexity, risk_level, domains_str,
        )

        try:
            if analyst_executor is not None:
                res = await asyncio.wait_for(
                    analyst_executor.ainvoke({
                        "task": task, "context_summary": context_summary,
                        "complexity": complexity, "risk_level": risk_level, "domains": domains_str,
                    }),
                    timeout=ANALYST_TIMEOUT_SECS,
                )
                _log_detail("analyst.executor_raw_result", res)
                analysis = res.get("output", "")
                tool_calls: List[Dict] = []

                for idx, (action, observation) in enumerate(res.get("intermediate_steps", []), start=1):
                    tool_name  = getattr(action, "tool", None)
                    tool_input = getattr(action, "tool_input", None)
                    logger.info("[decision][analyst][tool] session=%r step=%d name=%r", session_id, idx, tool_name)
                    tool_calls.append({
                        "tool_name": tool_name, "input": tool_input,
                        "observation": observation,
                        "structured": extract_structured((action, observation)),
                    })

                if tool_calls:
                    tool_results_text = "\n\n--- Tool Results ---\n" + "\n".join(
                        f"Tool  : {tc['tool_name']}\n"
                        f"Input : {json.dumps(tc['input'], ensure_ascii=False, default=str)}\n"
                        f"Result: {json.dumps(tc['observation'], ensure_ascii=False, default=str)}"
                        for tc in tool_calls
                    )
                    analysis = f"{analysis}\n{tool_results_text}"
            else:
                analysis = await analyst_plain_chain.ainvoke({
                    "task": task, "context_summary": context_summary,
                    "complexity": complexity, "risk_level": risk_level, "domains": domains_str,
                })
                tool_calls = []
                _log_detail("analyst.llm_response_no_tools", analysis)

        except asyncio.TimeoutError:
            logger.error("[decision][analyst] timeout session=%r timeout=%ds", session_id, ANALYST_TIMEOUT_SECS)
            return {
                **_carry(state),
                "status": "error", "result": None,
                "error": f"Analyst timed out after {ANALYST_TIMEOUT_SECS}s",
                "analysis": "", "messages": state.get("messages", []),
            }
        except Exception as exc:
            logger.error("[decision][analyst] invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            return {
                **_carry(state),
                "status": "error", "result": None, "error": str(exc),
                "analysis": "", "messages": state.get("messages", []),
            }

        accumulated_tool_calls = state.get("tool_calls", []) + tool_calls
        logger.info("[decision][analyst] EXIT_OK session=%r analysis_chars=%d total_tool_calls=%d duration_ms=%.1f", session_id, len(analysis), len(accumulated_tool_calls), _ms(t0))

        return {
            **_carry(state),
            "status": "pending", "result": None, "error": None,
            "analysis": analysis, "tool_calls": accumulated_tool_calls,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": f"Analyst produced analysis (complexity={complexity}, risk={risk_level})",
                "action": "analysis",
                "action_input": {"tools_used": [tc["tool_name"] for tc in tool_calls], "complexity": complexity, "risk_level": risk_level, "domains": domains_str},
                "observation": analysis[:500],
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 5 — evaluator_node  (full_pipeline route only)
    # ══════════════════════════════════════════════════════════════════════════
    async def evaluator_node(state: AgentState) -> dict:
        t0              = time.perf_counter()
        task            = _get_task(state)
        analysis        = state.get("analysis", "")
        updated_context = state.get("updated_context", {})
        options         = updated_context.get("options")  or "Derive options from the analyst output above."
        criteria        = updated_context.get("criteria") or "Derive evaluation criteria from the task and analysis."
        complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level      = state.get("risk_level", RISK_MEDIUM)
        domains_str     = _domains_str(state)

        try:
            evaluation = await evaluator_chain.ainvoke({
                "task": task, "analysis": analysis, "options": options,
                "criteria": criteria, "complexity": complexity,
                "risk_level": risk_level, "domains": domains_str,
            })
            _log_detail("evaluator.llm_response", evaluation)
        except Exception as exc:
            logger.error("[decision][evaluator] llm_invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            return {
                **_carry(state),
                "status": "error", "result": None, "error": str(exc),
                "evaluation": "", "messages": state.get("messages", []),
            }

        logger.info("[decision][evaluator] EXIT_OK session=%r evaluation_chars=%d duration_ms=%.1f", session_id, len(evaluation), _ms(t0))
        return {
            **_carry(state),
            "status": "pending", "result": None, "error": None,
            "evaluation": evaluation,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": f"Evaluator compared options (complexity={complexity}, risk={risk_level}, domains={domains_str})",
                "action": "evaluation",
                "action_input": {"options": options, "criteria": criteria, "complexity": complexity, "risk_level": risk_level, "domains": domains_str},
                "observation": evaluation[:500],
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 6 — decider_node  (terminal)
    # ══════════════════════════════════════════════════════════════════════════
    async def decider_node(state: AgentState) -> dict:
        t0         = time.perf_counter()
        task       = _get_task(state)
        route      = state.get("route", ROUTE_FULL_PIPELINE)
        complexity = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level = state.get("risk_level", RISK_MEDIUM)

        logger.info("[decision][decider] ENTER session=%r route=%r complexity=%r risk=%r", session_id, route, complexity, risk_level)

        if state.get("status") == "error":
            return {
                **_carry(state),
                "status": "error", "result": None,
                "error": state.get("error", "Pipeline failed before decider"),
                "messages": state.get("messages", []),
            }

        if route == ROUTE_DIRECT:
            decision_input = (
                "This is a direct task that requires no prior analysis.\n"
                f"Parameters: {_get_params_text(state)}"
            )
        elif route == ROUTE_ANALYSIS_ONLY:
            decision_input = state.get("analysis", "")
        else:
            decision_input = state.get("evaluation", state.get("analysis", ""))

        try:
            decision_text = await decider_chain.ainvoke({
                "task": task, "decision_input": decision_input,
                "complexity": complexity, "risk_level": risk_level,
                "domains": _domains_str(state),
            })
            _log_detail("decider.llm_response", decision_text)
        except Exception as exc:
            logger.error("[decision][decider] llm_invoke_failed session=%r error=%r", session_id, str(exc), exc_info=True)
            return {
                **_carry(state),
                "status": "error", "result": None, "error": str(exc),
                "messages": state.get("messages", []),
            }

        logger.info(
            "[decision][decider] EXIT_OK session=%r route=%r complexity=%r risk=%r decision_chars=%d duration_ms=%.1f",
            session_id, route, complexity, risk_level, len(decision_text), _ms(t0),
        )

        return {
            **_carry(state),
            "status": "success", "result": decision_text, "error": None,
            "updated_context": {
                **state.get("updated_context", {}),
                "last_result":      decision_text,
                "route_used":       route,
                "route_reasoning":  state.get("route_reasoning", ""),
                "complexity_score": complexity,
                "risk_level":       risk_level,
                "domains":          state.get("domains", []),
            },
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": f"Decider made final decision (route='{route}', complexity='{complexity}', risk='{risk_level}')",
                "action": "decision",
                "action_input": {"route_used": route, "complexity": complexity, "risk_level": risk_level, "domains": state.get("domains", [])},
                "observation": decision_text,
            }],
            "messages": (
                state.get("messages", []) + [AIMessage(content=decision_text)]
                if decision_text
                else state.get("messages", [])
            ),
        }

    # ══════════════════════════════════════════════════════════════════════════

        _log_node_start(
            "analyst",
            state,
            {
                "mode": mode,
                "task_preview": task[:200],
                "context_preview": context_summary[:200],
                "complexity": complexity,
                "risk_level": risk_level,
                "domains": domains_str,
            },
        )
    # Graph wiring
    # ══════════════════════════════════════════════════════════════════════════
    graph = StateGraph(AgentState)

    graph.add_node("router",    router_node)
    graph.add_node("clarify",   clarify_node)
    graph.add_node("context",   context_node)
    graph.add_node("analyst",   analyst_node)
    graph.add_node("evaluator", evaluator_node)
    graph.add_node("decider",   decider_node)

    # Internal edges (never touch entry point here — handled below).
    graph.add_conditional_edges(
        "router",
        route_from_router,
        {END: END, "decider": "decider", "clarify": "clarify", "context": "context"},
    )
    graph.add_edge("clarify", END)
    graph.add_conditional_edges(
        "context",
        route_after_context,
        {END: END, "analyst": "analyst"},
    )
    graph.add_conditional_edges(
        "analyst",
        route_after_analyst,
        {END: END, "evaluator": "evaluator", "decider": "decider"},
    )
    graph.add_edge("evaluator", "decider")
    graph.add_edge("decider",   END)

    # ── Entry point — set exactly once ────────────────────────────────────────
    # KB pipeline calls set_entry_point("kb_router") when enabled.
    # Without KB the entry is "router".  Never call set_entry_point twice on
    # the same graph — LangGraph adds duplicate START edges and breaks.
    _kb_pipeline = KBPipeline(_DecisionCtxAdapter(builder))
    if _kb_pipeline.is_enabled:
        _kb_pipeline.wire_graph(graph, next_node="router", entry=True)
        logger.info("[decision] KB pipeline wired kb=%d", len(getattr(builder, "knowledge_bases", [])))
    else:
        graph.set_entry_point("router")

    build_ms = (time.perf_counter() - build_t0) * 1000
    logger.info(
        "[decision] BUILD_COMPLETE session=%r nodes=6 tools=%d analyst_mode=%s has_kb=%s build_ms=%.1f",
        session_id, len(tools),
        "react_executor" if analyst_executor else "plain_chain",
        config is not None, build_ms,
    )
    return graph


# ─────────────────────────────────────────────────────────────────────────────
# Minimal adapter so KBPipeline can read from the builder without importing
# AgentGraphContext (avoids circular imports at graph-build time).
# ─────────────────────────────────────────────────────────────────────────────

    _log_node_exit("analyst", _ms(t0), {"status": "pending", "error": None})
class _DecisionCtxAdapter:
    """Thin adapter presenting the builder as an AgentGraphContext to KBPipeline."""

    def __init__(self, builder: Any) -> None:
        self.llm             = builder.llm
        self.config          = getattr(builder, "config", None)
        self.task            = ""
        self.knowledge_bases = list(getattr(builder, "knowledge_bases", []) or [])
        self.default_kb_id   = getattr(builder, "default_kb_id", None)
        self.logger_callback = getattr(builder, "logger_callback", None)


# ─────────────────────────────────────────────────────────────────────────────
# DecisionGraphBuilder — class-based entry point
# ─────────────────────────────────────────────────────────────────────────────

class DecisionGraphBuilder(BaseAgentGraph):
    """
    Builds an uncompiled StateGraph for the Decision agent.

    Delegates all node construction to build_decision_graph() (the original
    function) so that node logic is not duplicated.  The class adds:
      • Proper BaseAgentGraph inheritance (context, telemetry, KB pipeline).
      • A clean build() method consistent with all other agent builders.
    """

    def build(self) -> StateGraph:
        logger.info(
            "[DecisionGraphBuilder] building run_id=%s tools=%d kb=%d",
            self.ctx.run_id, len(self.ctx.tools), len(self.ctx.knowledge_bases),
        )
        # Delegate to the existing function — it already handles KB via the
        # _DecisionCtxAdapter injected above.
        return build_decision_graph(self.ctx.builder, self.ctx.task)


# ─────────────────────────────────────────────────────────────────────────────
# Module-level entry point — backward-compatible
# ─────────────────────────────────────────────────────────────────────────────
# NOTE: build_decision_graph is defined *above* this block.  DecisionGraphBuilder
# delegates back to it so there is only one place with node logic.

