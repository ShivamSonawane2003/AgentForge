"""
planner_node.py — Supervisor node factory.

The supervisor decomposes the task into a worker plan via structured-output LLM.
It also performs KB enrichment before planning.
"""
from __future__ import annotations

from typing import Any, Dict

from models import AgentState, SupervisorPlan
from multiagents.core.logger import get_logger
from multiagents.shared.helpers import inject_kb

logger = get_logger("planner.planner_node")


def _fallback_worker(task: str) -> Dict[str, Any]:
    logger.warning("[_fallback_worker] empty plan — creating single fallback worker for task=%s", task[:120])
    return {
        "worker_id":     "w1",
        "subtask":       task,
        "required_tools": [],
        "depends_on":    [],
        "priority":      1,
    }


def make_supervisor_node(
    supervisor_chain: Any,
    config: Any,
    llm: Any,
    session_id: str,
    params_text_fn,   # callable(state) -> str
):
    """
    Factory — returns the async *supervisor_node* closed over build-time context.

    Parameters
    ----------
    supervisor_chain : chain
        Pre-built supervisor chain (prompt | llm.with_structured_output(SupervisorPlan)).
    config : AgentConfig
    llm : LLM instance
    session_id : str
    params_text_fn : callable
        ``lambda state: str`` — resolves the parameters text from state.
    """
    async def supervisor_node(state: AgentState) -> dict:
        task: str = state.get("task", "")
        if not task:
            logger.error("[supervisor] no task in state")
            return {
                "status": "error",
                "result": None,
                "error": (
                    "No task provided in state. "
                    "Call compiled.ainvoke({'task': '...', 'parameters': {...}})"
                ),
            }

        logger.info("[supervisor] task=%s", task[:120])
        enriched = inject_kb(state, llm, config, task)
        context = enriched.get("context", {})
        params_text = params_text_fn(state)

        try:
            plan: SupervisorPlan = await supervisor_chain.ainvoke({
                "task":       task,
                "parameters": params_text,
            })
        except Exception as exc:
            logger.error("[supervisor] planning failed: %s", exc, exc_info=True)
            return {
                "status": "error", "result": None, "error": str(exc),
                "workers": [_fallback_worker(task)],
                "updated_context": context, "parameters_text": params_text,
                "session_id": session_id, "agent_name": "planner_agent",
                "steps_taken": [], "tool_calls": [],
            }

        raw_workers = plan.workers or []
        if not raw_workers:
            logger.warning("[supervisor] empty plan — using fallback worker")
            workers_dicts = [_fallback_worker(task)]
        else:
            workers_dicts = [
                {
                    "worker_id":     w.worker_id,
                    "subtask":       w.subtask,
                    "required_tools": w.required_tools or [],
                    "depends_on":    w.depends_on or [],
                    "priority":      w.priority or 1,
                }
                for w in raw_workers
            ]

        logger.info(
            "[supervisor] plan: %d worker(s) — %s",
            len(workers_dicts),
            [(w["worker_id"], w["subtask"][:60]) for w in workers_dicts],
        )
        return {
            "status": "pending", "result": None, "error": None,
            "workers": workers_dicts,
            "supervisor_plan": plan.model_dump() if hasattr(plan, "model_dump") else {},
            "updated_context": context,
            "parameters_text": params_text,
            "accumulated_context": "",
            "session_id": session_id,
            "agent_name": "planner_agent",
            "steps_taken": [], "tool_calls": [],
        }

    return supervisor_node

