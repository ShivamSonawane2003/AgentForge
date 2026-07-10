"""
planner_node.py — Supervisor node factory.

The supervisor decomposes the task into a worker plan via structured-output LLM.
It also performs KB enrichment before planning.
"""
from __future__ import annotations

from typing import Any, Callable, Dict

from models import AgentState, SupervisorPlan
from multiagents.core.logger import get_logger
from multiagents.shared.helpers import inject_kb

logger = get_logger("planner.planner_node")


class SupervisorNode:
    """Supervisor node object that creates worker plans from a structured LLM."""

    def __init__(
        self,
        supervisor_chain: Any,
        config: Any,
        llm: Any,
        session_id: str,
        params_text_fn: Callable[[AgentState], str],
    ):
        self.supervisor_chain = supervisor_chain
        self.config = config
        self.llm = llm
        self.session_id = session_id
        self.params_text_fn = params_text_fn

    async def __call__(self, state: AgentState) -> dict:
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

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  PLANNER SUPERVISOR — ENTER                                 ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  session_id : %s\n"
            "  task       : %s",
            self.session_id, task[:300],
        )

        enriched = inject_kb(state, self.llm, self.config, task)
        context = enriched.get("context", {})
        params_text = self.params_text_fn(state)

        logger.info(
            "[supervisor] KB enrichment done — context_keys=%s  params_text_len=%d",
            list(context.keys()) if isinstance(context, dict) else type(context).__name__,
            len(params_text),
        )
        logger.debug(
            "[supervisor] LLM INPUT ──\n  task       : %s\n  parameters : %s",
            task[:500], params_text[:500],
        )

        try:
            plan: SupervisorPlan = await self.supervisor_chain.ainvoke({
                "task": task,
                "parameters": params_text,
            })
        except Exception as exc:
            logger.error("[supervisor] planning failed: %s", exc, exc_info=True)
            return {
                "status": "error",
                "result": None,
                "error": str(exc),
                "workers": [self._fallback_worker(task)],
                "updated_context": context,
                "parameters_text": params_text,
                "session_id": self.session_id,
                "agent_name": "planner_agent",
                "steps_taken": [],
                "tool_calls": [],
            }

        logger.info(
            "[supervisor] LLM OUTPUT (raw plan) ── %s",
            plan.model_dump() if hasattr(plan, "model_dump") else str(plan)[:500],
        )

        workers_dicts = self._build_workers(task, plan.workers or [])

        for w in workers_dicts:
            logger.info(
                "[supervisor] WORKER PLANNED ── id=%s  subtask=%s  tools=%s  depends_on=%s  priority=%s",
                w["worker_id"], w["subtask"][:120], w.get("required_tools"), w.get("depends_on"), w.get("priority"),
            )

        logger.info(
            "[supervisor] plan: %d worker(s) — %s",
            len(workers_dicts),
            [(w["worker_id"], w["subtask"][:60]) for w in workers_dicts],
        )
        return {
            "status": "pending",
            "result": None,
            "error": None,
            "workers": workers_dicts,
            "supervisor_plan": plan.model_dump() if hasattr(plan, "model_dump") else {},
            "updated_context": context,
            "parameters_text": params_text,
            "accumulated_context": "",
            "session_id": self.session_id,
            "agent_name": "planner_agent",
            "steps_taken": [],
            "tool_calls": [],
        }

    @staticmethod
    def _fallback_worker(task: str) -> Dict[str, Any]:
        logger.warning(
            "[_fallback_worker] empty plan — creating single fallback worker for task=%s",
            task[:120],
        )
        return {
            "worker_id": "w1",
            "subtask": task,
            "required_tools": [],
            "depends_on": [],
            "priority": 1,
        }

    def _build_workers(self, task: str, raw_workers: list) -> list:
        if not raw_workers:
            logger.warning("[supervisor] empty plan — using fallback worker")
            return [self._fallback_worker(task)]

        return [
            {
                "worker_id": w.worker_id,
                "subtask": w.subtask,
                "required_tools": w.required_tools or [],
                "depends_on": w.depends_on or [],
                "priority": w.priority or 1,
            }
            for w in raw_workers
        ]


def make_supervisor_node(
    supervisor_chain: Any,
    config: Any,
    llm: Any,
    session_id: str,
    params_text_fn: Callable[[AgentState], str],
):
    return SupervisorNode(supervisor_chain, config, llm, session_id, params_text_fn)

