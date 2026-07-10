"""
reflex/graph.py — Graph wiring for the Reflex agent.

Graph topology:
    reflex_supervisor → reflex_workers → END
                      ↘ direct Response → END

All workers fire simultaneously (true reflex: no dependency waves, no output chaining).
No memory is used inside workers. External memory is managed by the caller.
"""
from __future__ import annotations

import asyncio
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, StateGraph

from models import Act, AgentState, WorkerSpec

from multiagents.core.logger import get_logger
from multiagents.core.telemetry import make_logger_callback
from multiagents.reflex.prompts import build_reflex_supervisor_prompt
from multiagents.reflex.reflex_supervisor import make_reflex_supervisor_node
from multiagents.reflex.worker_executor import execute_reflex_parallel
from multiagents.shared.helpers import safe_parameters

logger = get_logger("reflex.graph")


def _route_after_supervisor(state: AgentState) -> str:
    has_result    = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    workers_count = len(state.get("workers", []))
    logger.debug(
        "[_route_after_supervisor] has_result=%s workers=%d status=%s",
        has_result, workers_count, state.get("status"),
    )
    if has_result:
        return END
    if workers_count > 0:
        return "reflex_workers"
    return END


def build_reflex_graph(builder: Any, task: str = "") -> StateGraph:
    logger.info("[build_reflex_graph] start run_id=%s", getattr(builder, "run_id", ""))

    config     = builder.config
    tools: list = builder.tools or []
    llm        = builder.llm
    session_id: str = (
        getattr(builder, "session_id", None)
        or getattr(builder, "run_id", "")
        or ""
    )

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

    supervisor_chain = build_reflex_supervisor_prompt(config) | llm.with_structured_output(
        Act, method="function_calling"
    )

    def _params_text(state: AgentState) -> str:
        return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

    reflex_supervisor = make_reflex_supervisor_node(
        supervisor_chain, config, llm, session_id, _params_text
    )

    async def reflex_workers_node(state: AgentState) -> dict:
        task_str      = state.get("task", "")
        workers_dicts = state.get("workers", [])
        if not workers_dicts:
            logger.error("[reflex][workers_node] no workers in state")
            return {
                "status": "error",
                "result": None, "error": "No workers spawned.",
                "steps_taken": [], "tool_calls": [],
                "updated_context": state.get("updated_context", {}),
                "session_id": session_id, "agent_name": "reflex_agent",
            }

        workers    = [WorkerSpec(**w) for w in workers_dicts]
        params_str = _params_text(state)

        logger.info(
            "[reflex][workers_node] firing %d workers in parallel for task=%s",
            len(workers), task_str[:80],
        )

        results = await execute_reflex_parallel(
            workers=workers, tools=tools, llm=llm,
            logger_callback=logger_callback, config=config,
            task=task_str, params_str=params_str,
        )

        tool_calls  = [tc for r in results for tc in r.tool_outputs]
        steps_taken = [
            {
                "thought":      f"Worker {r.worker_id} handling: {r.subtask}",
                "action":       r.subtask,
                "action_input": {},
                "observation":  r.output,
                "success":      r.success,
            }
            for r in results
        ]

        for idx, r in enumerate(results, start=1):
            logger.info(
                "\n================ WORKER %d =================\n"
                "Worker ID   : %s\nSubtask     : %s\nSuccess     : %s\n"
                "Output      : %s\nTool Outputs: %s\n"
                "============================================",
                idx, r.worker_id, r.subtask, r.success,
                str(r.output)[:1000], r.tool_outputs,
            )

        successful_outputs = [r.output for r in results if r.success and r.output]
        final_result       = "\n\n".join(successful_outputs) if successful_outputs else None
        failed             = [r for r in results if not r.success]
        has_any_success    = len(failed) < len(results)

        logger.info(
            "[reflex][workers_node] complete — %d/%d succeeded",
            len(results) - len(failed), len(results),
        )

        updated_context = {**state.get("updated_context", {}), "last_result": final_result}
        existing        = state.get("messages", [])
        new_messages    = (
            existing + [AIMessage(content=final_result)] if final_result else existing
        )

        return {
            "status":          "success" if has_any_success else "error",
            "result":          final_result,
            "error":           None if has_any_success else "All workers failed.",
            "worker_results":  [r.model_dump() for r in results],
            "steps_taken":     steps_taken,
            "tool_calls":      tool_calls,
            "updated_context": updated_context,
            "session_id":      session_id,
            "agent_name":      "reflex_agent",
            "messages":        new_messages,
        }

    graph = StateGraph(AgentState)
    graph.add_node("reflex_supervisor", reflex_supervisor)
    graph.add_node("reflex_workers",    reflex_workers_node)
    graph.set_entry_point("reflex_supervisor")
    graph.add_conditional_edges(
        "reflex_supervisor",
        _route_after_supervisor,
        {END: END, "reflex_workers": "reflex_workers"},
    )
    graph.add_edge("reflex_workers", END)

    logger.info("[build_reflex_graph] graph ready nodes=2")
    return graph

