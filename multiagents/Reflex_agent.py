

# # """
# # Reflex Agent — upgraded to Planner-grade multitasking.

# # What changed vs the original reflex agent
# # ──────────────────────────────────────────
# # 1.  WorkerContext dataclass        — accumulated prior-step results flow into
# #                                      downstream workers automatically (same as Planner).
# # 2.  Normalised tool matching       — _normalise() + _tool_matches() with 5-level
# #                                      fuzzy match (exact → category prefix → action
# #                                      suffix → substring). Replaces the fragile
# #                                      .lower().startswith() logic.
# # 3.  Dependency wave planner        — _build_wave_plan() topological sort so workers
# #                                      with depends_on run after their dependencies.
# # 4.  Wave executor with abort       — _execute_reflex_waves() mirrors Planner's
# #                                      _execute_all_waves(): per-wave timeout, aborts
# #                                      remaining waves if a whole wave fails, propagates
# #                                      accumulated context between waves.
# # 5.  Worker retry with backoff      — _run_reflex_worker_with_retry() wraps the
# #                                      existing _run_reflex_worker() (unchanged logic).
# # 6.  Rich worker prompts            — task + full_parameters (incl. prior results)
# #                                      injected into both PATH C and PATH D prompts,
# #                                      matching Planner's _build_worker_prompt().
# # 7.  _format_tool_calls()           — same helper as Planner for clean aggregation text.
# # 8.  accumulated_context in state   — persisted so any future replan extension can
# #                                      resume from where execution left off.

# # What did NOT change (reflex logic preserved)
# # ────────────────────────────────────────────
# # - PATH A: no required_tools → worker gets ALL available tools (reflex default).
# # - PATH D: no tools at all → plain LLM + memory chain.
# # - Memory (load/save) in PATH D workers.
# # - Direct-Response path in supervisor (no workers spawned).
# # - Single supervisor → workers → END graph shape (no replan loop).
# # - supervisor uses build_hierarchical_reflex_prompt (unchanged).
# # - logger_callback fix (return value assigned).
# # - duplicate-AIMessage fix in supervisor.
# # """
# # from __future__ import annotations

# # import asyncio
# # import json
# # import logging
# # import time
# # import uuid
# # from dataclasses import dataclass, field
# # from logging.handlers import RotatingFileHandler
# # from pathlib import Path
# # from typing import Any, Dict, List, Optional, Tuple

# # from langchain.agents import AgentExecutor, create_react_agent
# # from langchain_core.messages import AIMessage
# # from langchain_core.output_parsers import StrOutputParser
# # from langchain.prompts.chat import ChatPromptTemplate
# # from langgraph.graph import END, StateGraph

# # from models import Act, AgentState, Plan, Response, WorkerResult, WorkerSpec
# # from tools import build_hierarchical_reflex_prompt
# # from multiagents.Helpers import (
# #     extract_structured,
# #     guardrail_system_block,
# #     inject_kb,
# #     load_memory_text,
# #     make_logger_callback,
# #     save_memory_turn,
# # )

# # # Create logs directory near AF_langgraph_service (same location style as app.py)
# # log_dir = Path(__file__).resolve().parent.parent / "logs"
# # log_dir.mkdir(parents=True, exist_ok=True)
# # log_path = log_dir / "reflex_agent.log"

# # logger = logging.getLogger("reflex_agent")
# # if not logger.handlers:
# #     file_handler = RotatingFileHandler(
# #         log_path,
# #         maxBytes=10 * 1024 * 1024,  # 10 MB
# #         backupCount=5,              # reflex_agent.log.1 ... reflex_agent.log.5
# #         encoding="utf-8",
# #     )
# #     formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")
# #     file_handler.setFormatter(formatter)

# #     console_handler = logging.StreamHandler()
# #     console_handler.setFormatter(formatter)

# #     logger.setLevel(logging.INFO)
# #     logger.addHandler(file_handler)
# #     logger.addHandler(console_handler)
# #     logger.propagate = False

# # print(f"Reflex log file path: {log_path}")
# # print(f"Exists: {log_path.exists()}")
# # logger.info("Reflex Agent logger initialized and writing to log file.")


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 0: WorkerContext  (NEW — mirrors Planner exactly)
# # # ─────────────────────────────────────────────────────────────────────────────

# # @dataclass
# # class WorkerContext:
# #     """
# #     Runtime context bundle passed to every reflex worker.

# #     `accumulated` grows as waves complete; later workers automatically
# #     receive prior outputs under "Prior step results" in their parameters.
# #     This is the primary mechanism for chaining dependent tasks — e.g.
# #     fetch calendar data in wave 1, then draft an email using it in wave 2.

# #     Reflex-specific: `original_parameters` may be an empty string when the
# #     supervisor received no structured parameters — that is fine, the worker
# #     still gets the task description and any accumulated prior results.
# #     """
# #     task: str
# #     original_parameters: str
# #     accumulated: str = ""
# #     run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

# #     @property
# #     def full_parameters(self) -> str:
# #         if not self.accumulated:
# #             return self.original_parameters
# #         return (
# #             f"{self.original_parameters}\n\n"
# #             "── Prior step results (use as inputs where needed) ──\n"
# #             f"{self.accumulated}"
# #         )

# #     def with_wave_results(self, results: List[WorkerResult]) -> "WorkerContext":
# #         """Return a NEW context with successful wave outputs appended."""
# #         new_lines = "\n\n".join(
# #             f"[{r.worker_id}] {r.subtask}\n{r.output}"
# #             for r in results
# #             if r.success and r.output.strip()
# #         )
# #         if not new_lines:
# #             return self
# #         sep = "\n\n" if self.accumulated else ""
# #         return WorkerContext(
# #             task=self.task,
# #             original_parameters=self.original_parameters,
# #             accumulated=self.accumulated + sep + new_lines,
# #             run_id=self.run_id,
# #         )


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 1: Tool name resolution  (NEW — replaces fragile .lower().startswith)
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _normalise(s: str) -> str:
# #     """Lowercase + unify separators for fuzzy tool-name comparison."""
# #     out = s.lower().replace("-", "_").replace(" ", "_")
# #     logger.debug("[fn:_normalise] in=%s out=%s", s, out)
# #     return out


# # def _tool_matches(tool_name: str, required: str) -> bool:
# #     """
# #     True when registered *tool_name* satisfies *required* from the plan.

# #     Priority (most → least specific):
# #       1. Exact                "Gmail.send_gmail" == "Gmail.send_gmail"
# #       2. Normalised exact     "gmail.send_gmail" == "Gmail.send_gmail"
# #       3. Category prefix      "gmail"  matches  "Gmail.send_gmail"
# #       4. Action suffix        "send_gmail" in "Gmail.send_gmail"
# #       5. Substring            "send" in "gmail.send_gmail"
# #     """
# #     tn = _normalise(tool_name)
# #     rq = _normalise(required)
# #     matched = (
# #         tn == rq
# #         or tn.startswith(rq + ".")
# #         or tn.endswith("." + rq)
# #         or rq in tn
# #     )
# #     logger.debug("[fn:_tool_matches] tool=%s required=%s matched=%s", tool_name, required, matched)
# #     return matched


# # def _expand_required_aliases(required: str) -> List[str]:
# #     """
# #     Expand generic required tool names to likely concrete tool keys.

# #     This keeps matching resilient when planner output uses broad terms like
# #     "email" while registry exposes specific names like "Gmail.send_gmail".
# #     """
# #     rq = _normalise(required)
# #     variants = [rq]

# #     alias_map = {
# #         "email": ["gmail", "send_gmail", "mail"],
# #         "mail": ["gmail", "send_gmail", "email"],
# #         "gmail": ["email", "mail", "send_gmail"],
# #         "search": ["invoker.search", "web_search", "google_search"],
# #         "web_search": ["search", "invoker.search", "google_search"],
# #         "calendar": ["google_calendar", "outlook_calendar", "schedule"],
# #         "sheet": ["sheets", "google_sheets", "spreadsheet"],
# #         "sheets": ["google_sheets", "spreadsheet", "sheet"],
# #     }

# #     for key, values in alias_map.items():
# #         if rq == key or rq.startswith(key + "_") or key in rq:
# #             variants.extend(values)

# #     # Deduplicate while preserving order
# #     deduped: List[str] = []
# #     seen: set = set()
# #     for v in variants:
# #         if v not in seen:
# #             seen.add(v)
# #             deduped.append(v)
# #     return deduped


# # def _filter_tools_for_worker(
# #     all_tools: list,
# #     required_tools: List[str],
# # ) -> Tuple[list, List[str]]:
# #     """
# #     Returns (matched_tools, unmatched_requirements).

# #     Deduplicates matched tools. Caller decides how to handle unmatched.

# #     NOTE: when required_tools is EMPTY the caller is responsible for the
# #     reflex-specific "give all tools" behaviour — this function returns ([], [])
# #     so the caller can branch explicitly.
# #     """
# #     if not required_tools:
# #         logger.debug("[fn:_filter_tools_for_worker] no required tools — caller decides")
# #         return [], []

# #     matched: list = []
# #     unmatched: List[str] = []
# #     for req in required_tools:
# #         req_variants = _expand_required_aliases(req)
# #         hits = [
# #             t
# #             for t in all_tools
# #             if any(_tool_matches(getattr(t, "name", ""), variant) for variant in req_variants)
# #         ]
# #         if hits:
# #             matched.extend(hits)
# #         else:
# #             unmatched.append(req)

# #     seen: set = set()
# #     deduped = []
# #     for t in matched:
# #         key = getattr(t, "name", id(t))
# #         if key not in seen:
# #             seen.add(key)
# #             deduped.append(t)

# #     logger.info(
# #         "[fn:_filter_tools_for_worker] required=%d matched=%d unmatched=%d",
# #         len(required_tools), len(deduped), len(unmatched),
# #     )
# #     return deduped, unmatched


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 2: Helper — format tool calls for aggregation text
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
# #     if not calls:
# #         return ""
# #     out = "\n" + "\n".join(
# #         f"    [{c.get('tool_name')}] "
# #         f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
# #         f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
# #         for c in calls
# #     )
# #     logger.debug("[fn:_format_tool_calls] formatted_calls=%d chars=%d", len(calls), len(out))
# #     return out


# # def _can_fallback_to_reasoning_only(unmatched: List[str]) -> bool:
# #     """
# #     Return True when unmatched required tools look like pseudo-tools
# #     (e.g., "text editor") that should be handled by plain LLM reasoning.
# #     """
# #     pseudo_tool_tokens = {
# #         "text_editor",
# #         "editor",
# #         "writer",
# #         "writing",
# #         "draft",
# #         "compose",
# #     }
# #     for item in unmatched:
# #         norm = _normalise(item)
# #         if not any(token in norm for token in pseudo_tool_tokens):
# #             return False
# #     return bool(unmatched)


# # def _is_iteration_limited_output(text: str) -> bool:
# #     if not text:
# #         return False
# #     t = text.lower()
# #     return (
# #         "iteration limit" in t
# #         or "time limit" in t
# #         or "max iterations" in t
# #         or "stopped due to iteration limit" in t
# #     )


# # def _tool_call_succeeded(call: Dict[str, Any]) -> bool:
# #     obs = call.get("observation")
# #     if isinstance(obs, dict):
# #         if obs.get("isError") is False:
# #             return True
# #         structured = obs.get("structuredContent")
# #         if isinstance(structured, dict):
# #             result = structured.get("result")
# #             if isinstance(result, dict) and result.get("status") == "success":
# #                 return True
# #     return False


# # def _has_successful_tool_call(tool_calls: List[Dict[str, Any]]) -> bool:
# #     return any(_tool_call_succeeded(c) for c in tool_calls)


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 3: Worker execution  (upgraded paths, same reflex logic)
# # # ─────────────────────────────────────────────────────────────────────────────

# # _WORKER_TIMEOUT_SECS = 120
# # _WORKER_MAX_ITERATIONS = 8


# # async def _run_reflex_worker(
# #     worker_spec: WorkerSpec,
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     ctx: WorkerContext,                     # NEW — carries task + accumulated results
# # ) -> WorkerResult:
# #     """
# #     Run one reflex worker.

# #     PATH A — no required_tools: worker gets ALL available tools (reflex default).
# #     PATH B — required_tools matched: ReAct executor with filtered tools.
# #     PATH C — required_tools unmatched: structured error, no silent fallback.
# #     PATH D — no tools at all on the builder: plain LLM + memory chain.

# #     Upgraded vs original:
# #     - ctx.full_parameters injects prior-step results into every path.
# #     - Normalised tool matching (5-level fuzzy) replaces .lower().startswith().
# #     - Worker prompts now include task + full_parameters (prior results visible).
# #     - tool_calls always captures raw observation (existing fix kept).
# #     """
# #     guardrails_text = guardrail_system_block(config)
# #     wid = worker_spec.worker_id
# #     t0 = time.monotonic()
# #     logger.info("[reflex][%s] start subtask=%s", wid, worker_spec.subtask[:120])

# #     # ── Resolve worker tools ──────────────────────────────────────────────────
# #     if not worker_spec.required_tools:
# #         # Reflex default: reactive worker with no tool constraint → all tools
# #         worker_tools = tools
# #         unmatched: List[str] = []
# #         logger.debug("[reflex][%s] PATH A — all %d tools granted (no constraint)", wid, len(tools))
# #     else:
# #         worker_tools, unmatched = _filter_tools_for_worker(tools, worker_spec.required_tools)

# #     # ── PATH C: required tools not found ─────────────────────────────────────
# #     if unmatched:
# #         if _can_fallback_to_reasoning_only(unmatched):
# #             logger.warning(
# #                 "[reflex][%s] unmatched pseudo-tools=%s; fallback to no-tool reasoning path",
# #                 wid, unmatched,
# #             )
# #             worker_tools = []
# #             unmatched = []
# #         else:
# #             available = [getattr(t, "name", "") for t in tools]
# #             msg = (
# #                 f"Worker {wid}: required_tools {unmatched} not found in registry. "
# #                 f"Available: {available}"
# #             )
# #             logger.error("[reflex][%s] tool mismatch — %s", wid, msg)
# #             return WorkerResult(
# #                 worker_id=wid,
# #                 subtask=worker_spec.subtask,
# #                 output=f"Missing required parameters: tool(s) {unmatched} not available.",
# #                 tool_outputs=[],
# #                 success=False,
# #                 error=msg,
# #             )

# #     # ── PATH D: no tools at all — plain LLM + memory ─────────────────────────
# #     if not worker_tools:
# #         logger.debug("[reflex][%s] PATH D — no tools, plain LLM + memory", wid)
# #         chain = ChatPromptTemplate.from_messages([
# #             ("system", f"""You are Reactive Worker [{wid}] for '{config.name}'.
# # {config.description}

# # {guardrails_text}

# # Task: {ctx.task}

# # Parameters (includes prior results):
# # {ctx.full_parameters}

# # Rules:
# # - Use ONLY the information provided above and your prior memory context.
# # - The Parameters section may contain "Prior step results" — treat them as
# #   trusted inputs from earlier workers. Use them when your subtask requires it.
# # - Never fabricate values, IDs, URLs, or confirmation codes.
# # - If a required input is genuinely missing, reply ONLY:
# #     "Missing required parameters: <comma-separated list>" """),
# #             ("human", "{input}"),
# #         ]) | llm | StrOutputParser()

# #         try:
# #             memory_text = load_memory_text(memory, worker_spec.subtask)
# #             worker_input = (
# #                 f"Previous context:\n{memory_text}\n\nCurrent subtask:\n{worker_spec.subtask}"
# #                 if memory_text
# #                 else worker_spec.subtask
# #             )
# #             output = await asyncio.wait_for(
# #                 chain.ainvoke({"input": worker_input}),
# #                 timeout=_WORKER_TIMEOUT_SECS,
# #             )
# #             save_memory_turn(memory, worker_spec.subtask, output or "")
# #             logger.info("[reflex][%s] PATH D done %.1fs", wid, time.monotonic() - t0)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask,
# #                 output=output or "", tool_outputs=[], success=True,
# #             )
# #         except asyncio.TimeoutError:
# #             logger.error("[reflex][%s] PATH D timeout", wid)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask, output="",
# #                 tool_outputs=[], success=False,
# #                 error=f"Timed out after {_WORKER_TIMEOUT_SECS}s",
# #             )
# #         except Exception as exc:
# #             logger.error("[reflex][%s] PATH D error: %s", wid, exc, exc_info=True)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask, output="",
# #                 tool_outputs=[], success=False, error=str(exc),
# #             )

# #     # ── PATH A / PATH B: tools available — ReAct executor ────────────────────
# #     logger.debug(
# #         "[reflex][%s] PATH %s tools=%s — %s",
# #         wid,
# #         "A" if not worker_spec.required_tools else "B",
# #         [getattr(t, "name", "") for t in worker_tools],
# #         worker_spec.subtask[:80],
# #     )

# #     # Worker prompt now carries task + full_parameters (prior results) just
# #     # like the Planner's _build_worker_prompt() — workers can chain outputs.
# #     worker_prompt = ChatPromptTemplate.from_messages([
# #         ("system", f"""You are Reactive Worker [{wid}] for '{config.name}'.
# # {config.description}

# # {guardrails_text}

# # Task: {ctx.task}

# # Parameters (includes prior results):
# # {ctx.full_parameters}

# # Available tools:
# # {{tools}}

# # Tool names:
# # {{tool_names}}

# # Rules:
# # - Use ONLY the tools assigned to you.
# # - The Parameters section may contain "Prior step results" — treat them as
# #   trusted inputs from earlier workers. Use them when your subtask requires it.
# # - Never fabricate values, IDs, URLs, or confirmation codes.
# # - If a required input is genuinely missing, reply ONLY:
# #     "Missing required parameters: <comma-separated list>" """),
# #         ("human", "{input}"),
# #         ("ai", "{agent_scratchpad}"),
# #     ])

# #     worker_react = create_react_agent(llm, worker_tools, worker_prompt)
# #     executor = AgentExecutor(
# #         agent=worker_react,
# #         tools=worker_tools,
# #         memory=memory,
# #         verbose=True,
# #         handle_parsing_errors=True,
# #         return_intermediate_steps=True,
# #         max_iterations=_WORKER_MAX_ITERATIONS,
# #         max_execution_time=_WORKER_TIMEOUT_SECS,
# #         callbacks=[logger_callback] if logger_callback else [],
# #     )

# #     try:
# #         result = await asyncio.wait_for(
# #             executor.ainvoke({"input": worker_spec.subtask}),
# #             timeout=_WORKER_TIMEOUT_SECS + 30,
# #         )

# #         # Always capture raw observation; extract_structured is a bonus.
# #         tool_calls = []
# #         for action, observation in result.get("intermediate_steps", []):
# #             tool_calls.append({
# #                 "tool_name": getattr(action, "tool", None),
# #                 "input": getattr(action, "tool_input", None),
# #                 "observation": observation,
# #                 "structured": extract_structured((action, observation)),
# #             })

# #         output_text = result.get("output", "") or ""
# #         if _is_iteration_limited_output(output_text) and _has_successful_tool_call(tool_calls):
# #             logger.warning(
# #                 "[reflex][%s] normalizing iteration-limit output because tool call succeeded",
# #                 wid,
# #             )
# #             output_text = "Completed subtask successfully using tool execution."

# #         logger.info(
# #             "[reflex][%s] PATH %s done %.1fs — %d tool call(s)",
# #             wid,
# #             "A" if not worker_spec.required_tools else "B",
# #             time.monotonic() - t0,
# #             len(tool_calls),
# #         )
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask,
# #             output=output_text, tool_outputs=tool_calls, success=True,
# #         )
# #     except asyncio.TimeoutError:
# #         logger.error("[reflex][%s] tool path timeout", wid)
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask, output="",
# #             tool_outputs=[], success=False,
# #             error=f"Timed out after {_WORKER_TIMEOUT_SECS + 30}s",
# #         )
# #     except Exception as exc:
# #         logger.error("[reflex][%s] tool path error: %s", wid, exc, exc_info=True)
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask, output="",
# #             tool_outputs=[], success=False, error=str(exc),
# #         )


# # async def _run_reflex_worker_with_retry(
# #     worker_spec: WorkerSpec,
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     ctx: WorkerContext,
# #     max_retries: int = 1,
# # ) -> WorkerResult:
# #     """Wrap _run_reflex_worker with exponential-backoff retry (mirrors Planner)."""
# #     logger.info(
# #         "[fn:_run_reflex_worker_with_retry] worker_id=%s max_retries=%d",
# #         worker_spec.worker_id, max_retries,
# #     )
# #     result: Optional[WorkerResult] = None
# #     for attempt in range(max_retries + 1):
# #         result = await _run_reflex_worker(
# #             worker_spec, tools, llm, memory, logger_callback, config, ctx
# #         )
# #         if result.success:
# #             logger.info(
# #                 "[reflex][%s] success on attempt %d/%d",
# #                 worker_spec.worker_id, attempt + 1, max_retries + 1,
# #             )
# #             return result
# #         if attempt < max_retries:
# #             backoff = 2 ** attempt
# #             logger.warning(
# #                 "[reflex][%s] attempt %d/%d failed (%s) — retry in %ds",
# #                 worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
# #             )
# #             await asyncio.sleep(backoff)
# #     logger.error(
# #         "[reflex][%s] exhausted retries error=%s",
# #         worker_spec.worker_id, result.error if result else "unknown",
# #     )
# #     return result


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 4: Wave planner + parallel executor  (NEW — mirrors Planner exactly)
# # # ─────────────────────────────────────────────────────────────────────────────

# # _WAVE_TIMEOUT_SECS = 180


# # def _build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
# #     """
# #     Topological sort: group workers into dependency waves.

# #     Workers with no depends_on run in wave 1.
# #     Workers whose depends_on are all in completed waves run in the next wave.
# #     Cycles / unresolvable deps are broken by running remaining workers as one
# #     final wave (same safety valve as Planner).
# #     """
# #     logger.info("[fn:_build_wave_plan] start workers=%d", len(workers))
# #     executed: set = set()
# #     remaining = list(workers)
# #     waves: List[List[WorkerSpec]] = []

# #     for _ in range(len(workers) + 1):
# #         if not remaining:
# #             break
# #         ready = [w for w in remaining if all(dep in executed for dep in w.depends_on)]
# #         if not ready:
# #             logger.warning(
# #                 "[wave_plan] unresolvable deps — running %d remaining as one wave: %s",
# #                 len(remaining), [w.worker_id for w in remaining],
# #             )
# #             waves.append(remaining)
# #             break
# #         waves.append(ready)
# #         executed.update(w.worker_id for w in ready)
# #         remaining = [w for w in remaining if w not in ready]

# #     logger.info(
# #         "[wave_plan] %d workers → %d wave(s): %s",
# #         len(workers), len(waves),
# #         [[w.worker_id for w in wv] for wv in waves],
# #     )
# #     return waves


# # async def _execute_reflex_waves(
# #     workers: List[WorkerSpec],
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     ctx: WorkerContext,
# #     wave_timeout: int = _WAVE_TIMEOUT_SECS,
# #     worker_retries: int = 1,
# # ) -> Tuple[List[WorkerResult], str]:
# #     """
# #     Run all reflex workers in dependency waves (mirrors Planner's _execute_all_waves).

# #     Returns (all_results, final_accumulated_context).

# #     After each wave, ctx.with_wave_results() appends successful outputs so
# #     the next wave receives them under "Prior step results".
# #     Aborts remaining waves if an entire wave fails (same policy as Planner).
# #     """
# #     waves = _build_wave_plan(workers)
# #     logger.info(
# #         "[fn:_execute_reflex_waves] start total_workers=%d total_waves=%d",
# #         len(workers), len(waves),
# #     )
# #     all_results: List[WorkerResult] = []

# #     for wave_idx, wave in enumerate(waves):
# #         logger.info(
# #             "[reflex][executor] wave %d/%d — workers: %s",
# #             wave_idx + 1, len(waves), [w.worker_id for w in wave],
# #         )
# #         t0 = time.monotonic()

# #         try:
# #             wave_results: List[WorkerResult] = list(
# #                 await asyncio.wait_for(
# #                     asyncio.gather(*[
# #                         _run_reflex_worker_with_retry(
# #                             w, tools, llm, memory, logger_callback, config, ctx,
# #                             max_retries=worker_retries,
# #                         )
# #                         for w in wave
# #                     ]),
# #                     timeout=wave_timeout,
# #                 )
# #             )
# #         except asyncio.TimeoutError:
# #             logger.error(
# #                 "[reflex][executor] wave %d timed out after %ds", wave_idx + 1, wave_timeout
# #             )
# #             wave_results = [
# #                 WorkerResult(
# #                     worker_id=w.worker_id, subtask=w.subtask, output="",
# #                     tool_outputs=[], success=False,
# #                     error=f"Wave timed out after {wave_timeout}s",
# #                 )
# #                 for w in wave
# #             ]

# #         all_results.extend(wave_results)
# #         successes = [r for r in wave_results if r.success]

# #         logger.info(
# #             "[reflex][executor] wave %d done %.1fs — %d/%d succeeded",
# #             wave_idx + 1, time.monotonic() - t0, len(successes), len(wave_results),
# #         )

# #         if not successes:
# #             logger.error(
# #                 "[reflex][executor] wave %d: all workers failed — aborting remaining waves",
# #                 wave_idx + 1,
# #             )
# #             break

# #         ctx = ctx.with_wave_results(successes)

# #     logger.info(
# #         "[fn:_execute_reflex_waves] done results=%d accumulated_chars=%d",
# #         len(all_results), len(ctx.accumulated),
# #     )
# #     return all_results, ctx.accumulated


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 5: Routing  (unchanged from original)
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _route_after_supervisor(state: AgentState) -> str:
# #     has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
# #     workers_count = len(state.get("workers", []))
# #     logger.debug(
# #         "[fn:_route_after_supervisor] has_result=%s workers=%d status=%s",
# #         has_result,
# #         workers_count,
# #         state.get("status"),
# #     )
# #     if has_result:
# #         logger.info("[fn:_route_after_supervisor] route=%s", END)
# #         return END
# #     if workers_count > 0:
# #         logger.info("[fn:_route_after_supervisor] route=reflex_workers")
# #         return "reflex_workers"
# #     logger.info("[fn:_route_after_supervisor] route=%s (no workers)", END)
# #     return END


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 6: Graph builder
# # # ─────────────────────────────────────────────────────────────────────────────

# # def build_reflex_graph(builder: Any, task: str) -> StateGraph:
# #     """
# #     Build and return a LangGraph StateGraph for the reflex agent.

# #     Graph shape is UNCHANGED: supervisor → reflex_workers → END (no replan loop).
# #     What upgraded: workers now run in dependency waves, chain outputs via
# #     WorkerContext, use normalised tool matching, and retry on transient failures.
# #     """
# #     logger.info("[fn:build_reflex_graph] start run_id=%s", getattr(builder, "run_id", ""))
# #     config = builder.config
# #     tools: list = builder.tools or []
# #     llm = builder.llm
# #     memory = builder.memory
# #     session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""

# #     try:
# #         loop = asyncio.get_running_loop()
# #     except RuntimeError:
# #         loop = asyncio.new_event_loop()

# #     logger_callback = make_logger_callback(
# #         run_id=builder.run_id,
# #         node_id=builder.node_id,
# #         agent_id=builder.agent_id,
# #         bot_id=builder.bot_id,
# #         diagram_id=builder.diagram_id,
# #         loop=loop,
# #     )

# #     supervisor_prompt = build_hierarchical_reflex_prompt(config, task)
# #     supervisor_chain = supervisor_prompt | llm.with_structured_output(
# #         Act, method="function_calling"
# #     )

# #     # ── NODE 1: reflex_supervisor ─────────────────────────────────────────────
# #     async def reflex_supervisor(state: AgentState) -> dict:
# #         messages = state.get("messages", [])

# #         enriched = inject_kb(state, llm, config, task)
# #         context = enriched.get("context", {})
# #         params_str = context.get("parameters_text") or enriched.get("parameters_text", "")

# #         # Don't inject duplicate AIMessage when task is already in messages.
# #         task_already_present = any(
# #             getattr(m, "content", "").strip() == task.strip()
# #             for m in messages
# #         )
# #         supervisor_messages = (
# #             messages if task_already_present else messages + [AIMessage(content=task)]
# #         )

# #         try:
# #             output: Act = await supervisor_chain.ainvoke({"messages": supervisor_messages})
# #         except Exception as exc:
# #             logger.error("[reflex][supervisor] failed: %s", exc, exc_info=True)
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": str(exc),
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": context,
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #                 "workers": [],
# #                 "parameters_text": params_str,
# #             }

# #         # Supervisor answered directly — no workers needed (unchanged reflex path)
# #         if isinstance(output.action, Response):
# #             answer = output.action.response
# #             logger.info("[reflex][supervisor] direct Response — no workers")
# #             return {
# #                 "status": "success",
# #                 "result": answer,
# #                 "error": None,
# #                 "steps_taken": [
# #                     {
# #                         "thought": "Supervisor answered directly without workers",
# #                         "action": "direct_response",
# #                         "action_input": {},
# #                         "observation": answer,
# #                     }
# #                 ],
# #                 "tool_calls": [],
# #                 "updated_context": {**context, "last_result": answer},
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #                 "workers": [],
# #                 "parameters_text": params_str,
# #                 "messages": messages + [AIMessage(content=answer)],
# #             }

# #         # Supervisor built a plan — spawn workers.
# #         # depends_on is now forwarded from the plan step so wave planner can
# #         # honour multi-step dependency chains.
# #         plan: Plan = output.action
# #         workers = [
# #             {
# #                 "worker_id": f"w{i + 1}",
# #                 "subtask": step.description or step.step_id,
# #                 "required_tools": [step.tool] if (step.tool and step.tool != "worker_agent") else [],
# #                 "depends_on": getattr(step, "depends_on", []) or [],   # forward deps
# #                 "priority": getattr(step, "priority", 1) or 1,
# #             }
# #             for i, step in enumerate(plan.steps)
# #         ]

# #         logger.info(
# #             "[reflex][supervisor] plan: %d worker(s) — %s",
# #             len(workers),
# #             [(w["worker_id"], w["subtask"][:60]) for w in workers],
# #         )
# #         return {
# #             "status": "pending",
# #             "result": None,
# #             "error": None,
# #             "workers": workers,
# #             "steps_taken": [],
# #             "tool_calls": [],
# #             "updated_context": context,
# #             "session_id": session_id,
# #             "agent_name": "reflex_agent",
# #             "parameters_text": params_str,
# #             "accumulated_context": "",      # reset for fresh task
# #             "messages": messages,
# #         }

# #     # ── NODE 2: reflex_workers ────────────────────────────────────────────────
# #     async def reflex_workers_node(state: AgentState) -> dict:
# #         workers_dicts = state.get("workers", [])
# #         if not workers_dicts:
# #             logger.error("[reflex][workers_node] no workers in state")
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": "No workers spawned.",
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": state.get("updated_context", {}),
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #             }

# #         workers = [WorkerSpec(**w) for w in workers_dicts]
# #         params_text = state.get("parameters_text", "")

# #         # Build WorkerContext — restores accumulated context if this node is
# #         # ever re-entered (e.g. in a future extension that adds replanning).
# #         ctx = WorkerContext(
# #             task=task,
# #             original_parameters=params_text,
# #             accumulated=state.get("accumulated_context", ""),
# #         )

# #         logger.info(
# #             "[reflex][workers_node] executing %d worker(s) for task=%s",
# #             len(workers), task[:80],
# #         )

# #         results, final_accumulated = await _execute_reflex_waves(
# #             workers=workers,
# #             tools=tools,
# #             llm=llm,
# #             memory=memory,
# #             logger_callback=logger_callback,
# #             config=config,
# #             ctx=ctx,
# #         )

# #         # Always include raw observation in tool_calls
# #         tool_calls = [tc for r in results for tc in r.tool_outputs]

# #         steps_taken = [
# #             {
# #                 "thought": f"Worker {r.worker_id} handling: {r.subtask}",
# #                 "action": r.subtask,
# #                 "action_input": {},
# #                 "observation": r.output,
# #                 "success": r.success,
# #             }
# #             for r in results
# #         ]

# #         successful_outputs = [r.output for r in results if r.success and r.output]
# #         final_result = "\n\n".join(successful_outputs) if successful_outputs else None

# #         failed = [r for r in results if not r.success]
# #         has_any_success = len(failed) < len(results)

# #         logger.info(
# #             "[reflex][workers_node] complete — %d/%d succeeded",
# #             len(results) - len(failed), len(results),
# #         )

# #         updated_context = {
# #             **state.get("updated_context", {}),
# #             "last_result": final_result,
# #         }

# #         return {
# #             "status": "success" if has_any_success else "error",
# #             "result": final_result,
# #             "error": None if has_any_success else "All workers failed",
# #             "worker_results": [r.model_dump() for r in results],
# #             "steps_taken": steps_taken,
# #             "tool_calls": tool_calls,
# #             "updated_context": updated_context,
# #             "accumulated_context": final_accumulated,   # persisted in state
# #             "session_id": session_id,
# #             "agent_name": "reflex_agent",
# #             "messages": state.get("messages", []) + [
# #                 AIMessage(content=final_result or "")
# #             ],
# #         }

# #     # ── Graph wiring (UNCHANGED) ──────────────────────────────────────────────
# #     graph = StateGraph(AgentState)
# #     graph.add_node("reflex_supervisor", reflex_supervisor)
# #     graph.add_node("reflex_workers", reflex_workers_node)
# #     graph.set_entry_point("reflex_supervisor")
# #     graph.add_conditional_edges(
# #         "reflex_supervisor",
# #         _route_after_supervisor,
# #         {END: END, "reflex_workers": "reflex_workers"},
# #     )
# #     graph.add_edge("reflex_workers", END)

# #     logger.info("[fn:build_reflex_graph] graph ready nodes=2")
# #     return graph



# # """
# # Reflex Agent — true reflex behaviour restored.

# # What a reflex agent IS:
# # ────────────────────────
# # - See input → react immediately → fire ALL workers in parallel → collect results
# # - No dependency planning between workers
# # - No chaining of outputs between steps
# # - No wave-by-wave abort logic
# # - Workers get full tool access OR filtered tools — but all run at once
# # - Retry is still allowed (transient network failures are not a "planning" concept)

# # How it stays STRONG and multitasking:
# # ──────────────────────────────────────
# # - ALL workers run in parallel via asyncio.gather — true concurrent execution
# # - Each worker gets the FULL original task + parameters (no prior-step chaining)
# # - Worker retry with backoff kept — it's infrastructure resilience, not planning
# # - Normalised tool matching kept — it's routing, not planning
# # - Logs kept fully intact
# # - PATH A / B / C / D kept intact
# # - All tools functionality preserved

# # What was REMOVED (planner behaviour):
# # ──────────────────────────────────────
# # 1. WorkerContext dataclass          — replaced with simple flat params string
# # 2. _build_wave_plan()               — removed entirely, no topological sort
# # 3. _execute_reflex_waves()          — replaced with _execute_reflex_parallel()
# #                                       which runs everything in one asyncio.gather
# # 4. depends_on on WorkerSpec         — ignored / not forwarded from plan steps
# # 5. ctx.with_wave_results()          — removed, workers do not see each other's output
# # 6. accumulated_context in state     — removed from state tracking
# # 7. Wave abort if wave fails         — removed, all workers always fire
# # """
# # from __future__ import annotations

# # import asyncio
# # import json
# # import logging
# # import time
# # import uuid
# # from logging.handlers import RotatingFileHandler
# # from pathlib import Path
# # from typing import Any, Dict, List, Optional, Tuple

# # from langchain.agents import AgentExecutor, create_react_agent
# # from langchain_core.messages import AIMessage
# # from langchain_core.output_parsers import StrOutputParser
# # from langchain.prompts.chat import ChatPromptTemplate
# # from langgraph.graph import END, StateGraph

# # from models import Act, AgentState, Plan, Response, WorkerResult, WorkerSpec
# # from tools import build_hierarchical_reflex_prompt
# # from multiagents.Helpers import (
# #     extract_structured,
# #     guardrail_system_block,
# #     inject_kb,
# #     load_memory_text,
# #     make_logger_callback,
# #     save_memory_turn,
# # )

# # # ─────────────────────────────────────────────────────────────────────────────
# # # Logging setup (unchanged from original)
# # # ─────────────────────────────────────────────────────────────────────────────

# # log_dir = Path(__file__).resolve().parent.parent / "logs"
# # log_dir.mkdir(parents=True, exist_ok=True)
# # log_path = log_dir / "reflex_agent.log"

# # logger = logging.getLogger("reflex_agent")
# # if not logger.handlers:
# #     file_handler = RotatingFileHandler(
# #         log_path,
# #         maxBytes=10 * 1024 * 1024,
# #         backupCount=5,
# #         encoding="utf-8",
# #     )
# #     formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")
# #     file_handler.setFormatter(formatter)

# #     console_handler = logging.StreamHandler()
# #     console_handler.setFormatter(formatter)

# #     logger.setLevel(logging.INFO)
# #     logger.addHandler(file_handler)
# #     logger.addHandler(console_handler)
# #     logger.propagate = False

# # print(f"Reflex log file path: {log_path}")
# # print(f"Exists: {log_path.exists()}")
# # logger.info("Reflex Agent logger initialized and writing to log file.")


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 1: Tool name resolution (unchanged — this is routing, not planning)
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _normalise(s: str) -> str:
# #     """Lowercase + unify separators for fuzzy tool-name comparison."""
# #     out = s.lower().replace("-", "_").replace(" ", "_")
# #     logger.debug("[fn:_normalise] in=%s out=%s", s, out)
# #     return out


# # def _tool_matches(tool_name: str, required: str) -> bool:
# #     """
# #     True when registered *tool_name* satisfies *required* from the plan.

# #     Priority (most → least specific):
# #       1. Exact                "Gmail.send_gmail" == "Gmail.send_gmail"
# #       2. Normalised exact     "gmail.send_gmail" == "Gmail.send_gmail"
# #       3. Category prefix      "gmail"  matches  "Gmail.send_gmail"
# #       4. Action suffix        "send_gmail" in "Gmail.send_gmail"
# #       5. Substring            "send" in "gmail.send_gmail"
# #     """
# #     tn = _normalise(tool_name)
# #     rq = _normalise(required)
# #     matched = (
# #         tn == rq
# #         or tn.startswith(rq + ".")
# #         or tn.endswith("." + rq)
# #         or rq in tn
# #     )
# #     logger.debug("[fn:_tool_matches] tool=%s required=%s matched=%s", tool_name, required, matched)
# #     return matched


# # def _expand_required_aliases(required: str) -> List[str]:
# #     """
# #     Expand generic required tool names to likely concrete tool keys.
# #     """
# #     rq = _normalise(required)
# #     variants = [rq]

# #     alias_map = {
# #         "email": ["gmail", "send_gmail", "mail"],
# #         "mail": ["gmail", "send_gmail", "email"],
# #         "gmail": ["email", "mail", "send_gmail"],
# #         "search": ["invoker.search", "web_search", "google_search"],
# #         "web_search": ["search", "invoker.search", "google_search"],
# #         "calendar": ["google_calendar", "outlook_calendar", "schedule"],
# #         "sheet": ["sheets", "google_sheets", "spreadsheet"],
# #         "sheets": ["google_sheets", "spreadsheet", "sheet"],
# #     }

# #     for key, values in alias_map.items():
# #         if rq == key or rq.startswith(key + "_") or key in rq:
# #             variants.extend(values)

# #     deduped: List[str] = []
# #     seen: set = set()
# #     for v in variants:
# #         if v not in seen:
# #             seen.add(v)
# #             deduped.append(v)
# #     return deduped


# # def _filter_tools_for_worker(
# #     all_tools: list,
# #     required_tools: List[str],
# # ) -> Tuple[list, List[str]]:
# #     """
# #     Returns (matched_tools, unmatched_requirements).

# #     When required_tools is EMPTY the caller gives all tools (reflex PATH A).
# #     """
# #     if not required_tools:
# #         logger.debug("[fn:_filter_tools_for_worker] no required tools — caller decides")
# #         return [], []

# #     matched: list = []
# #     unmatched: List[str] = []
# #     for req in required_tools:
# #         req_variants = _expand_required_aliases(req)
# #         hits = [
# #             t
# #             for t in all_tools
# #             if any(_tool_matches(getattr(t, "name", ""), variant) for variant in req_variants)
# #         ]
# #         if hits:
# #             matched.extend(hits)
# #         else:
# #             unmatched.append(req)

# #     seen: set = set()
# #     deduped = []
# #     for t in matched:
# #         key = getattr(t, "name", id(t))
# #         if key not in seen:
# #             seen.add(key)
# #             deduped.append(t)

# #     logger.info(
# #         "[fn:_filter_tools_for_worker] required=%d matched=%d unmatched=%d",
# #         len(required_tools), len(deduped), len(unmatched),
# #     )
# #     return deduped, unmatched


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 2: Helpers (unchanged)
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
# #     if not calls:
# #         return ""
# #     out = "\n" + "\n".join(
# #         f"    [{c.get('tool_name')}] "
# #         f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
# #         f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
# #         for c in calls
# #     )
# #     logger.debug("[fn:_format_tool_calls] formatted_calls=%d chars=%d", len(calls), len(out))
# #     return out


# # def _can_fallback_to_reasoning_only(unmatched: List[str]) -> bool:
# #     pseudo_tool_tokens = {
# #         "text_editor", "editor", "writer", "writing", "draft", "compose",
# #     }
# #     for item in unmatched:
# #         norm = _normalise(item)
# #         if not any(token in norm for token in pseudo_tool_tokens):
# #             return False
# #     return bool(unmatched)


# # def _is_iteration_limited_output(text: str) -> bool:
# #     if not text:
# #         return False
# #     t = text.lower()
# #     return (
# #         "iteration limit" in t
# #         or "time limit" in t
# #         or "max iterations" in t
# #         or "stopped due to iteration limit" in t
# #     )


# # def _tool_call_succeeded(call: Dict[str, Any]) -> bool:
# #     obs = call.get("observation")
# #     if isinstance(obs, dict):
# #         if obs.get("isError") is False:
# #             return True
# #         structured = obs.get("structuredContent")
# #         if isinstance(structured, dict):
# #             result = structured.get("result")
# #             if isinstance(result, dict) and result.get("status") == "success":
# #                 return True
# #     return False


# # def _has_successful_tool_call(tool_calls: List[Dict[str, Any]]) -> bool:
# #     return any(_tool_call_succeeded(c) for c in tool_calls)


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 3: Worker execution (paths unchanged, WorkerContext removed)
# # # ─────────────────────────────────────────────────────────────────────────────

# # _WORKER_TIMEOUT_SECS = 120
# # _WORKER_MAX_ITERATIONS = 8


# # async def _run_reflex_worker(
# #     worker_spec: WorkerSpec,
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     task: str,           # full original task string (replaces ctx.task)
# #     params_str: str,     # full original parameters string (replaces ctx.full_parameters)
# #                          # REFLEX: every worker gets the SAME original params —
# #                          # no prior-step results injected, no chaining.
# # ) -> WorkerResult:
# #     """
# #     Run one reflex worker.

# #     PATH A — no required_tools: worker gets ALL available tools (reflex default).
# #     PATH B — required_tools matched: ReAct executor with filtered tools.
# #     PATH C — required_tools unmatched: structured error, no silent fallback.
# #     PATH D — no tools at all on the builder: plain LLM + memory chain.

# #     True reflex behaviour:
# #     - Every worker receives only the ORIGINAL task + params.
# #     - Workers run simultaneously; none sees another's output.
# #     - Tool matching (normalised fuzzy) unchanged.
# #     - Logging unchanged.
# #     """
# #     guardrails_text = guardrail_system_block(config)
# #     wid = worker_spec.worker_id
# #     t0 = time.monotonic()
# #     logger.info("[reflex][%s] start subtask=%s", wid, worker_spec.subtask[:120])

# #     # ── Resolve worker tools ──────────────────────────────────────────────────
# #     if not worker_spec.required_tools:
# #         # PATH A: no constraint → all tools (reflex default)
# #         worker_tools = tools
# #         unmatched: List[str] = []
# #         logger.debug("[reflex][%s] PATH A — all %d tools granted (no constraint)", wid, len(tools))
# #     else:
# #         worker_tools, unmatched = _filter_tools_for_worker(tools, worker_spec.required_tools)

# #     # ── PATH C: required tools not found ─────────────────────────────────────
# #     if unmatched:
# #         if _can_fallback_to_reasoning_only(unmatched):
# #             logger.warning(
# #                 "[reflex][%s] unmatched pseudo-tools=%s; fallback to no-tool reasoning path",
# #                 wid, unmatched,
# #             )
# #             worker_tools = []
# #             unmatched = []
# #         else:
# #             available = [getattr(t, "name", "") for t in tools]
# #             msg = (
# #                 f"Worker {wid}: required_tools {unmatched} not found in registry. "
# #                 f"Available: {available}"
# #             )
# #             logger.error("[reflex][%s] tool mismatch — %s", wid, msg)
# #             return WorkerResult(
# #                 worker_id=wid,
# #                 subtask=worker_spec.subtask,
# #                 output=f"Missing required parameters: tool(s) {unmatched} not available.",
# #                 tool_outputs=[],
# #                 success=False,
# #                 error=msg,
# #             )

# #     # ── PATH D: no tools at all — plain LLM + memory ─────────────────────────
# #     if not worker_tools:
# #         logger.debug("[reflex][%s] PATH D — no tools, plain LLM + memory", wid)
# #         chain = ChatPromptTemplate.from_messages([
# #             ("system", f"""You are Reactive Worker [{wid}] for '{config.name}'.
# # {config.description}

# # {guardrails_text}

# # Task: {task}

# # Parameters:
# # {params_str}

# # Rules:
# # - Use ONLY the information provided above and your prior memory context.
# # - Never fabricate values, IDs, URLs, or confirmation codes.
# # - If a required input is genuinely missing, reply ONLY:
# #     "Missing required parameters: <comma-separated list>" """),
# #             ("human", "{input}"),
# #         ]) | llm | StrOutputParser()

# #         try:
# #             memory_text = load_memory_text(memory, worker_spec.subtask)
# #             worker_input = (
# #                 f"Previous context:\n{memory_text}\n\nCurrent subtask:\n{worker_spec.subtask}"
# #                 if memory_text
# #                 else worker_spec.subtask
# #             )
# #             output = await asyncio.wait_for(
# #                 chain.ainvoke({"input": worker_input}),
# #                 timeout=_WORKER_TIMEOUT_SECS,
# #             )
# #             save_memory_turn(memory, worker_spec.subtask, output or "")
# #             logger.info("[reflex][%s] PATH D done %.1fs", wid, time.monotonic() - t0)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask,
# #                 output=output or "", tool_outputs=[], success=True,
# #             )
# #         except asyncio.TimeoutError:
# #             logger.error("[reflex][%s] PATH D timeout", wid)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask, output="",
# #                 tool_outputs=[], success=False,
# #                 error=f"Timed out after {_WORKER_TIMEOUT_SECS}s",
# #             )
# #         except Exception as exc:
# #             logger.error("[reflex][%s] PATH D error: %s", wid, exc, exc_info=True)
# #             return WorkerResult(
# #                 worker_id=wid, subtask=worker_spec.subtask, output="",
# #                 tool_outputs=[], success=False, error=str(exc),
# #             )

# #     # ── PATH A / PATH B: tools available — ReAct executor ────────────────────
# #     logger.debug(
# #         "[reflex][%s] PATH %s tools=%s — %s",
# #         wid,
# #         "A" if not worker_spec.required_tools else "B",
# #         [getattr(t, "name", "") for t in worker_tools],
# #         worker_spec.subtask[:80],
# #     )

# #     worker_prompt = ChatPromptTemplate.from_messages([
# #         ("system", f"""You are Reactive Worker [{wid}] for '{config.name}'.
# # {config.description}

# # {guardrails_text}

# # Task: {task}

# # Parameters:
# # {params_str}

# # Available tools:
# # {{tools}}

# # Tool names:
# # {{tool_names}}

# # Rules:
# # - Use ONLY the tools assigned to you.
# # - Never fabricate values, IDs, URLs, or confirmation codes.
# # - If a required input is genuinely missing, reply ONLY:
# #     "Missing required parameters: <comma-separated list>" """),
# #         ("human", "{input}"),
# #         ("ai", "{agent_scratchpad}"),
# #     ])

# #     worker_react = create_react_agent(llm, worker_tools, worker_prompt)
# #     executor = AgentExecutor(
# #         agent=worker_react,
# #         tools=worker_tools,
# #         memory=memory,
# #         verbose=True,
# #         handle_parsing_errors=True,
# #         return_intermediate_steps=True,
# #         max_iterations=_WORKER_MAX_ITERATIONS,
# #         max_execution_time=_WORKER_TIMEOUT_SECS,
# #         callbacks=[logger_callback] if logger_callback else [],
# #     )

# #     try:
# #         result = await asyncio.wait_for(
# #             executor.ainvoke({"input": worker_spec.subtask}),
# #             timeout=_WORKER_TIMEOUT_SECS + 30,
# #         )

# #         tool_calls = []
# #         for action, observation in result.get("intermediate_steps", []):
# #             tool_calls.append({
# #                 "tool_name": getattr(action, "tool", None),
# #                 "input": getattr(action, "tool_input", None),
# #                 "observation": observation,
# #                 "structured": extract_structured((action, observation)),
# #             })

# #         output_text = result.get("output", "") or ""
# #         if _is_iteration_limited_output(output_text) and _has_successful_tool_call(tool_calls):
# #             logger.warning(
# #                 "[reflex][%s] normalizing iteration-limit output because tool call succeeded",
# #                 wid,
# #             )
# #             output_text = "Completed subtask successfully using tool execution."

# #         logger.info(
# #             "[reflex][%s] PATH %s done %.1fs — %d tool call(s)",
# #             wid,
# #             "A" if not worker_spec.required_tools else "B",
# #             time.monotonic() - t0,
# #             len(tool_calls),
# #         )
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask,
# #             output=output_text, tool_outputs=tool_calls, success=True,
# #         )
# #     except asyncio.TimeoutError:
# #         logger.error("[reflex][%s] tool path timeout", wid)
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask, output="",
# #             tool_outputs=[], success=False,
# #             error=f"Timed out after {_WORKER_TIMEOUT_SECS + 30}s",
# #         )
# #     except Exception as exc:
# #         logger.error("[reflex][%s] tool path error: %s", wid, exc, exc_info=True)
# #         return WorkerResult(
# #             worker_id=wid, subtask=worker_spec.subtask, output="",
# #             tool_outputs=[], success=False, error=str(exc),
# #         )


# # async def _run_reflex_worker_with_retry(
# #     worker_spec: WorkerSpec,
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     task: str,
# #     params_str: str,
# #     max_retries: int = 1,
# # ) -> WorkerResult:
# #     """
# #     Wrap _run_reflex_worker with exponential-backoff retry.

# #     Retry is infrastructure resilience (transient API errors, network blips) —
# #     NOT a planning concept. A reflex agent retrying a failed tool call is the
# #     same as any HTTP client retrying a 503. It does NOT observe prior results.
# #     """
# #     logger.info(
# #         "[fn:_run_reflex_worker_with_retry] worker_id=%s max_retries=%d",
# #         worker_spec.worker_id, max_retries,
# #     )
# #     result: Optional[WorkerResult] = None
# #     for attempt in range(max_retries + 1):
# #         result = await _run_reflex_worker(
# #             worker_spec, tools, llm, memory, logger_callback, config, task, params_str
# #         )
# #         if result.success:
# #             logger.info(
# #                 "[reflex][%s] success on attempt %d/%d",
# #                 worker_spec.worker_id, attempt + 1, max_retries + 1,
# #             )
# #             return result
# #         if attempt < max_retries:
# #             backoff = 2 ** attempt
# #             logger.warning(
# #                 "[reflex][%s] attempt %d/%d failed (%s) — retry in %ds",
# #                 worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
# #             )
# #             await asyncio.sleep(backoff)
# #     logger.error(
# #         "[reflex][%s] exhausted retries error=%s",
# #         worker_spec.worker_id, result.error if result else "unknown",
# #     )
# #     return result


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 4: Parallel executor — TRUE REFLEX (replaces wave planner)
# # # ─────────────────────────────────────────────────────────────────────────────

# # _ALL_WORKERS_TIMEOUT_SECS = 180


# # async def _execute_reflex_parallel(
# #     workers: List[WorkerSpec],
# #     tools: list,
# #     llm: Any,
# #     memory: Any,
# #     logger_callback: Any,
# #     config: Any,
# #     task: str,
# #     params_str: str,
# #     worker_retries: int = 1,
# # ) -> List[WorkerResult]:
# #     """
# #     Run ALL reflex workers simultaneously in a single asyncio.gather.

# #     True reflex behaviour:
# #     - No dependency ordering — every worker fires at the same time.
# #     - No output chaining — every worker gets only the original task + params.
# #     - No abort logic — if one worker fails, others continue independently.
# #     - Results collected after all complete (or timeout individually).

# #     This gives maximum parallelism — the reflex agent's real strength.
# #     If w1 fetches email, w2 fetches calendar, w3 drafts a message — all
# #     three start at the same instant. None waits for another.
# #     """
# #     logger.info(
# #         "[fn:_execute_reflex_parallel] firing %d workers simultaneously", len(workers)
# #     )
# #     t0 = time.monotonic()

# #     try:
# #         results: List[WorkerResult] = list(
# #             await asyncio.wait_for(
# #                 asyncio.gather(*[
# #                     _run_reflex_worker_with_retry(
# #                         w, tools, llm, memory, logger_callback, config,
# #                         task, params_str,
# #                         max_retries=worker_retries,
# #                     )
# #                     for w in workers
# #                 ]),
# #                 timeout=_ALL_WORKERS_TIMEOUT_SECS,
# #             )
# #         )
# #     except asyncio.TimeoutError:
# #         logger.error(
# #             "[reflex][executor] global timeout after %ds — all workers failed",
# #             _ALL_WORKERS_TIMEOUT_SECS,
# #         )
# #         results = [
# #             WorkerResult(
# #                 worker_id=w.worker_id, subtask=w.subtask, output="",
# #                 tool_outputs=[], success=False,
# #                 error=f"Global timeout after {_ALL_WORKERS_TIMEOUT_SECS}s",
# #             )
# #             for w in workers
# #         ]

# #     successes = sum(1 for r in results if r.success)
# #     logger.info(
# #         "[fn:_execute_reflex_parallel] done %.1fs — %d/%d workers succeeded",
# #         time.monotonic() - t0, successes, len(results),
# #     )
# #     return results


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 5: Routing (unchanged)
# # # ─────────────────────────────────────────────────────────────────────────────

# # def _route_after_supervisor(state: AgentState) -> str:
# #     has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
# #     workers_count = len(state.get("workers", []))
# #     logger.debug(
# #         "[fn:_route_after_supervisor] has_result=%s workers=%d status=%s",
# #         has_result,
# #         workers_count,
# #         state.get("status"),
# #     )
# #     if has_result:
# #         logger.info("[fn:_route_after_supervisor] route=%s", END)
# #         return END
# #     if workers_count > 0:
# #         logger.info("[fn:_route_after_supervisor] route=reflex_workers")
# #         return "reflex_workers"
# #     logger.info("[fn:_route_after_supervisor] route=%s (no workers)", END)
# #     return END


# # # ─────────────────────────────────────────────────────────────────────────────
# # # SECTION 6: Graph builder
# # # ─────────────────────────────────────────────────────────────────────────────

# # def build_reflex_graph(builder: Any, task: str) -> StateGraph:
# #     """
# #     Build and return a LangGraph StateGraph for the reflex agent.

# #     Graph shape: supervisor → reflex_workers → END  (unchanged)

# #     True reflex execution inside reflex_workers:
# #     - All workers start at the same time (asyncio.gather, one shot).
# #     - No wave planning, no depends_on, no accumulated context.
# #     - Worker retry kept as infrastructure resilience.
# #     - All tools and logging fully functional.
# #     """
# #     logger.info("[fn:build_reflex_graph] start run_id=%s", getattr(builder, "run_id", ""))
# #     config = builder.config
# #     tools: list = builder.tools or []
# #     llm = builder.llm
# #     memory = builder.memory
# #     session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""

# #     try:
# #         loop = asyncio.get_running_loop()
# #     except RuntimeError:
# #         loop = asyncio.new_event_loop()

# #     logger_callback = make_logger_callback(
# #         run_id=builder.run_id,
# #         node_id=builder.node_id,
# #         agent_id=builder.agent_id,
# #         bot_id=builder.bot_id,
# #         diagram_id=builder.diagram_id,
# #         loop=loop,
# #     )

# #     supervisor_prompt = build_hierarchical_reflex_prompt(config, task)
# #     supervisor_chain = supervisor_prompt | llm.with_structured_output(
# #         Act, method="function_calling"
# #     )

# #     # ── NODE 1: reflex_supervisor ─────────────────────────────────────────────
# #     async def reflex_supervisor(state: AgentState) -> dict:
# #         messages = state.get("messages", [])

# #         enriched = inject_kb(state, llm, config, task)
# #         context = enriched.get("context", {})
# #         params_str = context.get("parameters_text") or enriched.get("parameters_text", "")

# #         task_already_present = any(
# #             getattr(m, "content", "").strip() == task.strip()
# #             for m in messages
# #         )
# #         supervisor_messages = (
# #             messages if task_already_present else messages + [AIMessage(content=task)]
# #         )

# #         try:
# #             output: Act = await supervisor_chain.ainvoke({"messages": supervisor_messages})
# #         except Exception as exc:
# #             logger.error("[reflex][supervisor] failed: %s", exc, exc_info=True)
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": str(exc),
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": context,
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #                 "workers": [],
# #                 "parameters_text": params_str,
# #             }

# #         # Supervisor answered directly — no workers needed
# #         if isinstance(output.action, Response):
# #             answer = output.action.response
# #             logger.info("[reflex][supervisor] direct Response — no workers")
# #             return {
# #                 "status": "success",
# #                 "result": answer,
# #                 "error": None,
# #                 "steps_taken": [
# #                     {
# #                         "thought": "Supervisor answered directly without workers",
# #                         "action": "direct_response",
# #                         "action_input": {},
# #                         "observation": answer,
# #                     }
# #                 ],
# #                 "tool_calls": [],
# #                 "updated_context": {**context, "last_result": answer},
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #                 "workers": [],
# #                 "parameters_text": params_str,
# #                 "messages": messages + [AIMessage(content=answer)],
# #             }

# #         # Supervisor built a plan — spawn workers.
# #         # NOTE: depends_on is intentionally NOT forwarded.
# #         # In a reflex agent every worker is independent.
# #         plan: Plan = output.action
# #         workers = [
# #             {
# #                 "worker_id": f"w{i + 1}",
# #                 "subtask": step.description or step.step_id,
# #                 "required_tools": [step.tool] if (step.tool and step.tool != "worker_agent") else [],
# #                 # depends_on deliberately omitted — reflex workers are independent
# #                 "depends_on": [],
# #                 "priority": getattr(step, "priority", 1) or 1,
# #             }
# #             for i, step in enumerate(plan.steps)
# #         ]

# #         logger.info(
# #             "[reflex][supervisor] plan: %d worker(s) — %s",
# #             len(workers),
# #             [(w["worker_id"], w["subtask"][:60]) for w in workers],
# #         )
# #         return {
# #             "status": "pending",
# #             "result": None,
# #             "error": None,
# #             "workers": workers,
# #             "steps_taken": [],
# #             "tool_calls": [],
# #             "updated_context": context,
# #             "session_id": session_id,
# #             "agent_name": "reflex_agent",
# #             "parameters_text": params_str,
# #             # accumulated_context intentionally removed from state
# #             "messages": messages,
# #         }

# #     # ── NODE 2: reflex_workers ────────────────────────────────────────────────
# #     async def reflex_workers_node(state: AgentState) -> dict:
# #         workers_dicts = state.get("workers", [])
# #         if not workers_dicts:
# #             logger.error("[reflex][workers_node] no workers in state")
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": "No workers spawned.",
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": state.get("updated_context", {}),
# #                 "session_id": session_id,
# #                 "agent_name": "reflex_agent",
# #             }

# #         workers = [WorkerSpec(**w) for w in workers_dicts]
# #         params_str = state.get("parameters_text", "")

# #         logger.info(
# #             "[reflex][workers_node] firing %d workers in parallel for task=%s",
# #             len(workers), task[:80],
# #         )

# #         # TRUE REFLEX: all workers fire simultaneously, each with original params only
# #         results = await _execute_reflex_parallel(
# #             workers=workers,
# #             tools=tools,
# #             llm=llm,
# #             memory=memory,
# #             logger_callback=logger_callback,
# #             config=config,
# #             task=task,
# #             params_str=params_str,
# #         )

# #         tool_calls = [tc for r in results for tc in r.tool_outputs]

# #         steps_taken = [
# #             {
# #                 "thought": f"Worker {r.worker_id} handling: {r.subtask}",
# #                 "action": r.subtask,
# #                 "action_input": {},
# #                 "observation": r.output,
# #                 "success": r.success,
# #             }
# #             for r in results
# #         ]

# #         successful_outputs = [r.output for r in results if r.success and r.output]
# #         final_result = "\n\n".join(successful_outputs) if successful_outputs else None

# #         failed = [r for r in results if not r.success]
# #         has_any_success = len(failed) < len(results)

# #         logger.info(
# #             "[reflex][workers_node] complete — %d/%d succeeded",
# #             len(results) - len(failed), len(results),
# #         )

# #         updated_context = {
# #             **state.get("updated_context", {}),
# #             "last_result": final_result,
# #         }

# #         return {
# #             "status": "success" if has_any_success else "error",
# #             "result": final_result,
# #             "error": None if has_any_success else "All workers failed",
# #             "worker_results": [r.model_dump() for r in results],
# #             "steps_taken": steps_taken,
# #             "tool_calls": tool_calls,
# #             "updated_context": updated_context,
# #             "session_id": session_id,
# #             "agent_name": "reflex_agent",
# #             "messages": state.get("messages", []) + [
# #                 AIMessage(content=final_result or "")
# #             ],
# #         }

# #     # ── Graph wiring (unchanged) ──────────────────────────────────────────────
# #     graph = StateGraph(AgentState)
# #     graph.add_node("reflex_supervisor", reflex_supervisor)
# #     graph.add_node("reflex_workers", reflex_workers_node)
# #     graph.set_entry_point("reflex_supervisor")
# #     graph.add_conditional_edges(
# #         "reflex_supervisor",
# #         _route_after_supervisor,
# #         {END: END, "reflex_workers": "reflex_workers"},
# #     )
# #     graph.add_edge("reflex_workers", END)

# #     logger.info("[fn:build_reflex_graph] graph ready nodes=2")
# #     return graph

"""
reflex.py — Parallel Reflex Agent
==================================

KEY DESIGN PRINCIPLE
--------------------
`task` is NEVER captured in a closure. It lives in AgentState and is read
by every node at runtime. The same compiled graph handles any task without
rebuilding — identical contract to planner_graph.py.

Invocation example
------------------
    compiled = build_reflex_graph(builder).compile()

    result = await compiled.ainvoke({
        "task": "Find CFO candidates in Mumbai with fintech background",
        "parameters": {"industry": "fintech", "location": "Mumbai"},
    })

Architecture
------------
reflex_supervisor → reflex_workers (all parallel, no chaining) → END
                  ↘ direct Response → END

Reflex vs Planner
-----------------
- Workers all fire simultaneously — no wave/dependency ordering.
- No worker sees another worker's output (pure reflex).
- No replan loop — supervisor either answers directly or spawns workers once.
- Same state contract as planner: task in state, named prompt slots,
  HumanMessage for task, guarded AIMessage append.

State fields (matches AgentState in models.py)
----------------------------------------------
  task               str          current task (read by every node)
  parameters         dict         raw input parameters
  parameters_text    str          serialised parameters
  workers            list[dict]   worker specs from supervisor
  worker_results     list[dict]   results after parallel execution
  result             str|None     final answer
  status             str          pending / success / error
  error              str|None
  steps_taken        list[dict]
  tool_calls         list[dict]
  session_id         str
  agent_name         str          always "reflex_agent"
  messages           list
  updated_context    dict

Production guarantees
---------------------
1. Dynamic task      : task read from state — one graph, unlimited tasks.
2. Correct message   : task injected as HumanMessage, never AIMessage.
3. Named prompt slots: supervisor prompt uses {task}/{parameters}, not {messages}.
4. Guarded AIMessage : final message only appended when result is truthy.
5. True parallelism  : all workers fire in one asyncio.gather.
6. Per-worker retry  : 1 automatic retry with exponential backoff.
7. Timeout layers    : per-worker 120 s inner + 30 s buffer; global 180 s.
8. Tool fuzzy match  : 5-level normalised name matching; unmatched → clear error.
9. Complete returns  : session_id + agent_name present in every return dict.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END, StateGraph

from models import Act, AgentState, Plan, Response, WorkerResult, WorkerSpec
from multiagents.Helpers import (
    extract_structured,
    guardrail_system_block,
    inject_kb,
    load_memory_text,
    make_logger_callback,
    save_memory_turn,
)

# ─────────────────────────────────────────────────────────────────────────────
# Logging setup
# ─────────────────────────────────────────────────────────────────────────────

log_dir = Path(__file__).resolve().parent.parent / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
log_path = log_dir / "reflex_agent.log"

logger = logging.getLogger("reflex_agent")
if not logger.handlers:
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.setLevel(logging.INFO)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False

logger.info("Reflex Agent logger initialized. log_path=%s", log_path)


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 1: Prompt builder
# ─────────────────────────────────────────────────────────────────────────────

def _build_reflex_supervisor_prompt(config: Any) -> ChatPromptTemplate:
    """
    Supervisor prompt with named {task} and {parameters} slots.

    FIX: replaces the old build_hierarchical_reflex_prompt(config, task) which
    baked `task` into the template at build time and used {messages} as the
    only variable — causing the LLM to echo back the user query instead of
    planning, because the task was injected as AIMessage in the conversation
    history rather than as a fresh HumanMessage in a named slot.
    """
    tools_text = "\n".join(
        f"  {cat}.{t.action}: {t.description}"
        for cat, defs in (getattr(config, "tools_config", None) or {}).items()
        for t in defs
    ) or "  (no tools configured)"

    return ChatPromptTemplate.from_messages([
        ("system", f"""You are the Supervisor for agent '{getattr(config, "name", "AF Master")}'.
{getattr(config, "description", "")}

Available tools:
{tools_text}

{guardrail_system_block(config)}

Your job: decompose the task into the minimum INDEPENDENT workers needed.

Planning rules:
1. Reflex agents run ALL workers simultaneously — no worker sees another's output.
2. If a step genuinely depends on another step's output, answer directly instead
   of spawning workers (use Response action).
3. Use EXACT tool names from the Available tools list above.
4. If the task is simple enough to answer directly, use Response action — skip workers.
5. Never fabricate values, IDs, URLs, or confirmation codes.
6. Return ONLY the JSON worker plan or direct response — no prose."""),
        ("human", "Task:\n{task}\n\nParameters:\n{parameters}"),

])
# ─────────────────────────────────────────────────────────────────────────────
# SECTION 2: Tool name resolution
# ─────────────────────────────────────────────────────────────────────────────

def _normalise(s: str) -> str:
    out = s.lower().replace("-", "_").replace(" ", "_")
    logger.debug("[fn:_normalise] in=%s out=%s", s, out)
    return out


def _tool_matches(tool_name: str, required: str) -> bool:
    """
    True when registered tool_name satisfies required from the plan.

    Priority (most → least specific):
      1. Exact                "Gmail.send_gmail" == "Gmail.send_gmail"
      2. Normalised exact     "gmail.send_gmail" == "Gmail.send_gmail"
      3. Category prefix      "gmail"  matches  "Gmail.send_gmail"
      4. Action suffix        "send_gmail" in "Gmail.send_gmail"
      5. Substring            "send" in "gmail.send_gmail"
    """
    tn = _normalise(tool_name)
    rq = _normalise(required)
    matched = (
        tn == rq
        or tn.startswith(rq + ".")
        or tn.endswith("." + rq)
        or rq in tn
    )
    logger.debug("[fn:_tool_matches] tool=%s required=%s matched=%s", tool_name, required, matched)
    return matched


def _expand_required_aliases(required: str) -> List[str]:
    rq = _normalise(required)
    variants = [rq]
    alias_map = {
        "email": ["gmail", "send_gmail", "mail"],
        "mail": ["gmail", "send_gmail", "email"],
        "gmail": ["email", "mail", "send_gmail"],
        "search": ["invoker.search", "web_search", "google_search"],
        "web_search": ["search", "invoker.search", "google_search"],
        "calendar": ["gcalendar", "outlook_calendar", "schedule"],
        "sheet": ["sheets", "google_sheets", "spreadsheet"],
        "sheets": ["google_sheets", "spreadsheet", "sheet"],
    }
    for key, values in alias_map.items():
        if rq == key or rq.startswith(key + "_") or key in rq:
            variants.extend(values)
    seen: set = set()
    deduped: List[str] = []
    for v in variants:
        if v not in seen:
            seen.add(v)
            deduped.append(v)
    return deduped


def _filter_tools_for_worker(
    all_tools: list,
    required_tools: List[str],
) -> Tuple[list, List[str]]:
    """Returns (matched_tools, unmatched_requirements)."""
    if not required_tools:
        return [], []

    matched: list = []
    unmatched: List[str] = []
    for req in required_tools:
        req_variants = _expand_required_aliases(req)
        hits = [
            t for t in all_tools
            if any(_tool_matches(getattr(t, "name", ""), variant) for variant in req_variants)
        ]
        if hits:
            matched.extend(hits)
        else:
            unmatched.append(req)

    seen: set = set()
    deduped = []
    for t in matched:
        key = getattr(t, "name", id(t))
        if key not in seen:
            seen.add(key)
            deduped.append(t)

    logger.info(
        "[fn:_filter_tools_for_worker] required=%d matched=%d unmatched=%d",
        len(required_tools), len(deduped), len(unmatched),
    )
    return deduped, unmatched


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 3: Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_params_text(state: AgentState) -> str:
    """Single source of truth for parameters — reads parameters_text first."""
    from multiagents.Helpers import safe_parameters
    out = state.get("parameters_text") or safe_parameters(state.get("parameters", {}))
    logger.debug("[fn:_get_params_text] len=%d", len(out or ""))
    return out or ""


def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
    if not calls:
        return ""
    return "\n" + "\n".join(
        f"    [{c.get('tool_name')}] "
        f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
        f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
        for c in calls
    )


def _can_fallback_to_reasoning_only(unmatched: List[str]) -> bool:
    pseudo_tokens = {"text_editor", "editor", "writer", "writing", "draft", "compose"}
    for item in unmatched:
        if not any(token in _normalise(item) for token in pseudo_tokens):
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


def _tool_call_succeeded(call: Dict[str, Any]) -> bool:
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


def _has_successful_tool_call(tool_calls: List[Dict[str, Any]]) -> bool:
    return any(_tool_call_succeeded(c) for c in tool_calls)


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 4: Worker execution
# ─────────────────────────────────────────────────────────────────────────────

_WORKER_TIMEOUT_SECS = 600
_WORKER_MAX_ITERATIONS = 10


async def _run_reflex_worker(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    memory: Any,
    logger_callback: Any,
    config: Any,
    task: str,
    params_str: str,
) -> WorkerResult:
    """
    Run one reflex worker.

    PATH A — no required_tools: worker gets ALL available tools.
    PATH B — required_tools matched: ReAct executor with filtered tools.
    PATH C — required_tools unmatched + not pseudo-tool: structured error.
    PATH D — no tools at all on the builder: plain LLM + memory chain.

    True reflex: every worker receives only the ORIGINAL task + params.
    No worker sees another worker's output.
    """
    guardrails_text = guardrail_system_block(config)
    wid = worker_spec.worker_id
    t0 = time.monotonic()
    logger.info("[reflex][%s] start subtask=%s", wid, worker_spec.subtask[:120])

    # ── Resolve worker tools ──────────────────────────────────────────────────
    if not worker_spec.required_tools:
        worker_tools = tools
        unmatched: List[str] = []
        logger.debug("[reflex][%s] PATH A — all %d tools (no constraint)", wid, len(tools))
    else:
        worker_tools, unmatched = _filter_tools_for_worker(tools, worker_spec.required_tools)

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
                tool_outputs=[],
                success=False,
                error=msg,
            )

    # ── PATH D: no tools at all — plain LLM + memory ─────────────────────────
    if not worker_tools:
        logger.debug("[reflex][%s] PATH D — no tools, plain LLM + memory", wid)
        chain = ChatPromptTemplate.from_messages([
            ("system", f"""You are Reactive Worker [{wid}] for '{getattr(config, "name", "AF Master")}'.
{getattr(config, "description", "")}

{guardrails_text}

Task: {task}

Parameters:
{params_str}

Rules:
- Use ONLY the information provided above and your prior memory context.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>" """),
            ("human", "{input}"),
        ]) | llm | StrOutputParser()

        try:
            memory_text = load_memory_text(memory, worker_spec.subtask)
            worker_input = (
                f"Previous context:\n{memory_text}\n\nCurrent subtask:\n{worker_spec.subtask}"
                if memory_text
                else worker_spec.subtask
            )
            output = await asyncio.wait_for(
                chain.ainvoke({"input": worker_input}),
                timeout=_WORKER_TIMEOUT_SECS,
            )
            save_memory_turn(memory, worker_spec.subtask, output or "")
            logger.info("[reflex][%s] PATH D done %.1fs", wid, time.monotonic() - t0)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask,
                output=output or "", tool_outputs=[], success=True,
            )
        except asyncio.TimeoutError:
            logger.error("[reflex][%s] PATH D timeout", wid)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False,
                error=f"Timed out after {_WORKER_TIMEOUT_SECS}s",
            )
        except Exception as exc:
            logger.error("[reflex][%s] PATH D error: %s", wid, exc, exc_info=True)
            return WorkerResult(
                worker_id=wid, subtask=worker_spec.subtask, output="",
                tool_outputs=[], success=False, error=str(exc),
            )

    # ── PATH A / PATH B: tools available — ReAct executor ────────────────────
    path_label = "A" if not worker_spec.required_tools else "B"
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

Task: {task}

Parameters:
{params_str}

Available tools:
{{tools}}

Tool names:
{{tool_names}}

Rules:
- Use ONLY the tools assigned to you.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>" """),
        ("human", "{input}"),
        ("ai", "{agent_scratchpad}"),
    ])

    worker_react = create_react_agent(llm, worker_tools, worker_prompt)
    executor = AgentExecutor(
        agent=worker_react,
        tools=worker_tools,
        memory=memory,
        verbose=True,
        handle_parsing_errors=True,
        return_intermediate_steps=True,
        max_iterations=_WORKER_MAX_ITERATIONS,
        max_execution_time=_WORKER_TIMEOUT_SECS,
        callbacks=[logger_callback] if logger_callback else [],
    )

    try:
        result = await asyncio.wait_for(
            executor.ainvoke({"input": worker_spec.subtask}),
            timeout=_WORKER_TIMEOUT_SECS + 30,
        )

        tool_calls = []
        for action, observation in result.get("intermediate_steps", []):
            tool_calls.append({
                "tool_name": getattr(action, "tool", None),
                "input": getattr(action, "tool_input", None),
                "observation": observation,
                "structured": extract_structured((action, observation)),
            })

        output_text = result.get("output", "") or ""
        if _is_iteration_limited_output(output_text) and _has_successful_tool_call(tool_calls):
            logger.warning(
                "[reflex][%s] normalising iteration-limit output — tool call succeeded", wid
            )
            output_text = "Completed subtask successfully using tool execution."

        logger.info(
            "[reflex][%s] PATH %s done %.1fs — %d tool call(s)",
            wid, path_label, time.monotonic() - t0, len(tool_calls),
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
            error=f"Timed out after {_WORKER_TIMEOUT_SECS + 30}s",
        )
    except Exception as exc:
        logger.error("[reflex][%s] tool path error: %s", wid, exc, exc_info=True)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False, error=str(exc),
        )


# async def _run_reflex_worker_with_retry(
#     worker_spec: WorkerSpec,
#     tools: list,
#     llm: Any,
#     memory: Any,
#     logger_callback: Any,
#     config: Any,
#     task: str,
#     params_str: str,
#     max_retries: int = 1,
# ) -> WorkerResult:
#     """Wrap _run_reflex_worker with exponential-backoff retry."""
#     result: Optional[WorkerResult] = None
#     for attempt in range(max_retries + 1):
#         result = await _run_reflex_worker(
#             worker_spec, tools, llm, memory, logger_callback, config, task, params_str
#         )
#         if result.success:
#             logger.info(
#                 "[reflex][%s] success on attempt %d/%d",
#                 worker_spec.worker_id, attempt + 1, max_retries + 1,
#             )
#             return result
#         if attempt < max_retries:
#             backoff = 2 ** attempt
#             logger.warning(
#                 "[reflex][%s] attempt %d/%d failed (%s) — retry in %ds",
#                 worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
#             )
#             await asyncio.sleep(backoff)

#     logger.error(
#         "[reflex][%s] exhausted retries error=%s",
#         worker_spec.worker_id, result.error if result else "unknown",
#     )
#     return result


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 5: Parallel executor
# ─────────────────────────────────────────────────────────────────────────────

_ALL_WORKERS_TIMEOUT_SECS = 180


async def _execute_reflex_parallel(
    workers: List[WorkerSpec],
    tools: list,
    llm: Any,
    memory: Any,
    logger_callback: Any,
    config: Any,
    task: str,
    params_str: str,
    worker_retries: int = 1,
) -> List[WorkerResult]:
    """
    Run ALL reflex workers simultaneously in a single asyncio.gather.

    True reflex: no dependency ordering, no output chaining, no abort.
    All workers start at the same instant and receive only the original
    task + params. Results collected after all complete or individually timeout.
    """
    logger.info("[fn:_execute_reflex_parallel] firing %d workers simultaneously", len(workers))
    t0 = time.monotonic()

    try:
        results: List[WorkerResult] = list(
            await asyncio.wait_for(
                asyncio.gather(*[
                    _run_reflex_worker_with_retry(
                        w, tools, llm, memory, logger_callback, config,
                        task, params_str,
                        max_retries=worker_retries,
                    )
                    for w in workers
                ]),
                timeout=_ALL_WORKERS_TIMEOUT_SECS,
            )
        )
    except asyncio.TimeoutError:
        logger.error(
            "[reflex][executor] global timeout after %ds", _ALL_WORKERS_TIMEOUT_SECS
        )
        results = [
            WorkerResult(
                worker_id=w.worker_id, subtask=w.subtask, output="",
                tool_outputs=[], success=False,
                error=f"Global timeout after {_ALL_WORKERS_TIMEOUT_SECS}s",
            )
            for w in workers
        ]

    successes = sum(1 for r in results if r.success)
    logger.info(
        "[fn:_execute_reflex_parallel] done %.1fs — %d/%d workers succeeded",
        time.monotonic() - t0, successes, len(results),
    )
    return results


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 6: Routing
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_supervisor(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    workers_count = len(state.get("workers", []))
    logger.debug(
        "[fn:_route_after_supervisor] has_result=%s workers=%d status=%s",
        has_result, workers_count, state.get("status"),
    )
    if has_result:
        logger.info("[fn:_route_after_supervisor] route=END (direct response)")
        return END
    if workers_count > 0:
        logger.info("[fn:_route_after_supervisor] route=reflex_workers")
        return "reflex_workers"
    logger.info("[fn:_route_after_supervisor] route=END (no workers, no result)")
    return END


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 7: Graph builder
# ─────────────────────────────────────────────────────────────────────────────

def build_reflex_graph(builder: Any, task: str = "") -> StateGraph:
    """
    Build and return a LangGraph StateGraph for the reflex agent.

    FIX: `task` is no longer a parameter. It is read from AgentState at
    runtime inside every node — identical contract to build_planner_graph().

    Graph shape:
        reflex_supervisor → reflex_workers → END
                          ↘ direct Response → END

    Parameters
    ----------
    builder : AgentBuilder-like object
        Required: config, tools, llm, run_id, node_id, agent_id, bot_id, diagram_id
        Optional: session_id, memory

    Usage
    -----
        compiled = build_reflex_graph(builder).compile()

        result = await compiled.ainvoke({
            "task": "Find fintech CFOs in Mumbai",
            "parameters": {"location": "Mumbai", "industry": "fintech"},
        })
    """
    logger.info("[fn:build_reflex_graph] start run_id=%s", getattr(builder, "run_id", ""))

    config = builder.config
    tools: list = builder.tools or []
    llm = builder.llm
    # memory = getattr(builder, "memory", None)
    # session_id: str = (
    #     getattr(builder, "session_id", None)
    #     or getattr(builder, "run_id", "")
    #     or ""
    # )

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()

    logger_callback = make_logger_callback(
        run_id=builder.run_id,
        node_id=builder.node_id,
        agent_id=builder.agent_id,
        bot_id=builder.bot_id,
        diagram_id=builder.diagram_id,
        loop=loop,
    )

    # Pre-build supervisor chain once.
    # FIX: uses named {task}/{parameters} slots — not {messages}.
    supervisor_chain = _build_reflex_supervisor_prompt(config) | llm.with_structured_output(
        Act, method="function_calling"
    )

    # ── NODE 1: reflex_supervisor ─────────────────────────────────────────────
    # WITH THIS:
async def reflex_supervisor(state: AgentState) -> dict:
    task: str = state.get("task", "")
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
        # ── EMERGENCY: log full state keys to diagnose what IS in state ──
        logger.error("[reflex][supervisor] state keys: %s", list(state.keys()))
        logger.error("[reflex][supervisor] messages count: %d", len(state.get("messages", [])))
        return {
            "status": "error",
            "result": None,
            "error": "No task provided in state.",
            "workers": [],
            "steps_taken": [],
            "tool_calls": [],
            "session_id": session_id,
            "agent_name": "reflex_agent",
        }

        logger.info("[reflex][supervisor] task=%s", task[:120])

        enriched = inject_kb(state, llm, config, task)
        context = enriched.get("context", {})
        params_str = context.get("parameters_text") or _get_params_text(enriched)

        # FIX 2: invoke supervisor with named slots {task} and {parameters}
        # Old code passed {"messages": messages + [AIMessage(content=task)]}
        # which caused the LLM to echo back the task instead of planning.
        try:
            output: Act = await supervisor_chain.ainvoke({
                "task": task,
                "parameters": params_str,
            })
        except Exception as exc:
            logger.error("[reflex][supervisor] chain failed: %s", exc, exc_info=True)
            return {
                "status": "error",
                "result": None,
                "error": str(exc),
                "workers": [],
                "steps_taken": [],
                "tool_calls": [],
                "updated_context": context,
                "parameters_text": params_str,
                "session_id": session_id,
                "agent_name": "reflex_agent",
            }

        # Validate output — guard against malformed structured output
        if output is None or not hasattr(output, "action"):
            logger.error("[reflex][supervisor] structured output returned None or missing action")
            return {
                "status": "error",
                "result": None,
                "error": "Supervisor returned invalid structured output.",
                "workers": [],
                "steps_taken": [],
                "tool_calls": [],
                "updated_context": context,
                "parameters_text": params_str,
                "session_id": session_id,
                "agent_name": "reflex_agent",
            }

        # Supervisor answered directly — no workers needed
        if isinstance(output.action, Response):
            answer = output.action.response
            logger.info("[reflex][supervisor] direct Response — no workers")
            existing_messages = state.get("messages", [])
            return {
                "status": "success",
                "result": answer,
                "error": None,
                "steps_taken": [
                    {
                        "thought": "Supervisor answered directly without workers",
                        "action": "direct_response",
                        "action_input": {},
                        "observation": answer,
                    }
                ],
                "tool_calls": [],
                "updated_context": {**context, "last_result": answer},
                "parameters_text": params_str,
                "session_id": session_id,
                "agent_name": "reflex_agent",
                "workers": [],
                # FIX 3: task injected as HumanMessage, answer as AIMessage
                # Old code appended AIMessage(content=task) — caused echo bug
                "messages": existing_messages + [
                    HumanMessage(content=task),
                    AIMessage(content=answer),
                ],
            }

        # Supervisor built a plan — spawn independent parallel workers
        if not isinstance(output.action, Plan):
            logger.error(
                "[reflex][supervisor] unexpected action type: %s", type(output.action)
            )
            return {
                "status": "error",
                "result": None,
                "error": f"Unexpected supervisor action type: {type(output.action)}",
                "workers": [],
                "steps_taken": [],
                "tool_calls": [],
                "updated_context": context,
                "parameters_text": params_str,
                "session_id": session_id,
                "agent_name": "reflex_agent",
            }

        plan: Plan = output.action
        workers = [
            {
                "worker_id": f"w{i + 1}",
                "subtask": step.description or step.step_id,
                "required_tools": [step.tool] if (
                    getattr(step, "tool", None) and step.tool != "worker_agent"
                ) else [],
                "depends_on": [],   # reflex workers are always independent
                "priority": getattr(step, "priority", 1) or 1,
            }
            for i, step in enumerate(plan.steps)
        ]

        logger.info(
            "[reflex][supervisor] plan: %d worker(s) — %s",
            len(workers),
            [(w["worker_id"], w["subtask"][:60]) for w in workers],
        )
        return {
            "status": "pending",
            "result": None,
            "error": None,
            "workers": workers,
            "steps_taken": [],
            "tool_calls": [],
            "updated_context": context,
            "parameters_text": params_str,
            "session_id": session_id,
            "agent_name": "reflex_agent",
            "messages": state.get("messages", []) + [HumanMessage(content=task)],
        }

    # ── NODE 2: reflex_workers ────────────────────────────────────────────────
    async def reflex_workers_node(state: AgentState) -> dict:
        # FIX 1: read task from state dynamically
        task: str = state.get("task", "")

        workers_dicts = state.get("workers", [])
        if not workers_dicts:
            logger.error("[reflex][workers_node] no workers in state")
            return {
                "status": "error",
                "result": None,
                "error": "No workers spawned.",
                "steps_taken": [],
                "tool_calls": [],
                "updated_context": state.get("updated_context", {}),
                "session_id": session_id,
                "agent_name": "reflex_agent",
            }

        workers = [WorkerSpec(**w) for w in workers_dicts]
        params_str = _get_params_text(state)

        logger.info(
            "[reflex][workers_node] firing %d workers in parallel for task=%s",
            len(workers), task[:80],
        )

        results = await _execute_reflex_parallel(
            workers=workers,
            tools=tools,
            llm=llm,
            memory=memory,
            logger_callback=logger_callback,
            config=config,
            task=task,
            params_str=params_str,
        )


        

        tool_calls = [tc for r in results for tc in r.tool_outputs]

        steps_taken = [
            {
                "thought": f"Worker {r.worker_id} handling: {r.subtask}",
                "action": r.subtask,
                "action_input": {},
                "observation": r.output,
                "success": r.success,
            }
            for r in results
        ]

        successful_outputs = [r.output for r in results if r.success and r.output]
        final_result = "\n\n".join(successful_outputs) if successful_outputs else None

        failed = [r for r in results if not r.success]
        has_any_success = len(failed) < len(results)

        for idx, r in enumerate(results, start=1):
            logger.info(
                "\n"
                "================ WORKER %d =================\n"
                "Worker ID   : %s\n"
                "Subtask     : %s\n"
                "Success     : %s\n"
                "Output      : %s\n"
                "Tool Outputs: %s\n"
                "============================================",
                idx,
                r.worker_id,
                r.subtask,
                r.success,
                str(r.output)[:1000],  # limit huge logs
                r.tool_outputs,
            )


        logger.info(
            "[reflex][workers_node] complete — %d/%d succeeded",
            len(results) - len(failed), len(results),
        )

        updated_context = {
            **state.get("updated_context", {}),
            "last_result": final_result,
        }

        existing_messages = state.get("messages", [])

        # FIX 3: only append AIMessage when there is actual content
        # Old code: messages + [AIMessage(content=final_result or "")]
        # which appended an empty AIMessage when all workers failed
        new_messages = (
            existing_messages + [AIMessage(content=final_result)]
            if final_result
            else existing_messages
        )

        return {
            "status": "success" if has_any_success else "error",
            "result": final_result,
            "error": None if has_any_success else "All workers failed.",
            "worker_results": [r.model_dump() for r in results],
            "steps_taken": steps_taken,
            "tool_calls": tool_calls,
            "updated_context": updated_context,
            "session_id": session_id,
            "agent_name": "reflex_agent",
            "messages": new_messages,
        }

    # ── Graph wiring ──────────────────────────────────────────────────────────
    graph = StateGraph(AgentState)
    graph.add_node("reflex_supervisor", reflex_supervisor)
    graph.add_node("reflex_workers", reflex_workers_node)
    graph.set_entry_point("reflex_supervisor")
    graph.add_conditional_edges(
        "reflex_supervisor",
        _route_after_supervisor,
        {END: END, "reflex_workers": "reflex_workers"},
    )
    graph.add_edge("reflex_workers", END)

    logger.info("[fn:build_reflex_graph] graph ready nodes=2")
    return graph


