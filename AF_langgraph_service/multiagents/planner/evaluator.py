"""
evaluator.py — Aggregator and Replan node factories.

aggregator_node : merges all worker outputs into one coherent final response.
replan_node     : re-plans when all workers fail (up to max_replans times).
"""
from __future__ import annotations

import json
from typing import Any, Callable, List

from langchain_core.messages import AIMessage

from models import Act, AgentState, Response
from multiagents.core.logger import get_logger
from multiagents.shared.tools.formatter import format_tool_calls, available_tools_text

logger = get_logger("planner.evaluator")


class AggregatorNode:
    """Aggregator node object that combines worker outputs into a single response."""

    def __init__(
        self,
        aggregator_chain: Any,
        session_id: str,
        params_text_fn: Callable[[AgentState], str],
    ):
        self.aggregator_chain = aggregator_chain
        self.session_id = session_id
        self.params_text_fn = params_text_fn

    async def __call__(self, state: AgentState) -> dict:
        task: str = state.get("task", "")
        worker_results = state.get("worker_results", [])

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  PLANNER AGGREGATOR — ENTER                                 ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  task           : %s\n"
            "  worker_results : %d",
            task[:200], len(worker_results),
        )

        if not worker_results:
            logger.error("[aggregator] no results")
            return {
                "status": "error",
                "result": None,
                "error": "No worker results to aggregate.",
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls": state.get("tool_calls", []),
                "session_id": self.session_id,
                "agent_name": "planner_agent",
            }

        for r in worker_results:
            logger.info(
                "[aggregator] INPUT worker ── id=%s  success=%s  output=%s",
                r.get("worker_id"), r.get("success"), str(r.get("output", ""))[:300],
            )

        params_text = self.params_text_fn(state)
        results_text = self._build_results_text(worker_results)

        logger.debug(
            "[aggregator] LLM INPUT ──\n  task=%s\n  params=%s\n  results_text=%s",
            task[:300], params_text[:300], results_text[:500],
        )

        try:
            final: str = await self.aggregator_chain.ainvoke({
                "task": task,
                "parameters": params_text,
                "results_text": results_text,
            })
        except Exception as exc:
            logger.error("[aggregator] chain failed: %s", exc, exc_info=True)
            final = self._fallback_aggregation(worker_results)

        logger.info(
            "[aggregator] LLM OUTPUT ── chars=%d  preview=%s",
            len(final), final[:500],
        )
        return {
            "status": "success",
            "result": final,
            "error": None,
            "updated_context": {
                **state.get("updated_context", {}),
                "last_plan": state.get("supervisor_plan", {}),
                "last_result": final,
            },
            "steps_taken": state.get("steps_taken", []),
            "tool_calls": state.get("tool_calls", []),
            "session_id": self.session_id,
            "agent_name": "planner_agent",
            "messages": state.get("messages", []) + [AIMessage(content=final)],
        }

    @staticmethod
    def _build_results_text(worker_results: list) -> str:
        return "\n\n".join(
            f"[{r['worker_id']}] {r['subtask']}\n"
            f"Status: {'✓' if r.get('success') else '✗'}\n"
            f"Output: {r['output']}"
            + format_tool_calls(r.get("tool_outputs", []))
            for r in worker_results
        )

    @staticmethod
    def _fallback_aggregation(worker_results: list) -> str:
        return "\n\n".join(
            r["output"] for r in worker_results if r.get("output", "").strip()
        ) or "Aggregation failed — see individual worker outputs."


class ReplanNode:
    """Replan node object that reconstructs worker plans when a pass fails."""

    def __init__(
        self,
        replanner_chain: Any,
        session_id: str,
        max_replans: int,
        tools: list,
        params_text_fn: Callable[[AgentState], str],
    ):
        self.replanner_chain = replanner_chain
        self.session_id = session_id
        self.max_replans = max_replans
        self._available_tools_str = available_tools_text(tools)
        self.params_text_fn = params_text_fn

    async def __call__(self, state: AgentState) -> dict:
        task: str = state.get("task", "")
        count = state.get("replan_count", 0) + 1
        effective_max = state.get("max_replans", self.max_replans)

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  PLANNER REPLAN — ENTER                                     ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  attempt   : %d / %d\n"
            "  task      : %s",
            count, effective_max, task[:200],
        )

        if count > effective_max:
            logger.warning("[replan] MAX REPLANS EXCEEDED — attempt=%d max=%d", count, effective_max)
            return self._max_replans_exceeded(state, count, effective_max)

        past_steps_text = self._build_past_steps_text(state.get("worker_results", []))
        params_text = self.params_text_fn(state)
        replanner_input = self._build_replanner_input(task, params_text)

        logger.info(
            "[replan] LLM INPUT ──\n  replanner_input : %s\n  plan            : %s\n  past_steps      : %s",
            replanner_input[:400],
            json.dumps(state.get("supervisor_plan", {}))[:300],
            past_steps_text[:400],
        )

        try:
            out: Act = await self.replanner_chain.ainvoke({
                "input": replanner_input,
                "plan": json.dumps(state.get("supervisor_plan", {})),
                "past_steps": past_steps_text,
            })
        except Exception as exc:
            logger.error("[replan] replanner failed: %s", exc, exc_info=True)
            return {
                "status": "error",
                "result": None,
                "error": f"Replanner failed: {exc}",
                "replan_count": count,
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls": state.get("tool_calls", []),
                "session_id": self.session_id,
                "agent_name": "planner_agent",
            }

        logger.info(
            "[replan] LLM OUTPUT ── action_type=%s  raw=%s",
            type(out.action).__name__,
            str(out.model_dump() if hasattr(out, "model_dump") else out)[:500],
        )

        if isinstance(out.action, Response):
            logger.info("[replan] DIRECT RESPONSE from replanner — response=%s", out.action.response[:300])
            return {
                "status": "success",
                "result": out.action.response,
                "error": None,
                "replan_count": count,
                "updated_context": {
                    **state.get("updated_context", {}),
                    "last_result": out.action.response,
                },
                "steps_taken": state.get("steps_taken", []),
                "tool_calls": state.get("tool_calls", []),
                "session_id": self.session_id,
                "agent_name": "planner_agent",
            }

        new_workers = self._build_new_workers(out.action.steps, count)
        for w in new_workers:
            logger.info(
                "[replan] NEW WORKER ── id=%s  subtask=%s  tools=%s  depends_on=%s",
                w["worker_id"], w["subtask"][:120], w.get("required_tools"), w.get("depends_on"),
            )
        logger.info(
            "[replan] new plan: %d worker(s) — %s",
            len(new_workers),
            [(w["worker_id"], w["subtask"][:60]) for w in new_workers],
        )
        return {
            "status": "pending",
            "workers": new_workers,
            "worker_results": [],
            "result": None,
            "error": None,
            "replan_count": count,
        }

    def _max_replans_exceeded(self, state: AgentState, count: int, effective_max: int) -> dict:
        partial = "\n\n".join(
            f"[{r['worker_id']}] {r['output']}"
            for r in state.get("worker_results", [])
            if r.get("output", "").strip()
        )
        msg = (
            f"Max replans ({effective_max}) exceeded. "
            + (f"Partial results:\n{partial}" if partial else "No partial results.")
        )
        logger.error("[replan] %s", msg)
        return {
            "status": "error",
            "result": None,
            "error": msg,
            "replan_count": count,
            "updated_context": state.get("updated_context", {}),
            "steps_taken": state.get("steps_taken", []),
            "tool_calls": state.get("tool_calls", []),
            "session_id": self.session_id,
            "agent_name": "planner_agent",
            "messages": state.get("messages", []) + [AIMessage(content=msg)],
        }

    def _build_past_steps_text(self, worker_results: list) -> str:
        return "\n".join(
            f"{r['worker_id']} ({r.get('subtask', '')[:60]}): "
            f"{'OK' if r.get('success') else 'FAIL'} — {r['output'][:200]}"
            for r in worker_results
        ) or "(none)"

    def _build_replanner_input(self, task: str, params_text: str) -> str:
        return (
            f"Task:\n{task}\n\n"
            f"Parameters:\n{params_text}\n\n"
            f"Available tools (use EXACT names):\n{self._available_tools_str}"
        )

    @staticmethod
    def _build_new_workers(steps: list, count: int) -> list:
        return [
            {
                "worker_id": f"r{count}_w{i + 1}",
                "subtask": s.description or s.step_id,
                "required_tools": [s.tool] if getattr(s, "tool", None) else [],
                "depends_on": getattr(s, "depends_on", []) or [],
                "priority": getattr(s, "priority", 1) or 1,
            }
            for i, s in enumerate(steps)
        ]


def make_aggregator_node(
    aggregator_chain: Any,
    session_id: str,
    params_text_fn: Callable[[AgentState], str],
):
    return AggregatorNode(aggregator_chain, session_id, params_text_fn)


def make_replan_node(
    replanner_chain: Any,
    session_id: str,
    max_replans: int,
    tools: list,
    params_text_fn: Callable[[AgentState], str],
):
    return ReplanNode(replanner_chain, session_id, max_replans, tools, params_text_fn)

