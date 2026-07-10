"""
evaluator.py — Aggregator and Replan node factories.

aggregator_node : merges all worker outputs into one coherent final response.
replan_node     : re-plans when all workers fail (up to max_replans times).
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from langchain_core.messages import AIMessage

from models import Act, AgentState, Response, WorkerSpec
from multiagents.core.logger import get_logger
from multiagents.shared.tools.formatter import format_tool_calls, available_tools_text

logger = get_logger("planner.evaluator")


def make_aggregator_node(
    aggregator_chain: Any,
    session_id: str,
    params_text_fn,   # callable(state) -> str
):
    """Factory — returns the async *aggregator_node*."""

    async def aggregator_node(state: AgentState) -> dict:
        task: str = state.get("task", "")
        worker_results = state.get("worker_results", [])
        if not worker_results:
            logger.error("[aggregator] no results")
            return {
                "status": "error", "result": None,
                "error": "No worker results to aggregate.",
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls": state.get("tool_calls", []),
                "session_id": session_id, "agent_name": "planner_agent",
            }

        params_text = params_text_fn(state)
        results_text = "\n\n".join(
            f"[{r['worker_id']}] {r['subtask']}\n"
            f"Status: {'✓' if r.get('success') else '✗'}\n"
            f"Output: {r['output']}"
            + format_tool_calls(r.get("tool_outputs", []))
            for r in worker_results
        )

        try:
            final: str = await aggregator_chain.ainvoke({
                "task":         task,
                "parameters":   params_text,
                "results_text": results_text,
            })
        except Exception as exc:
            logger.error("[aggregator] chain failed: %s", exc, exc_info=True)
            final = "\n\n".join(
                r["output"] for r in worker_results if r.get("output", "").strip()
            ) or "Aggregation failed — see individual worker outputs."

        logger.info("[aggregator] done — %d chars", len(final))
        return {
            "status": "success", "result": final, "error": None,
            "updated_context": {
                **state.get("updated_context", {}),
                "last_plan":   state.get("supervisor_plan", {}),
                "last_result": final,
            },
            "steps_taken": state.get("steps_taken", []),
            "tool_calls":  state.get("tool_calls", []),
            "session_id":  session_id,
            "agent_name":  "planner_agent",
            "messages":    state.get("messages", []) + [AIMessage(content=final)],
        }

    return aggregator_node


def make_replan_node(
    replanner_chain: Any,
    session_id: str,
    max_replans: int,
    tools: list,
    params_text_fn,   # callable(state) -> str
):
    """Factory — returns the async *replan_node*."""

    _available_tools_str = available_tools_text(tools)

    async def replan_node(state: AgentState) -> dict:
        task: str = state.get("task", "")
        count = state.get("replan_count", 0) + 1
        effective_max = state.get("max_replans", max_replans)

        logger.info("[replan] attempt %d/%d — task=%s", count, effective_max, task[:80])

        if count > effective_max:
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
                "status": "error", "result": None, "error": msg,
                "replan_count": count,
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls":  state.get("tool_calls", []),
                "session_id":  session_id, "agent_name": "planner_agent",
                "messages":    state.get("messages", []) + [AIMessage(content=msg)],
            }

        past_steps_text = "\n".join(
            f"{r['worker_id']} ({r.get('subtask', '')[:60]}): "
            f"{'OK' if r.get('success') else 'FAIL'} — {r['output'][:200]}"
            for r in state.get("worker_results", [])
        ) or "(none)"
        params_text = params_text_fn(state)

        replanner_input = (
            f"Task:\n{task}\n\n"
            f"Parameters:\n{params_text}\n\n"
            f"Available tools (use EXACT names):\n{_available_tools_str}"
        )

        try:
            out: Act = await replanner_chain.ainvoke({
                "input":      replanner_input,
                "plan":       json.dumps(state.get("supervisor_plan", {})),
                "past_steps": past_steps_text,
            })
        except Exception as exc:
            logger.error("[replan] replanner failed: %s", exc, exc_info=True)
            return {
                "status": "error", "result": None,
                "error":  f"Replanner failed: {exc}",
                "replan_count": count,
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls":  state.get("tool_calls", []),
                "session_id":  session_id, "agent_name": "planner_agent",
            }

        if isinstance(out.action, Response):
            logger.info("[replan] direct Response from replanner")
            return {
                "status": "success", "result": out.action.response, "error": None,
                "replan_count": count,
                "updated_context": {
                    **state.get("updated_context", {}),
                    "last_result": out.action.response,
                },
                "steps_taken": state.get("steps_taken", []),
                "tool_calls":  state.get("tool_calls", []),
                "session_id":  session_id, "agent_name": "planner_agent",
            }

        new_workers = [
            {
                "worker_id":      f"r{count}_w{i + 1}",
                "subtask":        s.description or s.step_id,
                "required_tools": [s.tool] if getattr(s, "tool", None) else [],
                "depends_on":     getattr(s, "depends_on", []) or [],
                "priority":       getattr(s, "priority", 1) or 1,
            }
            for i, s in enumerate(out.action.steps)
        ]

        logger.info(
            "[replan] new plan: %d worker(s) — %s",
            len(new_workers),
            [(w["worker_id"], w["subtask"][:60]) for w in new_workers],
        )
        return {
            "status": "pending",
            "workers": new_workers,
            "worker_results": [],
            "result": None, "error": None,
            "replan_count": count,
            # accumulated_context intentionally NOT reset — replanned workers
            # still benefit from outputs produced in earlier passes
        }

    return replan_node

