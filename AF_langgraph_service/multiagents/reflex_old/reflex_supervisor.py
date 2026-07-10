"""
reflex/reflex_supervisor.py — Supervisor node factory for the Reflex agent.

The supervisor decides between:
  • Direct Response — answers without spawning workers (simple tasks).
  • Plan → workers  — creates a list of independent parallel workers.
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from models import Act, AgentState, Plan, Response
from multiagents.core.logger import get_logger
from multiagents.shared.helpers import inject_kb

logger = get_logger("reflex.reflex_supervisor")


def make_reflex_supervisor_node(
    supervisor_chain: Any,
    config: Any,
    llm: Any,
    session_id: str,
    params_text_fn,   # callable(state) -> str
):
    """
    Factory — returns the async *reflex_supervisor* closed over build-time context.
    """
    async def reflex_supervisor(state: AgentState) -> dict:
        task: str = state.get("task", "")

        # Fallback: recover task from HumanMessage history
        if not task:
            for msg in state.get("messages", []):
                if isinstance(msg, HumanMessage) and msg.content:
                    task = msg.content
                    logger.warning(
                        "[reflex][supervisor] 'task' missing — recovered from HumanMessage: %s",
                        task[:120],
                    )
                    break

        if not task:
            logger.error("[reflex][supervisor] no task in state AND no HumanMessage found")
            logger.error("[reflex][supervisor] state keys: %s", list(state.keys()))
            return {
                "status": "error",
                "result": None,
                "error":  "No task provided in state.",
                "workers": [],
                "steps_taken": [],
                "tool_calls":  [],
                "session_id":  session_id,
                "agent_name":  "reflex_agent",
            }

        logger.info(
            "\n╔══════════════════════════════════════════════════════════════╗\n"
            "║  REFLEX SUPERVISOR — ENTER                                   ║\n"
            "╚══════════════════════════════════════════════════════════════╝\n"
            "  session_id : %s\n"
            "  task       : %s",
            session_id, task[:300],
        )

        enriched   = inject_kb(state, llm, config, task)
        context    = enriched.get("context", {})
        params_str = context.get("parameters_text") or params_text_fn(enriched)

        logger.info(
            "[reflex][supervisor] KB enrichment done — context_keys=%s  params_len=%d",
            list(context.keys()) if isinstance(context, dict) else type(context).__name__,
            len(params_str),
        )
        logger.debug(
            "[reflex][supervisor] LLM INPUT ──\n  task       : %s\n  parameters : %s",
            task[:500], params_str[:500],
        )

        try:
            output: Act = await supervisor_chain.ainvoke({
                "task":       task,
                "parameters": params_str,
            })
        except Exception as exc:
            logger.error("[reflex][supervisor] chain failed: %s", exc, exc_info=True)
            return {
                "status": "error",
                "result": None, "error": str(exc),
                "workers": [],
                "steps_taken": [], "tool_calls": [],
                "updated_context": context, "parameters_text": params_str,
                "session_id": session_id, "agent_name": "reflex_agent",
            }

        logger.info(
            "[reflex][supervisor] LLM OUTPUT ── action_type=%s  raw=%s",
            type(output.action).__name__ if output and hasattr(output, "action") else "None",
            str(output.model_dump() if hasattr(output, "model_dump") else output)[:500],
        )

        if output is None or not hasattr(output, "action"):
            logger.error("[reflex][supervisor] structured output returned None or missing action")
            return {
                "status": "error",
                "result": None, "error": "Supervisor returned invalid structured output.",
                "workers": [],
                "steps_taken": [], "tool_calls": [],
                "updated_context": context, "parameters_text": params_str,
                "session_id": session_id, "agent_name": "reflex_agent",
            }

        # ── Direct Response path ──────────────────────────────────────────────
        if isinstance(output.action, Response):
            answer = output.action.response
            logger.info(
                "[reflex][supervisor] DECISION: Direct Response (no workers)\n"
                "  response : %s",
                answer[:500],
            )
            existing = state.get("messages", [])
            return {
                "status": "success",
                "result": answer, "error": None,
                "steps_taken": [{
                    "thought":      "Supervisor answered directly without workers",
                    "action":       "direct_response",
                    "action_input": {},
                    "observation":  answer,
                }],
                "tool_calls": [],
                "updated_context": {**context, "last_result": answer},
                "parameters_text": params_str,
                "session_id": session_id, "agent_name": "reflex_agent",
                "workers": [],
                "messages": existing + [HumanMessage(content=task), AIMessage(content=answer)],
            }

        # ── Plan path ─────────────────────────────────────────────────────────
        if not isinstance(output.action, Plan):
            logger.error("[reflex][supervisor] unexpected action type: %s", type(output.action))
            return {
                "status": "error",
                "result": None, "error": f"Unexpected supervisor action type: {type(output.action)}",
                "workers": [],
                "steps_taken": [], "tool_calls": [],
                "updated_context": context, "parameters_text": params_str,
                "session_id": session_id, "agent_name": "reflex_agent",
            }

        plan: Plan = output.action
        workers = [
            {
                "worker_id":     f"w{i + 1}",
                "subtask":       step.description or step.step_id,
                "required_tools": [step.tool] if (
                    getattr(step, "tool", None) and step.tool != "worker_agent"
                ) else [],
                "depends_on":   [],   # reflex workers are always independent
                "priority":     getattr(step, "priority", 1) or 1,
            }
            for i, step in enumerate(plan.steps)
        ]

        logger.info("[reflex][supervisor] DECISION: Plan with %d parallel worker(s)", len(workers))
        for w in workers:
            logger.info(
                "[reflex][supervisor] WORKER PLANNED ── id=%s  subtask=%s  tools=%s",
                w["worker_id"], w["subtask"][:150], w.get("required_tools"),
            )
        return {
            "status": "pending",
            "result": None, "error": None,
            "workers": workers,
            "steps_taken": [], "tool_calls": [],
            "updated_context": context, "parameters_text": params_str,
            "session_id": session_id, "agent_name": "reflex_agent",
            "messages": state.get("messages", []) + [HumanMessage(content=task)],
        }

    return reflex_supervisor

