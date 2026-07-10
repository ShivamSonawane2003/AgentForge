"""
planner/graph.py — Graph wiring for the Planner agent.

Graph topology:
    supervisor → execute_workers → aggregate → END
                        ↓ (all workers failed)
                     replan → execute_workers  (up to max_replans times)

KEY DESIGN PRINCIPLE: task is NEVER captured in a closure — it lives in
AgentState and is read by every node at runtime. The same compiled graph
handles any task without rebuilding.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import END, StateGraph

from models import AgentState, SupervisorPlan, WorkerSpec, Act
from tools import build_replanner_prompt

from multiagents.core.logger import get_logger
from multiagents.core.telemetry import make_logger_callback
from multiagents.planner.evaluator import make_aggregator_node, make_replan_node
from multiagents.planner.planner_node import make_supervisor_node
from multiagents.planner.prompts import build_supervisor_prompt, build_aggregator_prompt
from multiagents.planner.wave_executor import WorkerContext, execute_all_waves
from multiagents.shared.helpers import safe_parameters
from multiagents.shared.tools.formatter import format_tool_calls
from multiagents.shared.tools.selector import dedup_tools

logger = get_logger("planner.graph")


# ─────────────────────────────────────────────────────────────────────────────
# Routing predicates (stateless)
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_workers(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    n_results  = len(state.get("worker_results", []))
    logger.debug("[_route_after_workers] has_result=%s worker_results=%d", has_result, n_results)
    if has_result:
        return END
    worker_results = state.get("worker_results", [])
    if not worker_results:
        return "replan"
    if not any(r.get("success") for r in worker_results):
        return "replan"
    return "aggregate"


def _route_after_replan(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    if has_result or state.get("status") == "error":
        return END
    return "execute_workers"


# ─────────────────────────────────────────────────────────────────────────────
# Graph builder
# ─────────────────────────────────────────────────────────────────────────────

def build_planner_graph(builder: Any, task: str = "") -> StateGraph:
    """
    Build and return a LangGraph StateGraph for dynamic multi-task planning.

    *task* is accepted for API compatibility only — it is NOT used inside.
    Callers must pass task in the initial state:
        compiled.ainvoke({"task": "...", "parameters": {...}})
    """
    logger.info("[build_planner_graph] start run_id=%s", getattr(builder, "run_id", ""))

    config     = builder.config
    tools: list = dedup_tools(builder.tools or [])
    llm        = builder.llm
    session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
    max_replans: int = getattr(builder, "max_replans", 2)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()

    logger_callback = make_logger_callback(
        run_id=builder.run_id,
        node_id=builder.node_id,
        agent_id=builder.agent_id,
        bot_id=builder.bot_id,
        diagram_id=builder.diagram_id,
        loop=loop,
    )

    # ── Pre-build chains (shared across all invocations of the compiled graph) ─
    supervisor_chain = (
        build_supervisor_prompt(config)
        | llm.with_structured_output(SupervisorPlan, method="function_calling")
    )
    aggregator_chain = build_aggregator_prompt(config) | llm | StrOutputParser()
    replanner_chain  = (
        build_replanner_prompt(config, "")
        | llm.with_structured_output(Act, method="function_calling")
    )

    def _params_text(state: AgentState) -> str:
        return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

    # ── Build nodes ────────────────────────────────────────────────────────────
    supervisor_node  = make_supervisor_node(supervisor_chain, config, llm, session_id, _params_text)
    aggregator_node  = make_aggregator_node(aggregator_chain, session_id, _params_text)
    replan_node      = make_replan_node(replanner_chain, session_id, max_replans, tools, _params_text)

    # ── execute_workers node (inline — uses wave_executor directly) ────────────
    async def worker_execution_node(state: AgentState) -> dict:
        task_str      = state.get("task", "")
        workers_dicts = state.get("workers", [])
        if not workers_dicts:
            logger.error("[executor] no workers in state")
            return {
                "status": "error", "result": None, "error": "No workers spawned.",
                "worker_results": [], "steps_taken": [], "tool_calls": [],
            }

        workers     = [WorkerSpec(**w) for w in workers_dicts]
        params_text = _params_text(state)
        ctx = WorkerContext(
            task=task_str,
            original_parameters=params_text,
            accumulated=state.get("accumulated_context", ""),
        )

        logger.info("[executor] executing %d worker(s) for task=%s", len(workers), task_str[:80])

        results, final_accumulated = await execute_all_waves(
            workers=workers, tools=tools, llm=llm,
            logger_callback=logger_callback, config=config, ctx=ctx,
        )

        for idx, r in enumerate(results, start=1):
            logger.info(
                "\n================ WORKER %d =================\n"
                "Worker ID   : %s\nSubtask     : %s\nSuccess     : %s\n"
                "Output      : %s\nTool Outputs: %s\n"
                "============================================",
                idx, r.worker_id, r.subtask, r.success,
                str(r.output)[:1000], r.tool_outputs,
            )
            if not r.success:
                logger.error("[worker:%s] FAILED\nOutput/Error: %s", r.worker_id, r.output)

        tool_calls  = [tc for r in results for tc in r.tool_outputs]
        steps_taken = [
            {
                "thought":      f"Worker {r.worker_id}: {r.subtask}",
                "action":       r.subtask,
                "action_input": {},
                "observation":  r.output,
                "success":      r.success,
            }
            for r in results
        ]

        logger.info(
            "[executor] complete — %d/%d succeeded",
            sum(1 for r in results if r.success), len(results),
        )
        return {
            "worker_results":     [r.model_dump() for r in results],
            "tool_calls":         tool_calls,
            "steps_taken":        steps_taken,
            "accumulated_context": final_accumulated,
            "result": None, "error": None,
        }

    # ── Wire graph ─────────────────────────────────────────────────────────────
    graph = StateGraph(AgentState)
    graph.add_node("supervisor",     supervisor_node)
    graph.add_node("execute_workers", worker_execution_node)
    graph.add_node("aggregate",      aggregator_node)
    graph.add_node("replan",         replan_node)

    graph.set_entry_point("supervisor")
    graph.add_edge("supervisor", "execute_workers")
    graph.add_conditional_edges(
        "execute_workers",
        _route_after_workers,
        {"aggregate": "aggregate", "replan": "replan", END: END},
    )
    graph.add_conditional_edges(
        "replan",
        _route_after_replan,
        {END: END, "execute_workers": "execute_workers"},
    )
    graph.add_edge("aggregate", END)

    logger.info("[build_planner_graph] graph ready nodes=4")
    return graph

