"""
reflex/reflex_aggregator.py — Aggregator node for the Reflex agent.

Merges parallel worker outputs into a single final result.

Three paths (in order, no fallthrough):
  PATH 1 — 1 worker        : passthrough, zero extra LLM cost
  PATH 2 — all succeeded   : structured label join, zero extra LLM cost
  PATH 3 — mixed/all fail  : single LLM synthesis call
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate

from models import AgentState
from multiagents.core.logger import get_logger

logger = get_logger("reflex.aggregator")


class ReflexAggregatorNode:
    """
    Callable graph node that aggregates worker results into a final result.

    Receives state after reflex_workers completes. Reads worker_results (list
    of dicts from WorkerResult.model_dump()) and writes back result + status.
    """

    def __init__(self, llm: Any, session_id: str) -> None:
        self._llm        = llm
        self._session_id = session_id

    def _build_return(self, state: AgentState, result: str | None, status: str) -> dict:
        """Shared return builder — updates context and appends AIMessage."""
        existing        = state.get("messages", [])
        updated_context = {**state.get("updated_context", {}), "last_result": result}
        new_messages    = existing + [AIMessage(content=result)] if result else existing
        return {
            "result":          result,
            "status":          status,
            "updated_context": updated_context,
            "messages":        new_messages,
        }

    async def __call__(self, state: AgentState) -> dict:
        worker_results = state.get("worker_results", [])
        task           = state.get("task", "")

        if not worker_results:
            logger.warning("[ReflexAggregatorNode] no worker_results in state — passing through")
            return {}

        successful = [r for r in worker_results if r.get("success") and r.get("output")]
        failed     = [r for r in worker_results if not r.get("success")]

        logger.info(
            "[ReflexAggregatorNode] %d total  %d success  %d failed",
            len(worker_results), len(successful), len(failed),
        )

        # PATH 1 — single worker: passthrough, no extra LLM call
        if len(worker_results) == 1:
            output = successful[0]["output"] if successful else None
            logger.info("[ReflexAggregatorNode] PATH 1 — single worker passthrough")
            return self._build_return(state, output, "success" if output else "error")

        # PATH 2 — all workers succeeded: structured label join, no LLM call
        if successful and not failed:
            parts = [
                f"[{r.get('subtask', r.get('worker_id', f'Worker {i + 1}'))}]\n{r['output']}"
                for i, r in enumerate(successful)
            ]
            final = "\n\n".join(parts)
            logger.info("[ReflexAggregatorNode] PATH 2 — all-success label join (%d parts)", len(parts))
            return self._build_return(state, final, "success")

        # PATH 3 — mixed/all failed: LLM synthesis of successful outputs only
        if not successful:
            logger.error("[ReflexAggregatorNode] PATH 3 — all workers failed, no output to synthesize")
            return self._build_return(state, None, "error")

        parts_text = "\n\n".join(
            f"[{r.get('subtask', r.get('worker_id', f'Worker {i + 1}'))}]\n{r['output']}"
            for i, r in enumerate(successful)
        )
        prompt = ChatPromptTemplate.from_messages([
            (
                "system",
                "You are a synthesis assistant. Given partial worker results for a task, "
                "combine them into a single clear and concise answer. "
                "Note briefly if any part could not be completed.",
            ),
            (
                "human",
                "Original task:\n{task}\n\n"
                "Worker results:\n{parts}\n\n"
                "Failed workers: {failed_count}. Synthesize a final answer.",
            ),
        ])
        chain  = prompt | self._llm | StrOutputParser()
        result = await chain.ainvoke({
            "task":         task,
            "parts":        parts_text,
            "failed_count": len(failed),
        })
        logger.info("[ReflexAggregatorNode] PATH 3 — LLM synthesis complete (mixed results)")
        return self._build_return(state, result, "success")


__all__ = ["ReflexAggregatorNode"]

