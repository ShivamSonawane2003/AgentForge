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


class WorkerOrchestrator:
    """Object wrapper for worker execution and retry orchestration."""

    def __init__(
        self,
        tools: list,
        llm: Any,
        logger_callback: Any,
        config: Any,
    ):
        self.tools = tools
        self.llm = llm
        self.logger_callback = logger_callback
        self.config = config

    async def run_single_worker(self, worker_spec: WorkerSpec, ctx: WorkerContext) -> WorkerResult:
        """Execute one worker."""
        t0 = time.monotonic()
        wid = worker_spec.worker_id
        logger.info(
            "\n┌─────────────────────────────────────────────────────────────┐\n"
            "│  PLANNER WORKER START — %s                                  \n"
            "├─────────────────────────────────────────────────────────────┤\n"
            "│  subtask        : %s\n"
            "│  required_tools : %s\n"
            "│  depends_on     : %s\n"
            "│  task_context   : %s\n"
            "│  params_len     : %d\n"
            "└─────────────────────────────────────────────────────────────┘",
            wid, worker_spec.subtask[:200],
            worker_spec.required_tools, worker_spec.depends_on,
            ctx.task[:120], len(ctx.full_parameters),
        )

        worker_tools, unmatched = filter_tools(self.tools, worker_spec.required_tools)

        if unmatched:
            available = [getattr(t, "name", "") for t in self.tools]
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

        if not worker_tools:
            logger.info("[worker][%s] PATH A (no tools) — subtask=%s", wid, worker_spec.subtask[:200])
            chain = build_no_tool_worker_prompt(self.config, wid) | self.llm | StrOutputParser()
            invoke_input = {
                "task": ctx.task,
                "parameters": ctx.full_parameters,
                "input": worker_spec.subtask,
            }
            logger.debug(
                "[worker][%s] PATH A LLM INPUT ──\n  task=%s\n  parameters=%s\n  input=%s",
                wid, ctx.task[:300], ctx.full_parameters[:300], worker_spec.subtask[:300],
            )
            try:
                output = await asyncio.wait_for(
                    chain.ainvoke(invoke_input),
                    timeout=WORKER_TIMEOUT_SECS,
                )
                logger.info(
                    "[worker][%s] PATH A done %.1fs\n  OUTPUT: %s",
                    wid, time.monotonic() - t0, str(output)[:500],
                )
                return WorkerResult(
                    worker_id=wid,
                    subtask=worker_spec.subtask,
                    output=output or "",
                    tool_outputs=[],
                    success=True,
                )
            except asyncio.TimeoutError:
                logger.error("[worker][%s] PATH A timeout", wid)
                return WorkerResult(
                    worker_id=wid,
                    subtask=worker_spec.subtask,
                    output="",
                    tool_outputs=[],
                    success=False,
                    error=f"Timed out after {WORKER_TIMEOUT_SECS}s",
                )
            except Exception as exc:
                logger.error("[worker][%s] PATH A error: %s", wid, exc, exc_info=True)
                return WorkerResult(
                    worker_id=wid,
                    subtask=worker_spec.subtask,
                    output="",
                    tool_outputs=[],
                    success=False,
                    error=str(exc),
                )

        logger.info(
            "[worker][%s] PATH B (with tools) ── tools=%s  subtask=%s",
            wid,
            [getattr(t, "name", "") for t in worker_tools],
            worker_spec.subtask[:200],
        )
        agent = create_react_agent(
            self.llm,
            worker_tools,
            build_worker_prompt(self.config, wid, ctx.task, ctx.full_parameters),
        )
        executor = AgentExecutor(
            agent=agent,
            tools=worker_tools,
            verbose=True,
            handle_parsing_errors=True,
            return_intermediate_steps=True,
            max_iterations=WORKER_MAX_ITERATIONS,
            max_execution_time=WORKER_TIMEOUT_SECS,
            callbacks=[self.logger_callback] if self.logger_callback else [],
        )
        try:
            res = await asyncio.wait_for(
                executor.ainvoke({
                    "input": worker_spec.subtask,
                    "task": ctx.task,
                    "parameters": ctx.full_parameters,
                }),
                timeout=WORKER_TIMEOUT_SECS + 30,
            )
            tool_calls = [
                {
                    "tool_name": getattr(action, "tool", None),
                    "input": getattr(action, "tool_input", None),
                    "observation": observation,
                    "structured": extract_structured((action, observation)),
                }
                for action, observation in res.get("intermediate_steps", [])
            ]
            for idx, tc in enumerate(tool_calls, 1):
                logger.info(
                    "[worker][%s] TOOL CALL %d ──\n"
                    "  tool   : %s\n  input  : %s\n  output : %s",
                    wid, idx, tc["tool_name"],
                    str(tc["input"])[:300], str(tc["observation"])[:300],
                )
            logger.info(
                "\n┌─────────────────────────────────────────────────────────────┐\n"
                "│  PLANNER WORKER DONE — %s                                   \n"
                "├─────────────────────────────────────────────────────────────┤\n"
                "│  path        : B (with tools)\n"
                "│  duration    : %.1fs\n"
                "│  tool_calls  : %d\n"
                "│  output      : %s\n"
                "└─────────────────────────────────────────────────────────────┘",
                wid, time.monotonic() - t0, len(tool_calls),
                str(res.get("output", ""))[:500],
            )
            return WorkerResult(
                worker_id=wid,
                subtask=worker_spec.subtask,
                output=res.get("output", ""),
                tool_outputs=tool_calls,
                success=True,
            )
        except asyncio.TimeoutError:
            logger.error("[worker][%s] PATH B timeout", wid)
            return WorkerResult(
                worker_id=wid,
                subtask=worker_spec.subtask,
                output="",
                tool_outputs=[],
                success=False,
                error=f"Timed out after {WORKER_TIMEOUT_SECS + 30}s",
            )
        except Exception as exc:
            logger.error("[worker][%s] PATH B error: %s", wid, exc, exc_info=True)
            return WorkerResult(
                worker_id=wid,
                subtask=worker_spec.subtask,
                output="",
                tool_outputs=[],
                success=False,
                error=str(exc),
            )

    async def run_worker_with_retry(
        self,
        worker_spec: WorkerSpec,
        ctx: WorkerContext,
        max_retries: int = WORKER_MAX_RETRIES,
    ) -> WorkerResult:
        """Wrap run_single_worker with exponential-backoff retry."""
        logger.info(
            "[run_worker_with_retry] worker_id=%s max_retries=%d",
            worker_spec.worker_id,
            max_retries,
        )
        result = WorkerResult(
            worker_id=worker_spec.worker_id,
            subtask=worker_spec.subtask,
            output="",
            tool_outputs=[],
            success=False,
            error="No attempts made",
        )
        for attempt in range(max_retries + 1):
            result = await self.run_single_worker(worker_spec, ctx)
            if result.success:
                logger.info(
                    "[run_worker_with_retry] worker_id=%s success attempt=%d",
                    worker_spec.worker_id,
                    attempt + 1,
                )
                return result
            if attempt < max_retries:
                backoff = 2 ** attempt
                logger.warning(
                    "[worker][%s] attempt %d/%d failed (%s) — retry in %ds",
                    worker_spec.worker_id,
                    attempt + 1,
                    max_retries + 1,
                    result.error,
                    backoff,
                )
                await asyncio.sleep(backoff)
        logger.error(
            "[run_worker_with_retry] worker_id=%s exhausted retries error=%s",
            worker_spec.worker_id,
            result.error,
        )
        return result


async def run_single_worker(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    ctx: WorkerContext,
) -> WorkerResult:
    orchestrator = WorkerOrchestrator(tools, llm, logger_callback, config)
    return await orchestrator.run_single_worker(worker_spec, ctx)


async def run_worker_with_retry(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    ctx: WorkerContext,
    max_retries: int = WORKER_MAX_RETRIES,
) -> WorkerResult:
    orchestrator = WorkerOrchestrator(tools, llm, logger_callback, config)
    return await orchestrator.run_worker_with_retry(worker_spec, ctx, max_retries=max_retries)

