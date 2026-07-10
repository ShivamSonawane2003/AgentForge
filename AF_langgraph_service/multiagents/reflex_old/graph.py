"""
reflex/graph.py — Graph wiring for the Reflex agent.

Graph topology:
    [KB pipeline →]  reflex_supervisor → reflex_workers → END
                                       ↘ direct Response → END

All workers fire simultaneously (true reflex: no dependency waves, no output chaining).
Agents are stateless — conversation history injected via state["messages"] by the caller.

ReflexGraphBuilder(BaseAgentGraph) is the primary entry point.
The module-level build_reflex_graph() is kept for backward compatibility.
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, StateGraph

from models import Act, AgentState, WorkerSpec

from multiagents.base.agent_graph import BaseAgentGraph
from multiagents.core.logger import get_logger
from multiagents.reflex.prompts import build_reflex_supervisor_prompt
from multiagents.reflex.reflex_supervisor import make_reflex_supervisor_node
from multiagents.reflex.worker_executor import execute_reflex_parallel
from multiagents.shared.helpers import safe_parameters
from multiagents.shared.kb.pipeline import KBPipeline

logger = get_logger("reflex.graph")


# ─────────────────────────────────────────────────────────────────────────────
# Routing predicate (stateless)
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_supervisor(state: AgentState) -> str:
    has_result    = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    workers_count = len(state.get("workers", []))

    if has_result:
        destination = END
    elif workers_count > 0:
        destination = "reflex_workers"
    else:
        destination = END

    logger.info(
        "[ROUTE] reflex after_supervisor ── has_result=%s  workers=%d  status=%s  → %s",
        has_result, workers_count, state.get("status"), destination,
    )
    return destination


# ─────────────────────────────────────────────────────────────────────────────
# ReflexWorkersNode — callable class that owns the parallel-worker execution
# ─────────────────────────────────────────────────────────────────────────────

class ReflexWorkersNode:
    """
    Callable class for the reflex_workers graph node.

    Fires all workers in parallel and aggregates results.

    Parameters
    ----------
    tools : list
    llm : BaseLanguageModel
    config : AgentConfig
    logger_callback : AgentStepLogger | None
    session_id : str
    params_text_fn : Callable[[AgentState], str]
    """

    def __init__(
        self,
        tools: list,
        llm: Any,
        config: Any,
        logger_callback: Any,
        session_id: str,
        params_text_fn: Any,
    ) -> None:
        self._tools           = tools
        self._llm             = llm
        self._config          = config
        self._logger_callback = logger_callback
        self._session_id      = session_id
        self._params_text_fn  = params_text_fn

    async def __call__(self, state: AgentState) -> dict:
        task_str      = state.get("task", "")
        workers_dicts = state.get("workers", [])

        if not workers_dicts:
            logger.error("[ReflexWorkersNode] no workers in state")
            return {
                "status":          "error",
                "result":          None,
                "error":           "No workers spawned.",
                "steps_taken":     [],
                "tool_calls":      [],
                "updated_context": state.get("updated_context", {}),
                "session_id":      self._session_id,
                "agent_name":      "reflex_agent",
            }

        workers    = [WorkerSpec(**w) for w in workers_dicts]
        params_str = self._params_text_fn(state)

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  REFLEX WORKERS NODE — ENTER                                ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  task         : %s\n"
            "  workers      : %d\n"
            "  tools_avail  : %d\n"
            "  params_len   : %d",
            task_str[:200], len(workers), len(self._tools), len(params_str),
        )
        for w in workers:
            logger.info(
                "[ReflexWorkersNode] DISPATCH ── id=%s  subtask=%s  tools=%s",
                w.worker_id, w.subtask[:150], w.required_tools,
            )

        results = await execute_reflex_parallel(
            workers=workers,
            tools=self._tools,
            llm=self._llm,
            logger_callback=self._logger_callback,
            config=self._config,
            task=task_str,
            params_str=params_str,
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
                "\n==== WORKER %d ==== id=%s subtask=%s success=%s output=%.200s",
                idx, r.worker_id, r.subtask, r.success, str(r.output),
            )

        successful_outputs = [r.output for r in results if r.success and r.output]
        final_result       = "\n\n".join(successful_outputs) if successful_outputs else None
        failed             = [r for r in results if not r.success]
        has_any_success    = len(failed) < len(results)

        logger.info(
            "[ReflexWorkersNode] complete — %d/%d succeeded",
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
            "session_id":      self._session_id,
            "agent_name":      "reflex_agent",
            "messages":        new_messages,
        }


# ─────────────────────────────────────────────────────────────────────────────
# Graph builder
# ─────────────────────────────────────────────────────────────────────────────

class ReflexGraphBuilder(BaseAgentGraph):
    """
    Builds an uncompiled StateGraph for the Reflex (parallel-worker) agent.

    Graph topology:
        [KB pipeline →]  reflex_supervisor → reflex_workers → END
                                           ↘ direct Response  → END
    """

    def build(self) -> StateGraph:
        ctx        = self.ctx
        config     = ctx.config
        tools      = ctx.tools or []
        llm        = ctx.llm
        session_id = ctx.session_id

        logger.info(
            "[ReflexGraphBuilder] building run_id=%s tools=%d kb=%d",
            ctx.run_id, len(tools), len(ctx.knowledge_bases),
        )

        def _params_text(state: AgentState) -> str:
            return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

        supervisor_chain = (
            build_reflex_supervisor_prompt(config)
            | llm.with_structured_output(Act, method="function_calling")
        )

        reflex_supervisor = make_reflex_supervisor_node(
            supervisor_chain, config, llm, session_id, _params_text
        )

        reflex_workers = ReflexWorkersNode(
            tools=tools,
            llm=llm,
            config=config,
            logger_callback=ctx.logger_callback,
            session_id=session_id,
            params_text_fn=_params_text,
        )

        # ── Graph ──────────────────────────────────────────────────────────────
        graph = StateGraph(AgentState)
        graph.add_node("reflex_supervisor", reflex_supervisor)
        graph.add_node("reflex_workers",    reflex_workers)

        # Optional KB pipeline — sets entry point when enabled.
        kb = KBPipeline(ctx)
        if kb.is_enabled:
            kb.wire_graph(graph, next_node="reflex_supervisor", entry=True)
            logger.info("[ReflexGraphBuilder] KB pipeline wired kb=%d", len(ctx.knowledge_bases))
        else:
            graph.set_entry_point("reflex_supervisor")

        graph.add_conditional_edges(
            "reflex_supervisor",
            _route_after_supervisor,
            {END: END, "reflex_workers": "reflex_workers"},
        )
        graph.add_edge("reflex_workers", END)

        logger.info("[ReflexGraphBuilder] graph ready")
        return graph


# ─────────────────────────────────────────────────────────────────────────────
# Module-level entry point — backward-compatible
# ─────────────────────────────────────────────────────────────────────────────

def build_reflex_graph(builder: Any, task: str = "") -> StateGraph:
    """
    Build and return a LangGraph StateGraph for the Reflex agent.

    Delegates to ReflexGraphBuilder.  *task* is kept for API compatibility.
    """
    return ReflexGraphBuilder(builder, task).build()

