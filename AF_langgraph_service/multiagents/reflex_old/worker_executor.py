"""
reflex/worker_executor.py — Reflex worker execution (true parallel, no chaining).

Paths:
  PATH A — no required_tools: worker gets ALL available tools (reflex default).
  PATH B — required_tools matched: ReAct executor with filtered tools.
  PATH C — required_tools unmatched + not pseudo-tool: structured error.
  PATH D — no tools at all: plain LLM, task + params only.

No memory is used. External memory is managed by the caller.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate

from models import WorkerResult, WorkerSpec
from multiagents.core.constants import WORKER_MAX_ITERATIONS, WORKER_TIMEOUT_SECS, ALL_WORKERS_TIMEOUT_SECS, WORKER_MAX_RETRIES
from multiagents.core.logger import get_logger
from multiagents.shared.guardrails import guardrail_system_block
from multiagents.shared.tools.selector import filter_tools, normalise
from multiagents.shared.tools.parser import extract_structured

logger = get_logger("reflex.worker_executor")

_PSEUDO_TOOL_TOKENS = {"text_editor", "editor", "writer", "writing", "draft", "compose"}


def _can_fallback_to_reasoning_only(unmatched: List[str]) -> bool:
    for item in unmatched:
        if not any(token in normalise(item) for token in _PSEUDO_TOOL_TOKENS):
            return False
    return bool(unmatched)


def _is_iteration_limited_output(text: str) -> bool:
    if not text:
        return False
    t = text.lower()
    return (
        "iteration limit" in t
        or "time limit" in t
        or "max iterations" in t
        or "stopped due to iteration limit" in t
    )


def _tool_call_succeeded(call: dict) -> bool:
    obs = call.get("observation")
    if isinstance(obs, dict):
        if obs.get("isError") is False:
            return True
        structured = obs.get("structuredContent")
        if isinstance(structured, dict):
            result = structured.get("result")
            if isinstance(result, dict) and result.get("status") == "success":
                return True
    return False


def _has_successful_tool_call(tool_calls: list) -> bool:
    return any(_tool_call_succeeded(c) for c in tool_calls)


async def run_reflex_worker(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    task: str,
    params_str: str,
) -> WorkerResult:
    """Run one reflex worker (four execution paths). No memory used."""
    guardrails_text = guardrail_system_block(config)
    wid = worker_spec.worker_id
    t0  = time.monotonic()
    logger.info(
        "\n┌─────────────────────────────────────────────────────────────┐\n"
        "│  REFLEX WORKER START — %s                                   \n"
        "├─────────────────────────────────────────────────────────────┤\n"
        "│  subtask        : %s\n"
        "│  required_tools : %s\n"
        "│  task_context   : %s\n"
        "│  params_len     : %d\n"
        "└─────────────────────────────────────────────────────────────┘",
        wid, worker_spec.subtask[:200],
        worker_spec.required_tools,
        task[:150], len(params_str),
    )

    # ── Resolve tools ─────────────────────────────────────────────────────────
    if not worker_spec.required_tools:
        worker_tools: list = tools
        unmatched: List[str] = []
        logger.debug("[reflex][%s] PATH A — all %d tools (no constraint)", wid, len(tools))
    else:
        worker_tools, unmatched = filter_tools(tools, worker_spec.required_tools)

    # ── PATH C: required tools not found ─────────────────────────────────────
    if unmatched:
        if _can_fallback_to_reasoning_only(unmatched):
            logger.warning("[reflex][%s] pseudo-tools=%s — fallback to no-tool path", wid, unmatched)
            worker_tools = []
            unmatched = []
        else:
            available = [getattr(t, "name", "") for t in tools]
            msg = (
                f"Worker {wid}: required_tools {unmatched} not found in registry. "
                f"Available: {available}"
            )
            logger.error("[reflex][%s] tool mismatch — %s", wid, msg)
            return WorkerResult(
                worker_id=wid,
                subtask=worker_spec.subtask,
                output=f"Missing required parameters: tool(s) {unmatched} not available.",
                tool_outputs=[], success=False, error=msg,
            )

    # ── PATH D: no tools — plain LLM, task + params only ─────────────────────
    if not worker_tools:
        logger.info(
            "[reflex][%s] PATH D (no tools — plain LLM)\n"
            "  subtask : %s\n  task    : %s\n  params  : %s",
            wid, worker_spec.subtask[:200], task[:200], params_str[:200],
        )
        chain = ChatPromptTemplate.from_messages([
            ("system", f"""You are Reactive Worker [{wid}] for '{getattr(config, "name", "AF Master")}'.
{getattr(config, "description", "")}

{guardrails_text}

Task: {task}

Parameters:
{params_str}

Rules:
- Use ONLY the information provided above.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>" """),
            ("human", "{input}"),
        ]) | llm | StrOutputParser()

        try:
            output = await asyncio.wait_for(
                chain.ainvoke({"input": worker_spec.subtask}),
                timeout=WORKER_TIMEOUT_SECS,
            )
            logger.info(
                "[reflex][%s] PATH D done %.1fs\n  OUTPUT: %s",
                wid, time.monotonic() - t0, str(output)[:500],
            )
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask,
                output=output or "", tool_outputs=[], success=True,
            )
        except asyncio.TimeoutError:
            logger.error("[reflex][%s] PATH D timeout", wid)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False,
                error=f"Timed out after {WORKER_TIMEOUT_SECS}s",
            )
        except Exception as exc:
            logger.error("[reflex][%s] PATH D error: %s", wid, exc, exc_info=True)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False, error=str(exc),
            )

    # ── PATH A / PATH B: tools available — ReAct executor ────────────────────
    path_label  = "A" if not worker_spec.required_tools else "B"
    safe_task   = task.replace("{", "{{").replace("}", "}}")
    safe_params = params_str.replace("{", "{{").replace("}", "}}")

    logger.debug(
        "[reflex][%s] PATH %s tools=%s — %s",
        wid, path_label,
        [getattr(t, "name", "") for t in worker_tools],
        worker_spec.subtask[:80],
    )

    worker_prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are Reactive Worker [{wid}] for '{getattr(config, "name", "AF Master")}'.
{getattr(config, "description", "")}

{guardrails_text}

Task: {safe_task}

Parameters:
{safe_params}

Available tools:
{{tools}}

Tool names:
{{tool_names}}

Rules:
- Use ONLY the tools assigned to you.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>"
- You MUST follow this EXACT ReAct format on every response:
  Thought: <your reasoning>
  Action: <one tool name from [{{tool_names}}]>
  Action Input: <valid JSON object>
  Observation: <tool result>
  (repeat Thought/Action/Action Input/Observation as needed)
  Thought: I now know the final answer
  Final Answer: <your response>
- After every Thought you MUST write either Action or Final Answer on the very next line.
- NEVER write a Thought line without immediately following it with Action or Final Answer."""),
        ("human", "{input}"),
        ("ai", "{agent_scratchpad}"),
    ])

    worker_react = create_react_agent(llm, worker_tools, worker_prompt)
    executor = AgentExecutor(
        agent=worker_react,
        tools=worker_tools,
        verbose=True,
        handle_parsing_errors=True,
        return_intermediate_steps=True,
        max_iterations=WORKER_MAX_ITERATIONS,
        max_execution_time=WORKER_TIMEOUT_SECS,
        callbacks=[logger_callback] if logger_callback else [],
    )

    try:
        result = await asyncio.wait_for(
            executor.ainvoke({"input": worker_spec.subtask}),
            timeout=WORKER_TIMEOUT_SECS + 30,
        )

        tool_calls = []
        for action, observation in result.get("intermediate_steps", []):
            tool_calls.append({
                "tool_name":   getattr(action, "tool", None),
                "input":       getattr(action, "tool_input", None),
                "observation": observation,
                "structured":  extract_structured((action, observation)),
            })

        for idx, tc in enumerate(tool_calls, 1):
            logger.info(
                "[reflex][%s] TOOL CALL %d ──\n"
                "  tool   : %s\n  input  : %s\n  output : %s",
                wid, idx, tc["tool_name"],
                str(tc["input"])[:300], str(tc["observation"])[:300],
            )

        output_text = result.get("output", "") or ""
        if _is_iteration_limited_output(output_text) and _has_successful_tool_call(tool_calls):
            logger.warning("[reflex][%s] normalising iteration-limit output — tool call succeeded", wid)
            output_text = "Completed subtask successfully using tool execution."

        logger.info(
            "\n┌─────────────────────────────────────────────────────────────┐\n"
            "│  REFLEX WORKER DONE — %s                                    \n"
            "├─────────────────────────────────────────────────────────────┤\n"
            "│  path        : %s\n"
            "│  duration    : %.1fs\n"
            "│  tool_calls  : %d\n"
            "│  output      : %s\n"
            "└─────────────────────────────────────────────────────────────┘",
            wid, path_label, time.monotonic() - t0, len(tool_calls),
            output_text[:500],
        )
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask,
            output=output_text, tool_outputs=tool_calls, success=True,
        )
    except asyncio.TimeoutError:
        logger.error("[reflex][%s] tool path timeout", wid)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False,
            error=f"Timed out after {WORKER_TIMEOUT_SECS + 30}s",
        )
    except Exception as exc:
        logger.error("[reflex][%s] tool path error: %s", wid, exc, exc_info=True)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False, error=str(exc),
        )


async def run_reflex_worker_with_retry(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    task: str,
    params_str: str,
    max_retries: int = WORKER_MAX_RETRIES,
) -> WorkerResult:
    """Wrap *run_reflex_worker* with exponential-backoff retry."""
    result = WorkerResult(
        worker_id=worker_spec.worker_id,
        subtask=worker_spec.subtask,
        output="", tool_outputs=[], success=False,
        error="No attempts made",
    )
    for attempt in range(max_retries + 1):
        result = await run_reflex_worker(
            worker_spec, tools, llm, logger_callback, config, task, params_str
        )
        if result.success:
            return result
        if attempt < max_retries:
            backoff = 2 ** attempt
            logger.warning(
                "[reflex][%s] attempt %d/%d failed (%s) — retry in %ds",
                worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
            )
            await asyncio.sleep(backoff)
    logger.error(
        "[reflex][%s] exhausted retries error=%s",
        worker_spec.worker_id, result.error if result else "unknown",
    )
    return result


async def execute_reflex_parallel(
    workers: List[WorkerSpec],
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    task: str,
    params_str: str,
    worker_retries: int = WORKER_MAX_RETRIES,
) -> List[WorkerResult]:
    """
    Run ALL reflex workers simultaneously in a single asyncio.gather.

    True reflex: no dependency ordering, no output chaining, no abort.
    All workers start at the same instant and receive only the original task + params.
    """
    logger.info("[execute_reflex_parallel] firing %d workers simultaneously", len(workers))
    t0 = time.monotonic()

    try:
        results: List[WorkerResult] = list(
            await asyncio.wait_for(
                asyncio.gather(*[
                    run_reflex_worker_with_retry(
                        w, tools, llm, logger_callback, config,
                        task, params_str, max_retries=worker_retries,
                    )
                    for w in workers
                ]),
                timeout=ALL_WORKERS_TIMEOUT_SECS,
            )
        )
    except asyncio.TimeoutError:
        logger.error("[execute_reflex_parallel] global timeout after %ds", ALL_WORKERS_TIMEOUT_SECS)
        results = [
            WorkerResult(
                worker_id=w.worker_id, subtask=w.subtask, output="",
                tool_outputs=[], success=False,
                error=f"Global timeout after {ALL_WORKERS_TIMEOUT_SECS}s",
            )
            for w in workers
        ]

    successes = sum(1 for r in results if r.success)
    logger.info(
        "[execute_reflex_parallel] done %.1fs — %d/%d workers succeeded",
        time.monotonic() - t0, successes, len(results),
    )
    return results

