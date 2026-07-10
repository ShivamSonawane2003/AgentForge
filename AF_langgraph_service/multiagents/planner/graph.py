"""
planner/graph.py — Graph wiring for the Planner agent.

Graph topology:
    [kb_router → kb_query_planner → rag → llm_extraction →]  (optional KB pipeline)
    supervisor → execute_workers → aggregate → END
                        ↓ (all workers failed)
                     replan → execute_workers  (up to max_replans times)

KEY DESIGN PRINCIPLE: task is NEVER captured in a closure — it lives in
AgentState and is read by every node at runtime.  The same compiled graph
handles any task without rebuilding.

PlannerGraphBuilder(BaseAgentGraph) is the primary entry point.
The module-level build_planner_graph() is kept for backward compatibility.
"""
from __future__ import annotations

from typing import Any
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import END, StateGraph

from models import AgentState, SupervisorPlan, WorkerSpec, Act
from tools import build_replanner_prompt

from multiagents.base.agent_graph import BaseAgentGraph
from multiagents.core.logger import get_logger
from multiagents.planner.evaluator import make_aggregator_node, make_replan_node
from multiagents.planner.planner_node import make_supervisor_node
from multiagents.planner.prompts import build_supervisor_prompt, build_aggregator_prompt
from multiagents.planner.wave_executor import WorkerContext, execute_all_waves
from multiagents.shared.helpers import safe_parameters
from multiagents.shared.kb.pipeline import KBPipeline
from multiagents.shared.tools.selector import dedup_tools

logger = get_logger("planner.graph")


# ─────────────────────────────────────────────────────────────────────────────
# Routing predicates (stateless)
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_workers(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    n_results  = len(state.get("worker_results", []))
    worker_results = state.get("worker_results", [])
    any_success = any(r.get("success") for r in worker_results)

    if has_result:
        destination = END
    elif not worker_results:
        destination = "replan"
    elif not any_success:
        destination = "replan"
    else:
        destination = "aggregate"

    logger.info(
        "[ROUTE] after_workers ── has_result=%s  worker_results=%d  any_success=%s  → %s",
        has_result, n_results, any_success, destination,
    )
    return destination


def _route_after_replan(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    status = state.get("status")
    if has_result or status == "error":
        destination = END
    else:
        destination = "execute_workers"

    logger.info(
        "[ROUTE] after_replan ── has_result=%s  status=%s  replan_count=%s  → %s",
        has_result, status, state.get("replan_count", 0), destination,
    )
    return destination


# ─────────────────────────────────────────────────────────────────────────────
# Graph builder
# ─────────────────────────────────────────────────────────────────────────────

class WorkerExecutionNode:
    def __init__(
        self,
        tools: list,
        llm: Any,
        config: Any,
        logger_callback: Any,
        params_text_fn: Any,
    ):
        self.tools = tools
        self.llm = llm
        self.config = config
        self.logger_callback = logger_callback
        self.params_text_fn = params_text_fn

    async def __call__(self, state: AgentState) -> dict:
        task_str = state.get("task", "")
        workers_dicts = state.get("workers", [])
        if not workers_dicts:
            logger.error("[executor] no workers in state")
            return {
                "status": "error",
                "result": None,
                "error": "No workers spawned.",
                "worker_results": [],
                "steps_taken": [],
                "tool_calls": [],
            }

        workers = [WorkerSpec(**w) for w in workers_dicts]
        params_text = self.params_text_fn(state)
        ctx = WorkerContext(
            task=task_str,
            original_parameters=params_text,
            accumulated=state.get("accumulated_context", ""),
        )

        logger.info(
            "[executor] executing %d worker(s) for task=%s",
            len(workers), task_str[:80],
        )

        results, final_accumulated = await execute_all_waves(
            workers=workers,
            tools=self.tools,
            llm=self.llm,
            logger_callback=self.logger_callback,
            config=self.config,
            ctx=ctx,
        )

        for idx, r in enumerate(results, start=1):
            logger.info(
                "\n================ WORKER %d =================\n"
                "Worker ID   : %s\nSubtask     : %s\nSuccess     : %s\n"
                "Output      : %s\nTool Outputs: %s\n"
                "============================================",
                idx,
                r.worker_id,
                r.subtask,
                r.success,
                str(r.output)[:1000],
                r.tool_outputs,
            )
            if not r.success:
                logger.error("[worker:%s] FAILED\nOutput/Error: %s", r.worker_id, r.output)

        tool_calls = [tc for r in results for tc in r.tool_outputs]
        steps_taken = [
            {
                "thought": f"Worker {r.worker_id}: {r.subtask}",
                "action": r.subtask,
                "action_input": {},
                "observation": r.output,
                "success": r.success,
            }
            for r in results
        ]

        logger.info(
            "[executor] complete — %d/%d succeeded",
            sum(1 for r in results if r.success),
            len(results),
        )
        return {
            "worker_results": [r.model_dump() for r in results],
            "tool_calls": tool_calls,
            "steps_taken": steps_taken,
            "accumulated_context": final_accumulated,
            "result": None,
            "error": None,
        }


class PlannerGraphBuilder(BaseAgentGraph):
    def __init__(self, builder: Any, task: str = "") -> None:
        super().__init__(builder, task)

    def build(self) -> StateGraph:
        logger.info("[build_planner_graph] start run_id=%s", getattr(self.ctx.builder, "run_id", ""))

        config = self.ctx.config
        tools = dedup_tools(self.ctx.tools or [])
        llm = self.ctx.llm
        session_id = self.ctx.session_id
        max_replans = getattr(self.ctx.builder, "max_replans", 2)

        supervisor_chain = (
            build_supervisor_prompt(config)
            | llm.with_structured_output(SupervisorPlan, method="function_calling")
        )
        aggregator_chain = build_aggregator_prompt(config) | llm | StrOutputParser()
        replanner_chain = (
            build_replanner_prompt(config, "")
            | llm.with_structured_output(Act, method="function_calling")
        )

        supervisor_node = make_supervisor_node(
            supervisor_chain,
            config,
            llm,
            session_id,
            self._params_text,
        )
        aggregator_node = make_aggregator_node(
            aggregator_chain,
            session_id,
            self._params_text,
        )
        replan_node = make_replan_node(
            replanner_chain,
            session_id,
            max_replans,
            tools,
            self._params_text,
        )
        worker_execution_node = WorkerExecutionNode(
            tools=tools,
            llm=llm,
            config=config,
            logger_callback=self.ctx.logger_callback,
            params_text_fn=self._params_text,
        )

        graph = StateGraph(AgentState)
        graph.add_node("supervisor",      supervisor_node)
        graph.add_node("execute_workers", worker_execution_node)
        graph.add_node("aggregate",       aggregator_node)
        graph.add_node("replan",          replan_node)

        # Optional KB pipeline — sets entry point when enabled.
        kb = KBPipeline(self.ctx)
        if kb.is_enabled:
            kb.wire_graph(graph, next_node="supervisor", entry=True)
            logger.info("[PlannerGraphBuilder] KB pipeline wired kb=%d", len(self.ctx.knowledge_bases))
        else:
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

    @staticmethod
    def _params_text(state: AgentState) -> str:
        return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))


def build_planner_graph(builder: Any, task: str = "") -> StateGraph:
    return PlannerGraphBuilder(builder, task).build()

