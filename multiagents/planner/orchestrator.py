"""
orchestrator.py — Single-worker execution with retry and exponential backoff.

Paths:
  PATH A — no required_tools → plain LLM chain (no tool overhead).
  PATH B — tools matched     → ReAct AgentExecutor.
  PATH C — tools required but unmatched → structured error (no silent fallback).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.output_parsers import StrOutputParser

from models import WorkerResult, WorkerSpec
from multiagents.core.constants import WORKER_MAX_ITERATIONS, WORKER_TIMEOUT_SECS, WORKER_MAX_RETRIES
from multiagents.core.logger import get_logger
from multiagents.planner.prompts import build_no_tool_worker_prompt, build_worker_prompt
from multiagents.planner.wave_executor import WorkerContext
from multiagents.shared.tools.selector import filter_tools
from multiagents.shared.tools.parser import extract_structured

logger = get_logger("planner.orchestrator")


async def run_single_worker(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    ctx: WorkerContext,
) -> WorkerResult:
    """
    Execute one worker.

    PATH A — no required_tools: plain LLM chain.
    PATH B — tools matched: ReAct AgentExecutor.
    PATH C — tools required but unmatched: structured error.
    """
    t0 = time.monotonic()
    wid = worker_spec.worker_id
    logger.info("[run_single_worker] start worker_id=%s subtask=%s", wid, worker_spec.subtask[:120])

    worker_tools, unmatched = filter_tools(tools, worker_spec.required_tools)

    # ── PATH C: requested tools not in registry ───────────────────────────────
    if unmatched:
        available = [getattr(t, "name", "") for t in tools]
        msg = (
            f"Worker {wid}: required_tools {unmatched} not found in registry. "
            f"Available: {available}"
        )
        logger.error("[worker][%s] tool mismatch — %s", wid, msg)
        return WorkerResult(
            worker_id=wid,
            subtask=worker_spec.subtask,
            output=f"Missing required parameters: tool(s) {unmatched} not available.",
            tool_outputs=[],
            success=False,
            error=msg,
        )

    # ── PATH A: no tools — plain LLM chain ───────────────────────────────────
    if not worker_tools:
        logger.debug("[worker][%s] PATH A (no tools) — %s", wid, worker_spec.subtask[:80])
        chain = build_no_tool_worker_prompt(config, wid) | llm | StrOutputParser()
        try:
            output = await asyncio.wait_for(
                chain.ainvoke({
                    "task":       ctx.task,
                    "parameters": ctx.full_parameters,
                    "input":      worker_spec.subtask,
                }),
                timeout=WORKER_TIMEOUT_SECS,
            )
            logger.info("[worker][%s] PATH A done %.1fs", wid, time.monotonic() - t0)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask,
                output=output or "", tool_outputs=[], success=True,
            )
        except asyncio.TimeoutError:
            logger.error("[worker][%s] PATH A timeout", wid)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False,
                error=f"Timed out after {WORKER_TIMEOUT_SECS}s",
            )
        except Exception as exc:
            logger.error("[worker][%s] PATH A error: %s", wid, exc, exc_info=True)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False, error=str(exc),
            )

    # ── PATH B: tools — ReAct AgentExecutor ──────────────────────────────────
    logger.debug(
        "[worker][%s] PATH B tools=%s — %s",
        wid, [getattr(t, "name", "") for t in worker_tools], worker_spec.subtask[:80],
    )
    agent = create_react_agent(
        llm,
        worker_tools,
        build_worker_prompt(config, wid, ctx.task, ctx.full_parameters),
    )
    executor = AgentExecutor(
        agent=agent,
        tools=worker_tools,
        verbose=True,
        handle_parsing_errors=True,
        return_intermediate_steps=True,
        max_iterations=WORKER_MAX_ITERATIONS,
        max_execution_time=WORKER_TIMEOUT_SECS,
        callbacks=[logger_callback] if logger_callback else [],
    )
    try:
        res = await asyncio.wait_for(
            executor.ainvoke({
                "input":      worker_spec.subtask,
                "task":       ctx.task,
                "parameters": ctx.full_parameters,
            }),
            timeout=WORKER_TIMEOUT_SECS + 30,
        )
        tool_calls = [
            {
                "tool_name":  getattr(action, "tool", None),
                "input":      getattr(action, "tool_input", None),
                "observation": observation,
                "structured": extract_structured((action, observation)),
            }
            for action, observation in res.get("intermediate_steps", [])
        ]
        logger.info(
            "[worker][%s] PATH B done %.1fs — %d tool call(s)",
            wid, time.monotonic() - t0, len(tool_calls),
        )
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask,
            output=res.get("output", ""), tool_outputs=tool_calls, success=True,
        )
    except asyncio.TimeoutError:
        logger.error("[worker][%s] PATH B timeout", wid)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False,
            error=f"Timed out after {WORKER_TIMEOUT_SECS + 30}s",
        )
    except Exception as exc:
        logger.error("[worker][%s] PATH B error: %s", wid, exc, exc_info=True)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False, error=str(exc),
        )


async def run_worker_with_retry(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    ctx: WorkerContext,
    max_retries: int = WORKER_MAX_RETRIES,
) -> WorkerResult:
    """Wrap *run_single_worker* with exponential-backoff retry."""
    logger.info(
        "[run_worker_with_retry] worker_id=%s max_retries=%d",
        worker_spec.worker_id, max_retries,
    )
    result = WorkerResult(
        worker_id=worker_spec.worker_id,
        subtask=worker_spec.subtask,
        output="", tool_outputs=[], success=False,
        error="No attempts made",
    )
    for attempt in range(max_retries + 1):
        result = await run_single_worker(worker_spec, tools, llm, logger_callback, config, ctx)
        if result.success:
            logger.info(
                "[run_worker_with_retry] worker_id=%s success attempt=%d",
                worker_spec.worker_id, attempt + 1,
            )
            return result
        if attempt < max_retries:
            backoff = 2 ** attempt
            logger.warning(
                "[worker][%s] attempt %d/%d failed (%s) — retry in %ds",
                worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
            )
            await asyncio.sleep(backoff)
    logger.error(
        "[run_worker_with_retry] worker_id=%s exhausted retries error=%s",
        worker_spec.worker_id, result.error,
    )
    return result

