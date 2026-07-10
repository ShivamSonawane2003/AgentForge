# # import asyncio
# # import json
# # from typing import Any, Dict, List

# # from langchain.agents import AgentExecutor, create_react_agent
# # from langchain_core.messages import AIMessage
# # from langchain_core.output_parsers import StrOutputParser
# # from langchain.prompts.chat import ChatPromptTemplate
# # from langgraph.graph import END, StateGraph

# # from config import logger
# # from models import Act, AgentConfig, AgentState, Response, SupervisorPlan, WorkerResult, WorkerSpec
# # from tools import build_replanner_prompt
# # from multiagents.Helpers import (
# #     extract_structured,
# #     guardrail_system_block,
# #     inject_kb,
# #     make_logger_callback,
# #     safe_parameters,
# # )


# # # SECTION 1: Prompt Builders — NO CHANGES

# # def _build_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
# #     tools_text = "\n".join(
# #         f"  {cat}.{t.action}: {t.description}"
# #         for cat, defs in config.tools_config.items()
# #         for t in defs
# #     ) or "  (no tools)"
# #     return ChatPromptTemplate.from_messages([
# #         ("system", f"""You are Supervisor for '{config.name}'.
# # Tools:
# # {tools_text}
# # {guardrail_system_block(config)}

# # Plan executable workers.
# # Assign tools and dependencies.
# # Use parallelism when possible.
# # Ask for missing required inputs.

# # Rules:
# # - No hallucination
# # - No fabricated outputs
# # - Keep workers minimal
# # - Simple task → single worker
# # - Independent tasks → parallel
# # - Return JSON worker plan only."""),
# #         ("human", "Task:\n{task}\n\nParameters:\n{parameters}"),
# #     ])


# # def _build_aggregator_prompt(config: AgentConfig) -> ChatPromptTemplate:
# #     return ChatPromptTemplate.from_messages([
# #         ("system", f"""You are Aggregator for '{config.name}'.
# # {guardrail_system_block(config)}

# # Rules:
# # - Merge worker outputs into one response.
# # - If any worker reports missing parameters, return only that request.
# # - Never invent missing data."""),
# #         ("human", "Task:\n{task}\n\nParameters:\n{parameters}\n\nWorker outputs:\n{results_text}"),
# #     ])


# # def _build_worker_prompt(config: AgentConfig, worker_id: str) -> ChatPromptTemplate:
# #     return ChatPromptTemplate.from_messages([
# #         ("system", f"""You are Worker [{worker_id}] for '{config.name}'.
# # {guardrail_system_block(config)}
# # Rules:
# # - Use assigned tools only.
# # - Never fabricate values.
# # - If incomplete, reply only: "Missing required parameters: <list>" """),
# #         ("human", "Task:\n{task}\nParameters:\n{parameters}\nSubtask:\n{input}"),
# #         ("ai", "{agent_scratchpad}"),
# #     ])


# # # SECTION 2: Shared Helpers

# # def _fallback_worker(task: str) -> Dict[str, Any]:
# #     return {
# #         "worker_id": "w1",
# #         "subtask": task,
# #         "required_tools": [],
# #         "depends_on": [],
# #         "priority": 1,
# #     }


# # # FIX 5: single source of truth for parameters — only context.parameters
# # # no more 3-way fallback between context/parameters_text/parameters
# # def _get_params_text(state: AgentState) -> str:
# #     return state.get("parameters_text", safe_parameters(state.get("parameters", {})))


# # # FIX 1: routing now correctly checks result key
# # # result is None until aggregator or replan sets it — no dead code
# # def _route_after_workers(state: AgentState) -> str:
# #     result = state.get("result")
# #     if isinstance(result, str) and result.strip():
# #         return END
# #     worker_results = state.get("worker_results", [])
# #     if not worker_results:
# #         return "replan"
# #     failed = [r for r in worker_results if not r.get("success")]
# #     if len(failed) == len(worker_results):
# #         return "replan"
# #     return "aggregate"


# # def _route_after_replan(state: AgentState) -> str:
# #     result = state.get("result")
# #     return END if (isinstance(result, str) and result.strip()) else "execute_workers"


# # def _build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
# #     executed_ids = set()
# #     remaining = list(workers)
# #     waves: List[List[WorkerSpec]] = []
# #     while remaining:
# #         ready = [w for w in remaining if all(dep in executed_ids for dep in w.depends_on)]
# #         if not ready:
# #             logger.warning("[planner] Circular/unsatisfied deps detected. Running remaining workers as a single wave.")
# #             ready = remaining
# #         waves.append(ready)
# #         executed_ids.update(w.worker_id for w in ready)
# #         remaining = [w for w in remaining if w not in ready]
# #     return waves


# # # SECTION 3: Worker Execution — NO CHANGES to logic

# # async def _run_worker(
# #     worker_spec: WorkerSpec,
# #     tools: list,
# #     llm,
# #     logger_callback,
# #     config: AgentConfig,
# #     task: str,
# #     parameters: str,
# # ) -> WorkerResult:
# #     if worker_spec.required_tools:
# #         worker_tools = [
# #             t for t in tools
# #             if any(
# #                 getattr(t, "name", "") == req or getattr(t, "name", "").startswith(req)
# #                 for req in worker_spec.required_tools
# #             )
# #         ] or tools
# #     else:
# #         worker_tools = []

# #     if not worker_tools:
# #         chain = ChatPromptTemplate.from_messages([
# #             ("system", f"""You are Worker [{worker_spec.worker_id}] for '{config.name}'.
# # {guardrail_system_block(config)}
# # Never fabricate values. If inputs are incomplete, reply only:
# # "Missing required parameters: <list>" """),
# #             ("human", "Task:\n{task}\nParameters:\n{parameters}\nSubtask:\n{input}"),
# #         ]) | llm | StrOutputParser()
# #         try:
# #             output = await chain.ainvoke({
# #                 "task": task,
# #                 "parameters": parameters,
# #                 "input": worker_spec.subtask,
# #             })
# #             return WorkerResult(
# #                 worker_id=worker_spec.worker_id,
# #                 subtask=worker_spec.subtask,
# #                 output=output or "",
# #                 success=True,
# #             )
# #         except Exception as exc:
# #             logger.error("[planner] worker=%s no-tool path failed: %s", worker_spec.worker_id, exc)
# #             return WorkerResult(
# #                 worker_id=worker_spec.worker_id,
# #                 subtask=worker_spec.subtask,
# #                 output="",
# #                 success=False,
# #                 error=str(exc),
# #             )

# #     worker_prompt = _build_worker_prompt(config, worker_spec.worker_id)
# #     worker_react = create_react_agent(llm, worker_tools, worker_prompt)
# #     executor = AgentExecutor(
# #         agent=worker_react,
# #         tools=worker_tools,
# #         verbose=True,
# #         handle_parsing_errors=True,
# #         return_intermediate_steps=True,
# #         max_iterations=8,
# #         max_execution_time=120,
# #         callbacks=[logger_callback] if logger_callback else [],
# #     )
# #     try:
# #         res = await executor.ainvoke({
# #             "task": task,
# #             "parameters": parameters,
# #             "input": worker_spec.subtask,
# #         })
# #         tool_calls = []
# #         for action, observation in res.get("intermediate_steps", []):
# #             tool_calls.append({
# #                 "tool_name": getattr(action, "tool", None),
# #                 "input": getattr(action, "tool_input", None),
# #                 "observation": observation,
# #                 "structured": extract_structured((action, observation)),
# #             })
# #         return WorkerResult(
# #             worker_id=worker_spec.worker_id,
# #             subtask=worker_spec.subtask,
# #             output=res.get("output", ""),
# #             tool_outputs=tool_calls,
# #             success=True,
# #         )
# #     except Exception as exc:
# #         logger.error("[planner] worker=%s tool path failed: %s", worker_spec.worker_id, exc)
# #         return WorkerResult(
# #             worker_id=worker_spec.worker_id,
# #             subtask=worker_spec.subtask,
# #             output="",
# #             success=False,
# #             error=str(exc),
# #         )


# # async def _execute_workers_in_parallel(
# #     workers: List[WorkerSpec],
# #     tools: list,
# #     llm,
# #     logger_callback,
# #     config: AgentConfig,
# #     task: str,
# #     parameters: str,
# # ) -> List[WorkerResult]:
# #     waves = _build_wave_plan(workers)
# #     all_results: List[WorkerResult] = []
# #     for wave in waves:
# #         wave_results = await asyncio.gather(*[
# #             _run_worker(w, tools, llm, logger_callback, config, task, parameters)
# #             for w in wave
# #         ])
# #         all_results.extend(wave_results)
# #     return all_results


# # # SECTION 4: Graph Builder

# # def build_planner_graph(builder, task: str) -> StateGraph:
# #     config: AgentConfig = builder.config
# #     tools = builder.tools or []
# #     llm = builder.llm
# #     max_replans = getattr(config, "max_replans", 5)
# #     session_id: str = getattr(builder, "session_id", builder.run_id or "")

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

# #     supervisor_chain = _build_supervisor_prompt(config) | llm.with_structured_output(
# #         SupervisorPlan, method="function_calling"
# #     )
# #     aggregator_chain = _build_aggregator_prompt(config) | llm | StrOutputParser()
# #     replanner = build_replanner_prompt(config, task) | llm.with_structured_output(
# #         Act, method="function_calling"
# #     )

# #     # ── NODE 1: supervisor ────────────────────────────────────────────────────
# #     async def supervisor_node(state: AgentState) -> dict:
# #         # FIX 6: inject_kb result flows into params — workers will read same value
# #         injected = inject_kb(state, llm, config, task)
# #         context = injected.get("context", {})

# #         # FIX 5: single source — context.parameters only
# #         params_str = safe_parameters(
# #             context.get("parameters") or injected.get("parameters", {})
# #         )

# #         try:
# #             plan: SupervisorPlan = await supervisor_chain.ainvoke({
# #                 "task": task,
# #                 "parameters": params_str,
# #             })
# #             workers_dicts = [w.model_dump() for w in plan.workers]
# #             if not workers_dicts:
# #                 logger.warning("[planner] Supervisor returned 0 workers; using fallback.")
# #                 workers_dicts = [_fallback_worker(task)]

# #             # FIX 1: result=None explicitly set so routing guard works correctly
# #             return {
# #                 "workers": workers_dicts,
# #                 "supervisor_plan": plan.model_dump(),
# #                 "parameters_text": params_str,  # FIX 6: stored once here, all nodes read this
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #                 "status": "pending",
# #                 "result": None,                 # FIX 1: explicit None, routing won't exit early
# #                 "error": None,
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": context,
# #             }

# #         except Exception as exc:
# #             logger.warning("[planner] Supervisor failed: %s", exc)
# #             return {
# #                 "workers": [_fallback_worker(task)],
# #                 "supervisor_plan": {"workers": [_fallback_worker(task)]},
# #                 "parameters_text": params_str,
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #                 "status": "error",
# #                 "result": None,
# #                 "error": str(exc),
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #                 "updated_context": context,
# #             }

# #     # ── NODE 2: execute_workers ───────────────────────────────────────────────
# #     async def worker_execution_node(state: AgentState) -> dict:
# #         workers_dicts = state.get("workers", [])
# #         if not workers_dicts:
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": "No workers spawned.",
# #                 "worker_results": [],
# #                 "steps_taken": [],
# #                 "tool_calls": [],
# #             }

# #         workers = [WorkerSpec(**w) for w in workers_dicts]

# #         # FIX 5+6: single read — parameters_text set by supervisor from inject_kb
# #         params_text = _get_params_text(state)

# #         results = await _execute_workers_in_parallel(
# #             workers, tools, llm, logger_callback, config, task, params_text
# #         )

# #         # FIX 4: only tool_calls — no duplicate tool_outputs in state
# #         tool_calls = [
# #             tc
# #             for r in results
# #             for tc in r.tool_outputs   # already mapped to {tool_name, input, output} in _run_worker
# #         ]

# #         # steps_taken — worker trace in ReAct shape
# #         steps_taken = [
# #             {
# #                 "thought": f"Worker {r.worker_id} handling: {r.subtask}",
# #                 "action": r.subtask,
# #                 "action_input": {},
# #                 "observation": r.output,
# #             }
# #             for r in results
# #         ]

# #         # FIX 1: result stays None here — aggregator sets it
# #         return {
# #             "worker_results": [r.model_dump() for r in results],
# #             "tool_calls": tool_calls,
# #             "steps_taken": steps_taken,
# #             "result": None,             # FIX 1: explicit, routing falls through to aggregate
# #             "error": None,
# #         }

# #     # ── NODE 3: aggregator ────────────────────────────────────────────────────
# #     async def aggregator_node(state: AgentState) -> dict:
# #         worker_results = state.get("worker_results", [])
# #         if not worker_results:
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": "No worker results to aggregate.",
# #                 "updated_context": state.get("updated_context", {}),
# #                 "steps_taken": state.get("steps_taken", []),
# #                 "tool_calls": state.get("tool_calls", []),
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #             }

# #         params_text = _get_params_text(state)   # FIX 5: single read
# #         def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
# #             if not calls:
# #                 return ""
# #             lines = []
# #             for call in calls:
# #                 lines.append(
# #                     f"    - {call.get('tool_name')}: input={json.dumps(call.get('input', {}), ensure_ascii=False)} observation={json.dumps(call.get('observation'), ensure_ascii=False)}"
# #                 )
# #             return "\n" + "\n".join(lines)

# #         results_text = "\n\n".join(
# #             f"[{r['worker_id']}] {r['subtask']}\nOutput: {r['output']}" + _format_tool_calls(r.get("tool_outputs", []))
# #             for r in worker_results
# #         )

# #         try:
# #             final = await aggregator_chain.ainvoke({
# #                 "task": task,
# #                 "parameters": params_text,
# #                 "results_text": results_text,
# #             })
# #         except Exception as exc:
# #             logger.error("[planner] aggregator failed: %s", exc)
# #             final = results_text

# #         updated_context = {
# #             **state.get("updated_context", {}),
# #             "last_plan": state.get("supervisor_plan", {}),
# #             "last_result": final,
# #         }

# #         return {
# #             "status": "success",
# #             "result": final,                        # LLM response
# #             "error": None,
# #             "updated_context": updated_context,
# #             "steps_taken": state.get("steps_taken", []),
# #             "tool_calls": state.get("tool_calls", []),  # tool responses
# #             "session_id": session_id,
# #             "agent_name": "planner_agent",
# #             "messages": state.get("messages", []) + [AIMessage(content=final)],
# #         }

# #     # ── NODE 4: replan ────────────────────────────────────────────────────────
# #     async def replan_node(state: AgentState) -> dict:
# #         count = state.get("replan_count", 0) + 1

# #         # FIX 2: max replans hit — return proper error, no infinite loop
# #         if count > state.get("max_replans", max_replans):
# #             fallback_msg = "Max replans exceeded. Using best available results."
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": fallback_msg,
# #                 "replan_count": count,
# #                 "updated_context": state.get("updated_context", {}),
# #                 "steps_taken": state.get("steps_taken", []),
# #                 "tool_calls": state.get("tool_calls", []),
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #                 "messages": state.get("messages", []) + [AIMessage(content=fallback_msg)],
# #             }

# #         past_steps_text = "\n".join(
# #             f"{r['worker_id']}: {r['output'][:200]}"
# #             for r in state.get("worker_results", [])
# #         )
# #         params_text = _get_params_text(state)   # FIX 5: single read

# #         try:
# #             out = await replanner.ainvoke({
# #                 "input": f"Task:\n{task}\nParameters:\n{params_text}",
# #                 "plan": "[]",
# #                 "past_steps": past_steps_text or "(none)",
# #             })
# #         except Exception as exc:
# #             logger.error("[planner] replanner failed: %s", exc)
# #             # FIX 2: proper error return — no infinite loop, routing exits at END
# #             return {
# #                 "status": "error",
# #                 "result": None,
# #                 "error": f"Replanner failed: {str(exc)}",
# #                 "replan_count": count,
# #                 "updated_context": state.get("updated_context", {}),
# #                 "steps_taken": state.get("steps_taken", []),
# #                 "tool_calls": state.get("tool_calls", []),
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #             }

# #         if isinstance(out.action, Response):
# #             return {
# #                 "status": "success",
# #                 "result": out.action.response,
# #                 "error": None,
# #                 "replan_count": count,
# #                 "updated_context": {
# #                     **state.get("updated_context", {}),
# #                     "last_result": out.action.response,
# #                 },
# #                 "steps_taken": state.get("steps_taken", []),
# #                 "tool_calls": state.get("tool_calls", []),
# #                 "session_id": session_id,
# #                 "agent_name": "planner_agent",
# #             }

# #         # spawn new workers for next iteration
# #         new_workers = [
# #             {
# #                 "worker_id": f"r{count}_w{i + 1}",
# #                 "subtask": s.description or s.step_id,
# #                 "required_tools": [s.tool] if s.tool else [],
# #                 "depends_on": [],
# #                 "priority": 1,
# #             }
# #             for i, s in enumerate(out.action.steps)
# #         ]
# #         return {
# #             "workers": new_workers,
# #             "worker_results": [],
# #             "result": None,     # FIX 1: explicit None so routing re-enters execute_workers
# #             "error": None,
# #             "replan_count": count,
# #         }

# #     # ── Graph wiring — NO CHANGES ─────────────────────────────────────────────
# #     graph = StateGraph(AgentState)
# #     graph.add_node("supervisor", supervisor_node)
# #     graph.add_node("execute_workers", worker_execution_node)
# #     graph.add_node("aggregate", aggregator_node)
# #     graph.add_node("replan", replan_node)
# #     graph.set_entry_point("supervisor")
# #     graph.add_edge("supervisor", "execute_workers")
# #     graph.add_conditional_edges(
# #         "execute_workers",
# #         _route_after_workers,
# #         {"aggregate": "aggregate", "replan": "replan", END: END},
# #     )
# #     graph.add_conditional_edges(
# #         "replan",
# #         _route_after_replan,
# #         {END: END, "execute_workers": "execute_workers"},
# #     )
# #     graph.add_edge("aggregate", END)
# #     return graph

# import asyncio
# import json
# from typing import Any, Dict, List

# from langchain.agents import AgentExecutor, create_react_agent
# from langchain_core.messages import AIMessage
# from langchain_core.output_parsers import StrOutputParser
# from langchain.prompts.chat import ChatPromptTemplate
# from langgraph.graph import END, StateGraph

# from config import logger
# from models import Act, AgentConfig, AgentState, Response, SupervisorPlan, WorkerResult, WorkerSpec
# from tools import build_replanner_prompt
# from multiagents.Helpers import (
#     extract_structured,
#     guardrail_system_block,
#     inject_kb,
#     make_logger_callback,
#     safe_parameters,
# )


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 1: Prompt Builders
# # ─────────────────────────────────────────────────────────────────────────────

# def _build_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
#     tools_text = "\n".join(
#         f"  {cat}.{t.action}: {t.description}"
#         for cat, defs in config.tools_config.items()
#         for t in defs
#     ) or "  (no tools)"
#     return ChatPromptTemplate.from_messages([
#         ("system", f"""You are Supervisor for '{config.name}'.
# Tools:
# {tools_text}
# {guardrail_system_block(config)}

# Plan executable workers.
# Assign tools and dependencies.
# Use parallelism when possible.
# Ask for missing required inputs.

# Rules:
# - No hallucination
# - No fabricated outputs
# - Keep workers minimal
# - Simple task → single worker
# - Independent tasks → parallel
# - Return JSON worker plan only."""),
#         ("human", "Task:\n{task}\n\nParameters:\n{parameters}"),
#     ])


# def _build_aggregator_prompt(config: AgentConfig) -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         ("system", f"""You are Aggregator for '{config.name}'.
# {guardrail_system_block(config)}

# Rules:
# - Merge worker outputs into one response.
# - If any worker reports missing parameters, return only that request.
# - Never invent missing data."""),
#         ("human", "Task:\n{task}\n\nParameters:\n{parameters}\n\nWorker outputs:\n{results_text}"),
#     ])


# def _build_worker_prompt(config: AgentConfig, worker_id: str) -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         ("system", f"""You are Worker [{worker_id}] for '{config.name}'.
# {guardrail_system_block(config)}
# You can use only these tools:
# {{tools}}
# Valid tool names:
# {{tool_names}}

# Rules:
# - Use assigned tools only.
# - Never fabricate values.
# - If incomplete, reply only: "Missing required parameters: <list>" """),
#         ("human", "Task:\n{task}\nParameters:\n{parameters}\nSubtask:\n{input}"),
#         ("ai", "{agent_scratchpad}"),
#     ])


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 2: Shared Helpers
# # ─────────────────────────────────────────────────────────────────────────────

# def _fallback_worker(task: str) -> Dict[str, Any]:
#     return {
#         "worker_id": "w1",
#         "subtask": task,
#         "required_tools": [],
#         "depends_on": [],
#         "priority": 1,
#     }


# def _get_params_text(state: AgentState) -> str:
#     """Single source of truth for parameters — reads parameters_text then falls back."""
#     return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))


# def _filter_tools_for_worker(
#     all_tools: list,
#     required_tools: List[str],
# ) -> list:
#     """
#     Return the subset of tools the worker is allowed to use.

#     FIX: normalise both sides to lowercase so "Gmail" matches "Gmail.send_gmail"
#     and "gmail" also matches "Gmail.send_gmail". Removes the `or tools` fallback
#     that silently gave workers the entire toolset on a case mismatch.

#     Returns empty list when required_tools is non-empty but nothing matches —
#     caller handles the no-match case explicitly instead of falling back silently.
#     """
#     if not required_tools:
#         return []

#     matched = [
#         t for t in all_tools
#         if any(
#             getattr(t, "name", "").lower() == req.lower()
#             or getattr(t, "name", "").lower().startswith(req.lower() + ".")
#             or getattr(t, "name", "").lower().startswith(req.lower())
#             for req in required_tools
#         )
#     ]
#     return matched


# def _route_after_workers(state: AgentState) -> str:
#     result = state.get("result")
#     if isinstance(result, str) and result.strip():
#         return END
#     worker_results = state.get("worker_results", [])
#     if not worker_results:
#         return "replan"
#     failed = [r for r in worker_results if not r.get("success")]
#     if len(failed) == len(worker_results):
#         return "replan"
#     return "aggregate"


# def _route_after_replan(state: AgentState) -> str:
#     result = state.get("result")
#     return END if (isinstance(result, str) and result.strip()) else "execute_workers"


# def _build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
#     executed_ids = set()
#     remaining = list(workers)
#     waves: List[List[WorkerSpec]] = []
#     while remaining:
#         ready = [w for w in remaining if all(dep in executed_ids for dep in w.depends_on)]
#         if not ready:
#             logger.warning("[planner] Circular/unsatisfied deps — running remaining as single wave.")
#             ready = remaining
#         waves.append(ready)
#         executed_ids.update(w.worker_id for w in ready)
#         remaining = [w for w in remaining if w not in ready]
#     return waves


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 3: Worker Execution
# # ─────────────────────────────────────────────────────────────────────────────

# async def _run_worker(
#     worker_spec: WorkerSpec,
#     tools: list,
#     llm,
#     logger_callback,
#     config: AgentConfig,
#     task: str,
#     parameters: str,
# ) -> WorkerResult:
#     """
#     Run a single worker.

#     PATH A — no tools assigned or none matched: plain LLM call.
#     PATH B — tools matched: ReAct AgentExecutor.

#     FIX: tool filter no longer falls back silently to all tools on mismatch.
#     FIX: tool_calls always includes raw observation regardless of shape.
#     """
#     worker_tools = _filter_tools_for_worker(tools, worker_spec.required_tools)

#     # When required_tools was specified but nothing matched, log clearly and
#     # return a structured error so the aggregator can surface it rather than
#     # silently running with the wrong tools.
#     if worker_spec.required_tools and not worker_tools:
#         msg = (
#             f"Worker {worker_spec.worker_id}: required_tools={worker_spec.required_tools} "
#             f"matched none of the available tools. "
#             f"Available: {[getattr(t, 'name', '') for t in tools]}"
#         )
#         logger.error("[planner] %s", msg)
#         return WorkerResult(
#             worker_id=worker_spec.worker_id,
#             subtask=worker_spec.subtask,
#             output=f"Missing required parameters: tool(s) {worker_spec.required_tools} not available.",
#             tool_outputs=[],
#             success=False,
#             error=msg,
#         )

#     # ── PATH A: no tools — plain LLM ─────────────────────────────────────────
#     if not worker_tools:
#         chain = ChatPromptTemplate.from_messages([
#             ("system", f"""You are Worker [{worker_spec.worker_id}] for '{config.name}'.
# {guardrail_system_block(config)}
# Never fabricate values. If inputs are incomplete, reply only:
# "Missing required parameters: <list>" """),
#             ("human", "Task:\n{task}\nParameters:\n{parameters}\nSubtask:\n{input}"),
#         ]) | llm | StrOutputParser()
#         try:
#             output = await chain.ainvoke({
#                 "task": task,
#                 "parameters": parameters,
#                 "input": worker_spec.subtask,
#             })
#             return WorkerResult(
#                 worker_id=worker_spec.worker_id,
#                 subtask=worker_spec.subtask,
#                 output=output or "",
#                 tool_outputs=[],
#                 success=True,
#             )
#         except Exception as exc:
#             logger.error("[planner] worker=%s no-tool path failed: %s", worker_spec.worker_id, exc)
#             return WorkerResult(
#                 worker_id=worker_spec.worker_id,
#                 subtask=worker_spec.subtask,
#                 output="",
#                 tool_outputs=[],
#                 success=False,
#                 error=str(exc),
#             )

#     # ── PATH B: tools available — ReAct executor ─────────────────────────────
#     worker_prompt = _build_worker_prompt(config, worker_spec.worker_id)
#     worker_react = create_react_agent(llm, worker_tools, worker_prompt)
#     executor = AgentExecutor(
#         agent=worker_react,
#         tools=worker_tools,
#         verbose=True,
#         handle_parsing_errors=True,
#         return_intermediate_steps=True,
#         max_iterations=8,
#         max_execution_time=120,
#         callbacks=[logger_callback] if logger_callback else [],
#     )
#     try:
#         res = await executor.ainvoke({
#             "task": task,
#             "parameters": parameters,
#             "input": worker_spec.subtask,
#         })

#         # FIX: always capture raw observation — don't filter to only dict-shaped ones.
#         # extract_structured is a bonus for structured payloads; plain string
#         # observations (the common case) are no longer silently dropped.
#         tool_calls = []
#         for action, observation in res.get("intermediate_steps", []):
#             tool_calls.append({
#                 "tool_name": getattr(action, "tool", None),
#                 "input": getattr(action, "tool_input", None),
#                 "observation": observation,                         # always present
#                 "structured": extract_structured((action, observation)),  # None if not parseable
#             })

#         return WorkerResult(
#             worker_id=worker_spec.worker_id,
#             subtask=worker_spec.subtask,
#             output=res.get("output", ""),
#             tool_outputs=tool_calls,
#             success=True,
#         )
#     except Exception as exc:
#         logger.error("[planner] worker=%s tool path failed: %s", worker_spec.worker_id, exc)
#         return WorkerResult(
#             worker_id=worker_spec.worker_id,
#             subtask=worker_spec.subtask,
#             output="",
#             tool_outputs=[],
#             success=False,
#             error=str(exc),
#         )


# async def _execute_workers_in_parallel(
#     workers: List[WorkerSpec],
#     tools: list,
#     llm,
#     logger_callback,
#     config: AgentConfig,
#     task: str,
#     parameters: str,
#     timeout: int = 150,
# ) -> List[WorkerResult]:
#     """
#     Run all workers in a dependency-wave plan.

#     FIX: asyncio.wait_for wraps each wave so a hung tool call cannot block
#     the gather indefinitely. timeout=150 gives each wave 150 s total —
#     slightly above the per-executor max_execution_time=120.
#     """
#     waves = _build_wave_plan(workers)
#     all_results: List[WorkerResult] = []

#     for wave_idx, wave in enumerate(waves):
#         logger.info("[planner] executing wave %d with %d worker(s)", wave_idx + 1, len(wave))
#         try:
#             wave_results = await asyncio.wait_for(
#                 asyncio.gather(*[
#                     _run_worker(w, tools, llm, logger_callback, config, task, parameters)
#                     for w in wave
#                 ]),
#                 timeout=timeout,
#             )
#             all_results.extend(wave_results)
#         except asyncio.TimeoutError:
#             logger.error("[planner] wave %d timed out after %ds", wave_idx + 1, timeout)
#             # Mark all workers in this wave as failed so the graph can route to replan
#             for w in wave:
#                 all_results.append(WorkerResult(
#                     worker_id=w.worker_id,
#                     subtask=w.subtask,
#                     output="",
#                     tool_outputs=[],
#                     success=False,
#                     error=f"Worker timed out after {timeout}s",
#                 ))

#     return all_results


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 4: Graph Builder
# # ─────────────────────────────────────────────────────────────────────────────

# def build_planner_graph(builder, task: str) -> StateGraph:
#     config: AgentConfig = builder.config
#     tools = builder.tools or []
#     llm = builder.llm
#     memory = getattr(builder, "memory", None)
#     session_id: str = getattr(builder, "session_id", builder.run_id or "")
#     max_replans: int = getattr(builder, "max_replans", 2)

#     try:
#         loop = asyncio.get_running_loop()
#     except RuntimeError:
#         loop = asyncio.new_event_loop()

#     # FIX: assign return value — was discarded in original
#     logger_callback = make_logger_callback(
#         run_id=builder.run_id,
#         node_id=builder.node_id,
#         agent_id=builder.agent_id,
#         bot_id=builder.bot_id,
#         diagram_id=builder.diagram_id,
#         loop=loop,
#     )

#     supervisor_prompt = _build_supervisor_prompt(config)
#     supervisor_chain = supervisor_prompt | llm.with_structured_output(
#         SupervisorPlan, method="function_calling"
#     )

#     aggregator_prompt = _build_aggregator_prompt(config)
#     aggregator_chain = aggregator_prompt | llm | StrOutputParser()

#     replanner = build_replanner_prompt(config, task) | llm.with_structured_output(
#         Act, method="function_calling"
#     )

#     # ── NODE 1: supervisor ────────────────────────────────────────────────────
#     async def supervisor_node(state: AgentState) -> dict:
#         enriched = inject_kb(state, llm, config, task)
#         context = enriched.get("context", {})
#         params_text = context.get("parameters_text") or _get_params_text(enriched)

#         try:
#             plan: SupervisorPlan = await supervisor_chain.ainvoke({
#                 "task": task,
#                 "parameters": params_text,
#             })
#         except Exception as exc:
#             logger.error("[planner] supervisor failed: %s", exc)
#             return {
#                 "status": "error",
#                 "result": None,
#                 "error": str(exc),
#                 "workers": [_fallback_worker(task)],
#                 "updated_context": context,
#                 "parameters_text": params_text,
#                 "session_id": session_id,
#                 "agent_name": "planner_agent",
#                 "steps_taken": [],
#                 "tool_calls": [],
#             }

#         workers = [
#             {
#                 "worker_id": w.worker_id,
#                 "subtask": w.subtask,
#                 "required_tools": w.required_tools or [],
#                 "depends_on": w.depends_on or [],
#                 "priority": w.priority or 1,
#             }
#             for w in (plan.workers or [_fallback_worker(task)])
#         ]

#         return {
#             "status": "pending",
#             "result": None,
#             "error": None,
#             "workers": workers,
#             "supervisor_plan": plan.model_dump() if hasattr(plan, "model_dump") else {},
#             "updated_context": context,
#             "parameters_text": params_text,
#             "session_id": session_id,
#             "agent_name": "planner_agent",
#             "steps_taken": [],
#             "tool_calls": [],
#         }

#     # ── NODE 2: execute_workers ───────────────────────────────────────────────
#     async def worker_execution_node(state: AgentState) -> dict:
#         workers_dicts = state.get("workers", [])
#         if not workers_dicts:
#             return {
#                 "status": "error",
#                 "result": None,
#                 "error": "No workers spawned.",
#                 "worker_results": [],
#                 "steps_taken": [],
#                 "tool_calls": [],
#             }

#         workers = [WorkerSpec(**w) for w in workers_dicts]
#         params_text = _get_params_text(state)

#         results = await _execute_workers_in_parallel(
#             workers, tools, llm, logger_callback, config, task, params_text
#         )

#         tool_calls = [tc for r in results for tc in r.tool_outputs]

#         steps_taken = [
#             {
#                 "thought": f"Worker {r.worker_id} handling: {r.subtask}",
#                 "action": r.subtask,
#                 "action_input": {},
#                 "observation": r.output,
#             }
#             for r in results
#         ]

#         return {
#             "worker_results": [r.model_dump() for r in results],
#             "tool_calls": tool_calls,
#             "steps_taken": steps_taken,
#             "result": None,     # aggregator sets the final result
#             "error": None,
#         }

#     # ── NODE 3: aggregator ────────────────────────────────────────────────────
#     async def aggregator_node(state: AgentState) -> dict:
#         worker_results = state.get("worker_results", [])
#         if not worker_results:
#             return {
#                 "status": "error",
#                 "result": None,
#                 "error": "No worker results to aggregate.",
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id,
#                 "agent_name": "planner_agent",
#             }

#         params_text = _get_params_text(state)

#         def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
#             if not calls:
#                 return ""
#             lines = []
#             for call in calls:
#                 lines.append(
#                     f"    - {call.get('tool_name')}: "
#                     f"input={json.dumps(call.get('input', {}), ensure_ascii=False, default=str)} "
#                     f"observation={json.dumps(call.get('observation'), ensure_ascii=False, default=str)}"
#                 )
#             return "\n" + "\n".join(lines)

#         results_text = "\n\n".join(
#             f"[{r['worker_id']}] {r['subtask']}\nOutput: {r['output']}"
#             + _format_tool_calls(r.get("tool_outputs", []))
#             for r in worker_results
#         )

#         try:
#             final = await aggregator_chain.ainvoke({
#                 "task": task,
#                 "parameters": params_text,
#                 "results_text": results_text,
#             })
#         except Exception as exc:
#             logger.error("[planner] aggregator failed: %s", exc)
#             final = results_text

#         updated_context = {
#             **state.get("updated_context", {}),
#             "last_plan": state.get("supervisor_plan", {}),
#             "last_result": final,
#         }

#         return {
#             "status": "success",
#             "result": final,
#             "error": None,
#             "updated_context": updated_context,
#             "steps_taken": state.get("steps_taken", []),
#             "tool_calls": state.get("tool_calls", []),
#             "session_id": session_id,
#             "agent_name": "planner_agent",
#             "messages": state.get("messages", []) + [AIMessage(content=final)],
#         }

#     # ── NODE 4: replan ────────────────────────────────────────────────────────
#     async def replan_node(state: AgentState) -> dict:
#         count = state.get("replan_count", 0) + 1

#         if count > state.get("max_replans", max_replans):
#             fallback_msg = "Max replans exceeded. Using best available results."
#             return {
#                 "status": "error",
#                 "result": None,
#                 "error": fallback_msg,
#                 "replan_count": count,
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id,
#                 "agent_name": "planner_agent",
#                 "messages": state.get("messages", []) + [AIMessage(content=fallback_msg)],
#             }

#         past_steps_text = "\n".join(
#             f"{r['worker_id']}: {r['output'][:200]}"
#             for r in state.get("worker_results", [])
#         )
#         params_text = _get_params_text(state)

#         try:
#             out = await replanner.ainvoke({
#                 "input": f"Task:\n{task}\nParameters:\n{params_text}",
#                 "plan": "[]",
#                 "past_steps": past_steps_text or "(none)",
#             })
#         except Exception as exc:
#             logger.error("[planner] replanner failed: %s", exc)
#             return {
#                 "status": "error",
#                 "result": None,
#                 "error": f"Replanner failed: {str(exc)}",
#                 "replan_count": count,
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id,
#                 "agent_name": "planner_agent",
#             }

#         if isinstance(out.action, Response):
#             return {
#                 "status": "success",
#                 "result": out.action.response,
#                 "error": None,
#                 "replan_count": count,
#                 "updated_context": {
#                     **state.get("updated_context", {}),
#                     "last_result": out.action.response,
#                 },
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id,
#                 "agent_name": "planner_agent",
#             }

#         new_workers = [
#             {
#                 "worker_id": f"r{count}_w{i + 1}",
#                 "subtask": s.description or s.step_id,
#                 "required_tools": [s.tool] if s.tool else [],
#                 "depends_on": [],
#                 "priority": 1,
#             }
#             for i, s in enumerate(out.action.steps)
#         ]
#         return {
#             "workers": new_workers,
#             "worker_results": [],
#             "result": None,
#             "error": None,
#             "replan_count": count,
#         }

#     # ── Graph wiring ──────────────────────────────────────────────────────────
#     graph = StateGraph(AgentState)
#     graph.add_node("supervisor", supervisor_node)
#     graph.add_node("execute_workers", worker_execution_node)
#     graph.add_node("aggregate", aggregator_node)
#     graph.add_node("replan", replan_node)
#     graph.set_entry_point("supervisor")
#     graph.add_edge("supervisor", "execute_workers")
#     graph.add_conditional_edges(
#         "execute_workers",
#         _route_after_workers,
#         {"aggregate": "aggregate", "replan": "replan", END: END},
#     )
#     graph.add_conditional_edges(
#         "replan",
#         _route_after_replan,
#         {END: END, "execute_workers": "execute_workers"},
#     )
#     graph.add_edge("aggregate", END)
#     return graph
# """
# planner_graph.py — Dynamic Multi-Task Planner Agent
# =====================================================

# KEY DESIGN PRINCIPLE
# --------------------
# `task` is NEVER captured in a closure. It lives in AgentState and is read
# by every node at runtime. The same compiled graph handles any task — trip
# planning, email sending, data analysis, code generation, or any multi-step
# workflow — without rebuilding.

# Invocation example
# ------------------
#     compiled = build_planner_graph(builder).compile()

#     # Task 1
#     await compiled.ainvoke({"task": "Plan a 3-day trip to Paris and email it to me"})

#     # Task 2 — same graph, completely different task
#     await compiled.ainvoke({"task": "Summarise the Q3 report and post it to Slack"})

# Architecture
# ------------
# supervisor → execute_workers (wave-based, context-forwarding) → aggregate → END
#                      ↓ (all workers failed)
#                   replan → execute_workers  (up to max_replans times)

# State fields
# ------------
#   task               str          current task (READ by every node)
#   parameters         dict         raw input parameters
#   parameters_text    str          serialised parameters (preferred)
#   workers            list[dict]   worker specs from supervisor / replanner
#   worker_results     list[dict]   results after execution
#   supervisor_plan    dict         last supervisor plan (replanner context)
#   accumulated_context str         prior-wave outputs forwarded to later waves
#   result             str|None     final answer
#   status             str          pending / success / error
#   error              str|None
#   replan_count       int
#   max_replans        int
#   steps_taken        list[dict]
#   tool_calls         list[dict]
#   session_id         str
#   agent_name         str
#   messages           list
#   updated_context    dict

# Production guarantees
# ---------------------
# 1. Dynamic task      : task read from state — one graph, unlimited tasks.
# 2. Context forwarding: wave N outputs fed into wave N+1 as "Prior step results".
# 3. Fuzzy tool match  : 5-level name normalisation; unmatched → clear error.
# 4. Per-worker retry  : 1 automatic retry with exponential backoff.
# 5. Timeout layers    : per-worker 120 s → per-wave 180 s.
# 6. Partial success   : some-failed waves still forward to aggregation.
# 7. Graceful degrade  : max-replan exceeded returns best partial output.
# 8. Pure routing      : routing functions are stateless predicates.
# 9. Structured logs   : every node emits DEBUG/INFO/ERROR with context.
# """
# from __future__ import annotations

# import asyncio
# import json
# import time
# import uuid
# import logging

# from pathlib import Path
# from logging.handlers import RotatingFileHandler
# from dataclasses import dataclass, field
# from typing import Any, Dict, List, Optional, Tuple

# from langchain.agents import AgentExecutor, create_react_agent
# from langchain_core.messages import AIMessage
# from langchain_core.output_parsers import StrOutputParser
# from langchain.prompts.chat import ChatPromptTemplate
# from langgraph.graph import END, StateGraph

# from models import (
#     Act,
#     AgentConfig,
#     AgentState,
#     Response,
#     SupervisorPlan,
#     WorkerResult,
#     WorkerSpec,
# )

# from tools import build_replanner_prompt

# from multiagents.Helpers import (
#     extract_structured,
#     guardrail_system_block,
#     inject_kb,
#     make_logger_callback,
#     safe_parameters,
# )

# # ─────────────────────────────────────────────────────────────
# # Logging Setup
# # ─────────────────────────────────────────────────────────────

# log_dir = Path(__file__).resolve().parent.parent / "logs"
# log_dir.mkdir(parents=True, exist_ok=True)

# log_path = log_dir / "planner_agent.log"

# planner_logger = logging.getLogger("planner_agent")

# if not planner_logger.handlers:

#     planner_logger.setLevel(logging.INFO)

#     formatter = logging.Formatter(
#         "%(asctime)s [%(levelname)s] %(name)s - %(message)s"
#     )

#     # File handler
#     file_handler = RotatingFileHandler(
#         log_path,
#         maxBytes=10 * 1024 * 1024,
#         backupCount=5,
#         encoding="utf-8",
#     )

#     file_handler.setFormatter(formatter)

#     # Console handler
#     console_handler = logging.StreamHandler()
#     console_handler.setFormatter(formatter)

#     # Attach handlers
#     planner_logger.addHandler(file_handler)
#     planner_logger.addHandler(console_handler)

#     # Prevent duplicate root propagation
#     planner_logger.propagate = False

# planner_logger.info("Planner Agent logger initialized")
# planner_logger.info("Log path: %s", log_path)

# print(f"Log file path: {log_path}")
# print(f"Exists: {log_path.exists()}")
# logger = planner_logger
# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 0: Internal data structures
# # ─────────────────────────────────────────────────────────────────────────────

# @dataclass
# class WorkerContext:
#     """
#     Runtime context bundle passed to every worker execution.

#     `accumulated` grows as waves complete; later workers automatically
#     receive prior outputs under "Prior step results" in their parameters.
#     This is the primary mechanism for chaining dependent tasks — e.g.
#     generate a trip plan in wave 1, then email it in wave 2.
#     """
#     task: str
#     original_parameters: str
#     accumulated: str = ""
#     run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

#     @property
#     def full_parameters(self) -> str:
#         if not self.accumulated:
#             return self.original_parameters
#         return (
#             f"{self.original_parameters}\n\n"
#             "── Prior step results (use as inputs where needed) ──\n"
#             f"{self.accumulated}"
#         )

#     def with_wave_results(self, results: List[WorkerResult]) -> "WorkerContext":
#         """Return a NEW context with successful wave outputs appended."""
#         new_lines = "\n\n".join(
#             f"[{r.worker_id}] {r.subtask}\n{r.output}"
#             for r in results
#             if r.success and r.output.strip()
#         )
#         if not new_lines:
#             return self
#         sep = "\n\n" if self.accumulated else ""
#         return WorkerContext(
#             task=self.task,
#             original_parameters=self.original_parameters,
#             accumulated=self.accumulated + sep + new_lines,
#             run_id=self.run_id,
#         )


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 1: Prompt builders  (all dynamic — task injected at invoke time)
# # ─────────────────────────────────────────────────────────────────────────────

# def _build_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
#     logger.debug("[fn:_build_supervisor_prompt] agent=%s", getattr(config, "name", "unknown"))
#     tools_text = "\n".join(
#         f"  {cat}.{t.action}: {t.description}"
#         for cat, defs in config.tools_config.items()
#         for t in defs
#     ) or "  (no tools)"

#     prompt = ChatPromptTemplate.from_messages([
#         ("system", f"""You are the Supervisor for agent '{config.name}'.

# Available tools:
# {tools_text}

# {guardrail_system_block(config)}

# Your job: decompose the task into the minimum workers needed to complete it
# end-to-end — covering EVERY step the user requested.

# Planning rules:
# 1. Read the FULL task. If it has N distinct steps, create N workers.
# 2. DEPENDENT steps (step B needs step A's output) → set depends_on on B.
#    The downstream worker receives upstream output automatically — do NOT
#    duplicate the upstream work inside B's subtask description.
# 3. INDEPENDENT steps → parallel workers (empty depends_on).
# 4. Use EXACT tool names from the Available tools list. Never invent names.
# 5. If a required tool is absent, set required_tools:[] and describe what
#    the worker should produce using reasoning alone.
# 6. Never collapse two steps that use different tools into one worker.
# 7. If information needed to complete a step is missing, add a worker:
#       subtask = "Ask user for: <what is missing>"
# 8. Return ONLY the JSON worker plan — no prose, no explanation."""),
#         ("human", "Task:\n{task}\n\nParameters:\n{parameters}"),
#     ])
#     logger.debug("[fn:_build_supervisor_prompt] built prompt with tools_text_len=%d", len(tools_text))
#     return prompt


# def _build_aggregator_prompt(config: AgentConfig) -> ChatPromptTemplate:
#     logger.debug("[fn:_build_aggregator_prompt] agent=%s", getattr(config, "name", "unknown"))
#     prompt = ChatPromptTemplate.from_messages([
#         ("system", f"""You are the Aggregator for agent '{config.name}'.
# {guardrail_system_block(config)}

# Rules:
# - Merge all worker outputs into one coherent final response.
# - Preserve important details: dates, names, links, confirmation IDs.
# - If any worker reported "Missing required parameters", surface it clearly.
# - Never invent data that no worker produced."""),
#         ("human",
#          "Original task:\n{task}\n\n"
#          "Parameters:\n{parameters}\n\n"
#          "Worker outputs:\n{results_text}"),
#     ])
#     logger.debug("[fn:_build_aggregator_prompt] prompt ready")
#     return prompt


# def _build_worker_prompt(config: AgentConfig, worker_id: str) -> ChatPromptTemplate:
#     logger.debug("[fn:_build_worker_prompt] worker_id=%s", worker_id)
#     prompt = ChatPromptTemplate.from_messages([
#         ("system", f"""You are Worker [{worker_id}] for agent '{config.name}'.
# {guardrail_system_block(config)}

# Rules:
# - Use ONLY the tools assigned to you.
# - The Parameters section may contain "Prior step results" — treat them as
#   trusted inputs from earlier workers. Use them when your subtask requires it.
# - Never fabricate values, IDs, URLs, or confirmation codes.
# - If a required input is genuinely missing, reply ONLY:
#     "Missing required parameters: <comma-separated list>"
#   Do not add any other text to that reply."""),
#         ("human",
#          "Task:\n{task}\n"
#          "Parameters (includes prior results):\n{parameters}\n"
#          "Your subtask:\n{input}"),
#         ("ai", "{agent_scratchpad}"),
#     ])
#     logger.debug("[fn:_build_worker_prompt] prompt ready for worker_id=%s", worker_id)
#     return prompt


# def _build_no_tool_worker_prompt(config: AgentConfig, worker_id: str) -> ChatPromptTemplate:
#     logger.debug("[fn:_build_no_tool_worker_prompt] worker_id=%s", worker_id)
#     prompt = ChatPromptTemplate.from_messages([
#         ("system", f"""You are Worker [{worker_id}] for agent '{config.name}'.
# {guardrail_system_block(config)}

# You have no tools. Use only the information provided.
# The Parameters section may contain prior step results — use them.
# Never fabricate values. If inputs are incomplete, reply ONLY:
#     "Missing required parameters: <list>" """),
#         ("human",
#          "Task:\n{task}\n"
#          "Parameters (includes prior results):\n{parameters}\n"
#          "Your subtask:\n{input}"),
#     ])
#     logger.debug("[fn:_build_no_tool_worker_prompt] prompt ready for worker_id=%s", worker_id)
#     return prompt


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 2: Tool name resolution
# # ─────────────────────────────────────────────────────────────────────────────

# def _normalise(s: str) -> str:
#     out = s.lower().replace("-", "_").replace(" ", "_")
#     logger.debug("[fn:_normalise] in=%s out=%s", s, out)
#     return out


# def _tool_matches(tool_name: str, required: str) -> bool:
#     """
#     True when registered *tool_name* satisfies *required* from the plan.

#     Priority (most → least specific):
#       1. Exact                "Gmail.send_gmail" == "Gmail.send_gmail"
#       2. Normalised exact     "gmail.send_gmail" == "Gmail.send_gmail"
#       3. Category prefix      "gmail"  matches  "Gmail.send_gmail"
#       4. Action suffix        "send_gmail" in "Gmail.send_gmail"
#       5. Substring            "send" in "gmail.send_gmail"
#     """
#     tn = _normalise(tool_name)
#     rq = _normalise(required)
#     matched = (
#         tn == rq
#         or tn.startswith(rq + ".")
#         or tn.endswith("." + rq)
#         or rq in tn
#     )
#     logger.debug("[fn:_tool_matches] tool=%s required=%s matched=%s", tool_name, required, matched)
#     return matched


# def _filter_tools_for_worker(
#     all_tools: list,
#     required_tools: List[str],
# ) -> Tuple[list, List[str]]:
#     """
#     Returns (matched_tools, unmatched_requirements).

#     Deduplicates matched tools. Caller decides how to handle unmatched.
#     """
#     if not required_tools:
#         logger.debug("[fn:_filter_tools_for_worker] no required tools")
#         return [], []

#     matched: list = []
#     unmatched: List[str] = []
#     for req in required_tools:
#         hits = [t for t in all_tools if _tool_matches(getattr(t, "name", ""), req)]
#         if hits:
#             matched.extend(hits)
#         else:
#             unmatched.append(req)

#     seen: set = set()
#     deduped = []
#     for t in matched:
#         key = getattr(t, "name", id(t))
#         if key not in seen:
#             seen.add(key)
#             deduped.append(t)

#     logger.info(
#         "[fn:_filter_tools_for_worker] required=%d matched=%d unmatched=%d",
#         len(required_tools), len(deduped), len(unmatched),
#     )
#     return deduped, unmatched


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 3: Worker execution
# # ─────────────────────────────────────────────────────────────────────────────

# _WORKER_TIMEOUT_SECS = 120
# _WORKER_MAX_ITERATIONS = 10


# async def _run_single_worker(
#     worker_spec: WorkerSpec,
#     tools: list,
#     llm: Any,
#     logger_callback: Any,
#     config: AgentConfig,
#     ctx: WorkerContext,
# ) -> WorkerResult:
#     """
#     Execute one worker.

#     PATH A — no tools required: plain LLM chain.
#     PATH B — tools matched: ReAct AgentExecutor.
#     PATH C — tools required but unmatched: structured error (no silent fallback).
#     """
#     t0 = time.monotonic()
#     wid = worker_spec.worker_id
#     logger.info("[fn:_run_single_worker] start worker_id=%s subtask=%s", wid, worker_spec.subtask[:120])
#     worker_tools, unmatched = _filter_tools_for_worker(tools, worker_spec.required_tools)

#     # ── PATH C: requested tools not in registry ───────────────────────────────
#     if unmatched:
#         available = [getattr(t, "name", "") for t in tools]
#         msg = (
#             f"Worker {wid}: required_tools {unmatched} not found in registry. "
#             f"Available: {available}"
#         )
#         logger.error("[worker][%s] tool mismatch — %s", wid, msg)
#         return WorkerResult(
#             worker_id=wid,
#             subtask=worker_spec.subtask,
#             output=f"Missing required parameters: tool(s) {unmatched} not available.",
#             tool_outputs=[],
#             success=False,
#             error=msg,
#         )

#     # ── PATH A: no tools — plain LLM chain ───────────────────────────────────
#     if not worker_tools:
#         logger.debug("[worker][%s] PATH A (no tools) — %s", wid, worker_spec.subtask[:80])
#         chain = _build_no_tool_worker_prompt(config, wid) | llm | StrOutputParser()
#         try:
#             output = await asyncio.wait_for(
#                 chain.ainvoke({
#                     "task": ctx.task,
#                     "parameters": ctx.full_parameters,
#                     "input": worker_spec.subtask,
#                 }),
#                 timeout=_WORKER_TIMEOUT_SECS,
#             )
#             logger.info("[worker][%s] PATH A done %.1fs", wid, time.monotonic() - t0)
#             return WorkerResult(
#                 worker_id=wid, subtask=worker_spec.subtask,
#                 output=output or "", tool_outputs=[], success=True,
#             )
#         except asyncio.TimeoutError:
#             logger.error("[worker][%s] PATH A timeout", wid)
#             return WorkerResult(
#                 worker_id=wid, subtask=worker_spec.subtask, output="",
#                 tool_outputs=[], success=False,
#                 error=f"Timed out after {_WORKER_TIMEOUT_SECS}s",
#             )
#         except Exception as exc:
#             logger.error("[worker][%s] PATH A error: %s", wid, exc, exc_info=True)
#             return WorkerResult(
#                 worker_id=wid, subtask=worker_spec.subtask, output="",
#                 tool_outputs=[], success=False, error=str(exc),
#             )

#     # ── PATH B: tools — ReAct AgentExecutor ──────────────────────────────────
#     logger.debug(
#         "[worker][%s] PATH B tools=%s — %s",
#         wid, [getattr(t, "name", "") for t in worker_tools], worker_spec.subtask[:80],
#     )
#     agent = create_react_agent(llm, worker_tools, _build_worker_prompt(config, wid))
#     executor = AgentExecutor(
#         agent=agent,
#         tools=worker_tools,
#         verbose=True,
#         handle_parsing_errors=True,
#         return_intermediate_steps=True,
#         max_iterations=_WORKER_MAX_ITERATIONS,
#         max_execution_time=_WORKER_TIMEOUT_SECS,
#         callbacks=[logger_callback] if logger_callback else [],
#     )
#     try:
#         res = await asyncio.wait_for(
#             executor.ainvoke({
#                 "task": ctx.task,
#                 "parameters": ctx.full_parameters,
#                 "input": worker_spec.subtask,
#             }),
#             timeout=_WORKER_TIMEOUT_SECS + 30,
#         )
#         tool_calls = [
#             {
#                 "tool_name": getattr(action, "tool", None),
#                 "input": getattr(action, "tool_input", None),
#                 "observation": observation,
#                 "structured": extract_structured((action, observation)),
#             }
#             for action, observation in res.get("intermediate_steps", [])
#         ]
#         logger.info(
#             "[worker][%s] PATH B done %.1fs — %d tool call(s)",
#             wid, time.monotonic() - t0, len(tool_calls),
#         )
#         return WorkerResult(
#             worker_id=wid, subtask=worker_spec.subtask,
#             output=res.get("output", ""), tool_outputs=tool_calls, success=True,
#         )
#     except asyncio.TimeoutError:
#         logger.error("[worker][%s] PATH B timeout", wid)
#         return WorkerResult(
#             worker_id=wid, subtask=worker_spec.subtask, output="",
#             tool_outputs=[], success=False,
#             error=f"Timed out after {_WORKER_TIMEOUT_SECS + 30}s",
#         )
#     except Exception as exc:
#         logger.error("[worker][%s] PATH B error: %s", wid, exc, exc_info=True)
#         return WorkerResult(
#             worker_id=wid, subtask=worker_spec.subtask, output="",
#             tool_outputs=[], success=False, error=str(exc),
#         )


# async def _run_worker_with_retry(
#     worker_spec: WorkerSpec,
#     tools: list,
#     llm: Any,
#     logger_callback: Any,
#     config: AgentConfig,
#     ctx: WorkerContext,
#     max_retries: int = 1,
# ) -> WorkerResult:
#     logger.info(
#         "[fn:_run_worker_with_retry] worker_id=%s max_retries=%d",
#         worker_spec.worker_id, max_retries,
#     )
#     for attempt in range(max_retries + 1):
#         logger.debug(
#             "[fn:_run_worker_with_retry] worker_id=%s attempt=%d/%d",
#             worker_spec.worker_id, attempt + 1, max_retries + 1,
#         )
#         result = await _run_single_worker(worker_spec, tools, llm, logger_callback, config, ctx)
#         if result.success:
#             logger.info("[fn:_run_worker_with_retry] worker_id=%s success on attempt=%d", worker_spec.worker_id, attempt + 1)
#             return result
#         if attempt < max_retries:
#             backoff = 2 ** attempt
#             logger.warning(
#                 "[worker][%s] attempt %d/%d failed (%s) — retry in %ds",
#                 worker_spec.worker_id, attempt + 1, max_retries + 1, result.error, backoff,
#             )
#             await asyncio.sleep(backoff)
#     logger.error(
#         "[fn:_run_worker_with_retry] worker_id=%s exhausted retries error=%s",
#         worker_spec.worker_id, result.error,
#     )
#     return result


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 4: Wave planner + parallel executor
# # ─────────────────────────────────────────────────────────────────────────────

# _WAVE_TIMEOUT_SECS = 180


# def _build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
#     """Topological sort into dependency waves."""
#     logger.info("[fn:_build_wave_plan] start workers=%d", len(workers))
#     executed: set = set()
#     remaining = list(workers)
#     waves: List[List[WorkerSpec]] = []

#     for _ in range(len(workers) + 1):
#         if not remaining:
#             break
#         ready = [w for w in remaining if all(dep in executed for dep in w.depends_on)]
#         if not ready:
#             logger.warning(
#                 "[wave_plan] unresolvable deps — running %d remaining as one wave: %s",
#                 len(remaining), [w.worker_id for w in remaining],
#             )
#             waves.append(remaining)
#             break
#         waves.append(ready)
#         executed.update(w.worker_id for w in ready)
#         remaining = [w for w in remaining if w not in ready]

#     logger.info(
#         "[wave_plan] %d workers → %d wave(s): %s",
#         len(workers), len(waves),
#         [[w.worker_id for w in wv] for wv in waves],
#     )
#     logger.info("[fn:_build_wave_plan] done waves=%d", len(waves))
#     return waves


# async def _execute_all_waves(
#     workers: List[WorkerSpec],
#     tools: list,
#     llm: Any,
#     logger_callback: Any,
#     config: AgentConfig,
#     ctx: WorkerContext,
#     wave_timeout: int = _WAVE_TIMEOUT_SECS,
#     worker_retries: int = 1,
# ) -> Tuple[List[WorkerResult], str]:
#     """
#     Run all workers in dependency waves.

#     Returns (all_results, final_accumulated_context).

#     After each wave, ctx.with_wave_results() appends successful outputs so
#     the next wave receives them under "Prior step results".
#     """
#     waves = _build_wave_plan(workers)
#     logger.info("[fn:_execute_all_waves] start total_workers=%d total_waves=%d", len(workers), len(waves))
#     all_results: List[WorkerResult] = []

#     for wave_idx, wave in enumerate(waves):
#         logger.info(
#             "[executor] wave %d/%d — workers: %s",
#             wave_idx + 1, len(waves), [w.worker_id for w in wave],
#         )
#         t0 = time.monotonic()

#         try:
#             wave_results: List[WorkerResult] = list(
#                 await asyncio.wait_for(
#                     asyncio.gather(*[
#                         _run_worker_with_retry(
#                             w, tools, llm, logger_callback, config, ctx,
#                             max_retries=worker_retries,
#                         )
#                         for w in wave
#                     ]),
#                     timeout=wave_timeout,
#                 )
#             )
#         except asyncio.TimeoutError:
#             logger.error("[executor] wave %d timed out after %ds", wave_idx + 1, wave_timeout)
#             wave_results = [
#                 WorkerResult(
#                     worker_id=w.worker_id, subtask=w.subtask, output="",
#                     tool_outputs=[], success=False,
#                     error=f"Wave timed out after {wave_timeout}s",
#                 )
#                 for w in wave
#             ]

#         all_results.extend(wave_results)
#         successes = [r for r in wave_results if r.success]

#         logger.info(
#             "[executor] wave %d done %.1fs — %d/%d succeeded",
#             wave_idx + 1, time.monotonic() - t0, len(successes), len(wave_results),
#         )

#         if not successes:
#             logger.error("[executor] wave %d: all workers failed — aborting remaining waves", wave_idx + 1)
#             break

#         ctx = ctx.with_wave_results(successes)

#     logger.info(
#         "[fn:_execute_all_waves] done results=%d accumulated_chars=%d",
#         len(all_results), len(ctx.accumulated),
#     )
#     return all_results, ctx.accumulated


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 5: Routing (pure — no side effects)
# # ─────────────────────────────────────────────────────────────────────────────

# def _route_after_workers(state: AgentState) -> str:
#     logger.debug(
#         "[fn:_route_after_workers] has_result=%s worker_results=%d",
#         isinstance(state.get("result"), str) and bool(state.get("result", "").strip()),
#         len(state.get("worker_results", [])),
#     )
#     if isinstance(state.get("result"), str) and state["result"].strip():
#         logger.info("[fn:_route_after_workers] route=%s", END)
#         return END
#     worker_results = state.get("worker_results", [])
#     if not worker_results:
#         logger.info("[fn:_route_after_workers] route=replan (no worker_results)")
#         return "replan"
#     if not any(r.get("success") for r in worker_results):
#         logger.info("[fn:_route_after_workers] route=replan (all failed)")
#         return "replan"
#     logger.info("[fn:_route_after_workers] route=aggregate")
#     return "aggregate"


# def _route_after_replan(state: AgentState) -> str:
#     logger.debug(
#         "[fn:_route_after_replan] status=%s has_result=%s",
#         state.get("status"),
#         isinstance(state.get("result"), str) and bool(state.get("result", "").strip()),
#     )
#     if isinstance(state.get("result"), str) and state["result"].strip():
#         logger.info("[fn:_route_after_replan] route=%s", END)
#         return END
#     if state.get("status") == "error":
#         logger.info("[fn:_route_after_replan] route=%s (error)", END)
#         return END
#     logger.info("[fn:_route_after_replan] route=execute_workers")
#     return "execute_workers"


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 6: Helpers
# # ─────────────────────────────────────────────────────────────────────────────

# def _get_params_text(state: AgentState) -> str:
#     out = state.get("parameters_text") or safe_parameters(state.get("parameters", {}))
#     logger.debug("[fn:_get_params_text] len=%d", len(out or ""))
#     return out


# def _fallback_worker(task: str) -> Dict[str, Any]:
#     out = {"worker_id": "w1", "subtask": task, "required_tools": [], "depends_on": [], "priority": 1}
#     logger.warning("[fn:_fallback_worker] using fallback for task=%s", task[:120])
#     return out


# def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
#     if not calls:
#         logger.debug("[fn:_format_tool_calls] no calls")
#         return ""
#     out = "\n" + "\n".join(
#         f"    [{c.get('tool_name')}] "
#         f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
#         f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
#         for c in calls
#     )
#     logger.debug("[fn:_format_tool_calls] formatted_calls=%d chars=%d", len(calls), len(out))
#     return out


# # ─────────────────────────────────────────────────────────────────────────────
# # SECTION 7: Graph builder
# # ─────────────────────────────────────────────────────────────────────────────

# def build_planner_graph(builder: Any, task: str = "") -> StateGraph:
#     """
#     logger.info("[fn:build_planner_graph] start run_id=%s", getattr(builder, "run_id", ""))
#     Build and return a LangGraph StateGraph for dynamic multi-task planning.

#     `task` is accepted for backward compatibility but NOT used; task is read from AgentState at runtime by
#     every node. The same compiled graph handles any task without rebuilding.

#     Parameters
#     ----------
#     builder : AgentBuilder-like object
#         Required : config, tools, llm, run_id, node_id, agent_id, bot_id, diagram_id
#         Optional : session_id, max_replans (default 2)

#     Usage
#     -----
#         compiled = build_planner_graph(builder).compile()

#         # Any task, any time — no rebuild needed
#         result = await compiled.ainvoke({
#             "task": "Plan a 3-day Paris trip and email it to john@example.com",
#             "parameters": {"budget": "2000 USD", "departure": "NYC"},
#         })
#     """
#     config: AgentConfig = builder.config
#     tools: list = builder.tools or []
#     llm = builder.llm
#     session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
#     max_replans: int = getattr(builder, "max_replans", 2)

#     try:
#         loop = asyncio.get_running_loop()
#     except RuntimeError:
#         loop = asyncio.new_event_loop()

#     logger_callback = make_logger_callback(
#         run_id=builder.run_id,
#         node_id=builder.node_id,
#         agent_id=builder.agent_id,
#         bot_id=builder.bot_id,
#         diagram_id=builder.diagram_id,
#         loop=loop,
#     )

#     # Pre-build chains once — shared across all invocations of the compiled graph
#     supervisor_chain = (
#         _build_supervisor_prompt(config)
#         | llm.with_structured_output(SupervisorPlan, method="function_calling")
#     )
#     aggregator_chain = _build_aggregator_prompt(config) | llm | StrOutputParser()
#     replanner_chain = (
#         build_replanner_prompt(config)
#         | llm.with_structured_output(Act, method="function_calling")
#     )

#     # ── NODE 1: supervisor ────────────────────────────────────────────────────
#     async def supervisor_node(state: AgentState) -> dict:
#         task: str = state.get("task", "")          # <-- dynamic read from state
#         if not task:
#             logger.error("[supervisor] no task in state")
#             return {"status": "error", "result": None, "error": "No task provided in state."}

#         logger.info("[supervisor] task=%s", task[:120])
#         enriched = inject_kb(state, llm, config, task)
#         context = enriched.get("context", {})
#         params_text = context.get("parameters_text") or _get_params_text(enriched)

#         try:
#             plan: SupervisorPlan = await supervisor_chain.ainvoke({
#                 "task": task,
#                 "parameters": params_text,
#             })
#         except Exception as exc:
#             logger.error("[supervisor] planning failed: %s", exc, exc_info=True)
#             return {
#                 "status": "error", "result": None, "error": str(exc),
#                 "workers": [_fallback_worker(task)],
#                 "updated_context": context, "parameters_text": params_text,
#                 "session_id": session_id, "agent_name": "planner_agent",
#                 "steps_taken": [], "tool_calls": [],
#             }

#         raw_workers = plan.workers or []
#         if not raw_workers:
#             logger.warning("[supervisor] empty plan — using fallback worker")
#             workers_dicts = [_fallback_worker(task)]
#         else:
#             workers_dicts = [
#                 {
#                     "worker_id": w.worker_id,
#                     "subtask": w.subtask,
#                     "required_tools": w.required_tools or [],
#                     "depends_on": w.depends_on or [],
#                     "priority": w.priority or 1,
#                 }
#                 for w in raw_workers
#             ]

#         logger.info(
#             "[supervisor] plan: %d worker(s) — %s",
#             len(workers_dicts),
#             [(w["worker_id"], w["subtask"][:60]) for w in workers_dicts],
#         )
#         return {
#             "status": "pending", "result": None, "error": None,
#             "workers": workers_dicts,
#             "supervisor_plan": plan.model_dump() if hasattr(plan, "model_dump") else {},
#             "updated_context": context,
#             "parameters_text": params_text,
#             "accumulated_context": "",      # always reset for a fresh task
#             "session_id": session_id,
#             "agent_name": "planner_agent",
#             "steps_taken": [], "tool_calls": [],
#         }

#     # ── NODE 2: execute_workers ───────────────────────────────────────────────
#     async def worker_execution_node(state: AgentState) -> dict:
#         task: str = state.get("task", "")          # <-- dynamic read from state
#         workers_dicts = state.get("workers", [])
#         if not workers_dicts:
#             logger.error("[executor] no workers in state")
#             return {
#                 "status": "error", "result": None, "error": "No workers spawned.",
#                 "worker_results": [], "steps_taken": [], "tool_calls": [],
#             }

#         workers = [WorkerSpec(**w) for w in workers_dicts]
#         params_text = _get_params_text(state)

#         # Restore accumulated context so replanned waves benefit from
#         # outputs already produced in previous execution passes
#         ctx = WorkerContext(
#             task=task,
#             original_parameters=params_text,
#             accumulated=state.get("accumulated_context", ""),
#         )

#         logger.info("[executor] executing %d worker(s) for task=%s", len(workers), task[:80])

#         results, final_accumulated = await _execute_all_waves(
#             workers=workers, tools=tools, llm=llm,
#             logger_callback=logger_callback, config=config, ctx=ctx,
#         )

#         tool_calls = [tc for r in results for tc in r.tool_outputs]
#         steps_taken = [
#             {
#                 "thought": f"Worker {r.worker_id}: {r.subtask}",
#                 "action": r.subtask,
#                 "action_input": {},
#                 "observation": r.output,
#                 "success": r.success,
#             }
#             for r in results
#         ]

#         logger.info(
#             "[executor] complete — %d/%d succeeded",
#             sum(1 for r in results if r.success), len(results),
#         )
#         return {
#             "worker_results": [r.model_dump() for r in results],
#             "tool_calls": tool_calls,
#             "steps_taken": steps_taken,
#             "accumulated_context": final_accumulated,   # persisted for replan waves
#             "result": None, "error": None,
#         }

#     # ── NODE 3: aggregate ─────────────────────────────────────────────────────
#     async def aggregator_node(state: AgentState) -> dict:
#         task: str = state.get("task", "")          # <-- dynamic read from state
#         worker_results = state.get("worker_results", [])
#         if not worker_results:
#             logger.error("[aggregator] no results")
#             return {
#                 "status": "error", "result": None,
#                 "error": "No worker results to aggregate.",
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id, "agent_name": "planner_agent",
#             }

#         params_text = _get_params_text(state)
#         results_text = "\n\n".join(
#             f"[{r['worker_id']}] {r['subtask']}\n"
#             f"Status: {'✓' if r.get('success') else '✗'}\n"
#             f"Output: {r['output']}"
#             + _format_tool_calls(r.get("tool_outputs", []))
#             for r in worker_results
#         )

#         try:
#             final: str = await aggregator_chain.ainvoke({
#                 "task": task,
#                 "parameters": params_text,
#                 "results_text": results_text,
#             })
#         except Exception as exc:
#             logger.error("[aggregator] chain failed: %s", exc, exc_info=True)
#             final = "\n\n".join(
#                 r["output"] for r in worker_results if r.get("output", "").strip()
#             ) or "Aggregation failed — see individual worker outputs."

#         logger.info("[aggregator] done — %d chars", len(final))
#         return {
#             "status": "success", "result": final, "error": None,
#             "updated_context": {
#                 **state.get("updated_context", {}),
#                 "last_plan": state.get("supervisor_plan", {}),
#                 "last_result": final,
#             },
#             "steps_taken": state.get("steps_taken", []),
#             "tool_calls": state.get("tool_calls", []),
#             "session_id": session_id, "agent_name": "planner_agent",
#             "messages": state.get("messages", []) + [AIMessage(content=final)],
#         }

#     # ── NODE 4: replan ────────────────────────────────────────────────────────
#     async def replan_node(state: AgentState) -> dict:
#         task: str = state.get("task", "")          # <-- dynamic read from state
#         count = state.get("replan_count", 0) + 1
#         effective_max = state.get("max_replans", max_replans)

#         logger.info("[replan] attempt %d/%d — task=%s", count, effective_max, task[:80])

#         if count > effective_max:
#             partial = "\n\n".join(
#                 f"[{r['worker_id']}] {r['output']}"
#                 for r in state.get("worker_results", [])
#                 if r.get("output", "").strip()
#             )
#             msg = (
#                 f"Max replans ({effective_max}) exceeded. "
#                 + (f"Partial results:\n{partial}" if partial else "No partial results.")
#             )
#             logger.error("[replan] %s", msg)
#             return {
#                 "status": "error", "result": None, "error": msg,
#                 "replan_count": count,
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id, "agent_name": "planner_agent",
#                 "messages": state.get("messages", []) + [AIMessage(content=msg)],
#             }

#         past_steps_text = "\n".join(
#             f"{r['worker_id']} ({r.get('subtask','')[:60]}): "
#             f"{'OK' if r.get('success') else 'FAIL'} — {r['output'][:200]}"
#             for r in state.get("worker_results", [])
#         ) or "(none)"
#         params_text = _get_params_text(state)

#         try:
#             out: Act = await replanner_chain.ainvoke({
#                 "input": f"Task:\n{task}\nParameters:\n{params_text}",
#                 "plan": json.dumps(state.get("supervisor_plan", {})),
#                 "past_steps": past_steps_text,
#             })
#         except Exception as exc:
#             logger.error("[replan] replanner failed: %s", exc, exc_info=True)
#             return {
#                 "status": "error", "result": None,
#                 "error": f"Replanner failed: {exc}",
#                 "replan_count": count,
#                 "updated_context": state.get("updated_context", {}),
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id, "agent_name": "planner_agent",
#             }

#         if isinstance(out.action, Response):
#             logger.info("[replan] direct Response from replanner")
#             return {
#                 "status": "success", "result": out.action.response, "error": None,
#                 "replan_count": count,
#                 "updated_context": {
#                     **state.get("updated_context", {}),
#                     "last_result": out.action.response,
#                 },
#                 "steps_taken": state.get("steps_taken", []),
#                 "tool_calls": state.get("tool_calls", []),
#                 "session_id": session_id, "agent_name": "planner_agent",
#             }

#         new_workers = [
#             {
#                 "worker_id": f"r{count}_w{i + 1}",
#                 "subtask": s.description or s.step_id,
#                 "required_tools": [s.tool] if getattr(s, "tool", None) else [],
#                 "depends_on": getattr(s, "depends_on", []) or [],
#                 "priority": getattr(s, "priority", 1) or 1,
#             }
#             for i, s in enumerate(out.action.steps)
#         ]

#         logger.info(
#             "[replan] new plan: %d worker(s) — %s",
#             len(new_workers),
#             [(w["worker_id"], w["subtask"][:60]) for w in new_workers],
#         )
#         return {
#             "status": "pending",
#             "workers": new_workers,
#             "worker_results": [],
#             "result": None, "error": None,
#             "replan_count": count,
#             # accumulated_context intentionally NOT reset — replanned workers
#             # still benefit from outputs produced in earlier passes
#         }

#     # ── Graph wiring ──────────────────────────────────────────────────────────
#     graph = StateGraph(AgentState)
#     graph.add_node("supervisor", supervisor_node)
#     graph.add_node("execute_workers", worker_execution_node)
#     graph.add_node("aggregate", aggregator_node)
#     graph.add_node("replan", replan_node)

#     graph.set_entry_point("supervisor")
#     graph.add_edge("supervisor", "execute_workers")
#     graph.add_conditional_edges(
#         "execute_workers",
#         _route_after_workers,
#         {"aggregate": "aggregate", "replan": "replan", END: END},
#     )
#     graph.add_conditional_edges(
#         "replan",
#         _route_after_replan,
#         {END: END, "execute_workers": "execute_workers"},
#     )
#     graph.add_edge("aggregate", END)

#     logger.info("[fn:build_planner_graph] graph ready nodes=4")
#     return graph






"""
# planner_graph.py — Dynamic Multi-Task Planner Agent
# =====================================================

# KEY DESIGN PRINCIPLE
# --------------------
# `task` is NEVER captured in a closure. It lives in AgentState and is read
# by every node at runtime. The same compiled graph handles any task — trip
# planning, email sending, data analysis, code generation, or any multi-step
# workflow — without rebuilding.

# Invocation example
# ------------------
#     compiled = build_planner_graph(builder).compile()

#     # Correct invocation — task MUST be in the state dict
#     await compiled.ainvoke({
#         "task": "Plan a 3-day trip to Paris and email it to me",
#         "parameters": {},
#     })

# Architecture
# ------------
# supervisor → execute_workers (wave-based, context-forwarding) → aggregate → END
#                      ↓ (all workers failed)
#                   replan → execute_workers  (up to max_replans times)

# Fixes applied vs previous version
# -----------------------------------
# FIX-1  task not in state     : build_multiagent_graph must pass "task" in ainvoke —
#                                enforced here by early-exit guard in every node.
# FIX-2  replanner tool names  : available tool names injected into replanner input so
#                                the LLM never hallucinates generic names like "email".
# FIX-3  replanner chain       : build_replanner_prompt called with (config, task="")
#                                as positional-compatible signature; task is injected
#                                at invoke time via the "input" field so no closure needed.
# FIX-4  tool fuzzy match      : extended _tool_matches with category-word overlap so
#                                "email" → "Gmail.send_gmail" resolves correctly even
#                                if replanner slips through with a generic name.
# FIX-5  duplicate tools       : _filter_tools_for_worker already dedupes; also added
#                                dedup on the tools list passed into graph builder.
# FIX-6  dead logger after     : _build_worker_prompt fixed (logger was after return).
#        return
# """

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END, StateGraph

from config import logger
from models import Act, AgentConfig, AgentState, Response, SupervisorPlan, WorkerResult, WorkerSpec
from tools import build_replanner_prompt
from multiagents.Helpers import (
    extract_structured,
    guardrail_system_block,
    inject_kb,
    make_logger_callback,
    safe_parameters,
)


# ─────────────────────────────────────────────────────────────────────────────
# Logging — single logger used by EVERY function in this module
# ─────────────────────────────────────────────────────────────────────────────

log_dir = Path(__file__).resolve().parent.parent / "logs"
log_dir.mkdir(parents=True, exist_ok=True)
log_path = log_dir / "planner_agent.log"

# Use a module-level name so all calls in this file go to the same logger
logger = logging.getLogger("planner_agent")

if not logger.handlers:
    logger.setLevel(logging.DEBUG)          # capture DEBUG and above

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [planner_agent] [planner_graph.py:%(lineno)d] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=10 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False          # don't double-log via root logger

logger.info("Planner Agent logger initialized")
logger.info("Log path: %s", log_path)

# ─────────────────────────────────────────────────────────────────────────────
# SECTION 0: Internal data structures
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class WorkerContext:
    """
    Runtime context bundle passed to every worker execution.

    `accumulated` grows as waves complete; later workers automatically
    receive prior outputs under "Prior step results" in their parameters.
    This is the primary mechanism for chaining dependent tasks — e.g.
    generate a trip plan in wave 1, then email it in wave 2.
    """
    task: str
    original_parameters: str
    accumulated: str = ""
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def full_parameters(self) -> str:
        if not self.accumulated:
            return self.original_parameters
        return (
            f"{self.original_parameters}\n\n"
            "── Prior step results (use as inputs where needed) ──\n"
            f"{self.accumulated}"
        )

    def with_wave_results(self, results: List[WorkerResult]) -> "WorkerContext":
        """Return a NEW context with successful wave outputs appended."""
        new_lines = "\n\n".join(
            f"[{r.worker_id}] {r.subtask}\n{r.output}"
            for r in results
            if r.success and r.output.strip()
        )
        if not new_lines:
            return self
        sep = "\n\n" if self.accumulated else ""
        return WorkerContext(
            task=self.task,
            original_parameters=self.original_parameters,
            accumulated=self.accumulated + sep + new_lines,
            run_id=self.run_id,
        )


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 1: Prompt builders  (all dynamic — task injected at invoke time)
# ─────────────────────────────────────────────────────────────────────────────

def _build_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
    logger.debug("[fn:_build_supervisor_prompt] agent=%s", getattr(config, "name", "unknown"))
    tools_text = "\n".join(
        f"  {cat}.{t.action}: {t.description}"
        for cat, defs in config.tools_config.items()
        for t in defs
    ) or "  (no tools)"

    prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are the Supervisor for agent '{config.name}'.

Available tools:
{tools_text}

{guardrail_system_block(config)}

Your job: decompose the task into the minimum workers needed to complete it
end-to-end — covering EVERY step the user requested.

Planning rules:
1. Read the FULL task. If it has N distinct steps, create N workers.
2. DEPENDENT steps (step B needs step A's output) → set depends_on on B.
   The downstream worker receives upstream output automatically — do NOT
   duplicate the upstream work inside B's subtask description.
3. INDEPENDENT steps → parallel workers (empty depends_on).
4. Use EXACT tool names from the Available tools list. Never invent names.
   For example, use "Gmail.send_gmail" not "email" or "send_email".
5. If a required tool is absent, set required_tools:[] and describe what
   the worker should produce using reasoning alone.
6. Never collapse two steps that use different tools into one worker.
7. If information needed to complete a step is missing, add a worker:
      subtask = "Ask user for: <what is missing>"
8. Return ONLY the JSON worker plan — no prose, no explanation."""),
        ("human", "Task:\n{task}\n\nParameters:\n{parameters}"),
    ])
    logger.debug("[fn:_build_supervisor_prompt] built prompt tools_text_len=%d", len(tools_text))
    return prompt


def _build_aggregator_prompt(config: AgentConfig) -> ChatPromptTemplate:
    logger.debug("[fn:_build_aggregator_prompt] agent=%s", getattr(config, "name", "unknown"))
    prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are the Aggregator for agent '{config.name}'.
{guardrail_system_block(config)}

Rules:
- Merge all worker outputs into one coherent final response.
- Preserve important details: dates, names, links, confirmation IDs.
- If any worker reported "Missing required parameters", surface it clearly.
- Never invent data that no worker produced."""),
        ("human",
         "Original task:\n{task}\n\n"
         "Parameters:\n{parameters}\n\n"
         "Worker outputs:\n{results_text}"),
    ])
    logger.debug("[fn:_build_aggregator_prompt] prompt ready")
    return prompt


def _build_worker_prompt(
    config: AgentConfig,
    worker_id: str,
    task: str,        # baked into system block at build time
    parameters: str,  # baked into system block at build time
) -> ChatPromptTemplate:
    # Escape braces in runtime text before embedding into the template literal.
    # Without this, JSON-like content can be treated as prompt variables.
    safe_task = str(task or "").replace("{", "{{").replace("}", "}}")
    safe_parameters = str(parameters or "").replace("{", "{{").replace("}", "}}")

    # FIX-6: logger.debug MUST come before return — was unreachable after return
    prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are Worker [{worker_id}] for agent '{config.name}'.
{guardrail_system_block(config)}

Task: {safe_task}

Parameters (includes prior results):
{safe_parameters}

Rules:
- Analyse task carefully if tools needeed  then use — don't rush to use tools if reasoning alone can solve the problem.
- Use ONLY the tools assigned to you.
- Available tools (runtime-injected):
{{tools}}
- Valid tool names (runtime-injected):
{{tool_names}}
- Follow this exact ReAct format when using tools:
  Thought: <reasoning>
  Action: <one of [{{tool_names}}]>
  Action Input: <valid JSON object>
  Observation: <tool result>
  (repeat Thought/Action/Action Input/Observation as needed)
  Thought: I now know the final answer   
- Never output a Thought line without either Action or Final Answer.
- The Parameters section may contain "Prior step results" — treat them as
  trusted inputs from earlier workers. Use them when your subtask requires it.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>"
  Do not add any other text to that reply."""),
        ("human",
         "Task:\n{task}\n"
         "Parameters (includes prior results):\n{parameters}\n"
         "Your subtask:\n{input}"),
        ("ai", "{agent_scratchpad}"),
    ])
    logger.debug("[fn:_build_worker_prompt] prompt ready for worker_id=%s", worker_id)
    return prompt


def _build_no_tool_worker_prompt(config: AgentConfig, worker_id: str) -> ChatPromptTemplate:
    logger.debug("[fn:_build_no_tool_worker_prompt] worker_id=%s", worker_id)
    prompt = ChatPromptTemplate.from_messages([
        ("system", f"""You are Worker [{worker_id}] for agent '{config.name}'.
{guardrail_system_block(config)}

You have no tools. Use only the information provided.
The Parameters section may contain prior step results — use them.
Never fabricate values. If inputs are incomplete, reply ONLY:
    "Missing required parameters: <list>" """),
        ("human",
         "Task:\n{task}\n"
         "Parameters (includes prior results):\n{parameters}\n"
         "Your subtask:\n{input}"),
    ])
    logger.debug("[fn:_build_no_tool_worker_prompt] prompt ready for worker_id=%s", worker_id)
    return prompt


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 2: Tool name resolution
# ─────────────────────────────────────────────────────────────────────────────

def _normalise(s: str) -> str:
    return s.lower().replace("-", "_").replace(" ", "_")


def _tool_matches(tool_name: str, required: str) -> bool:
    """
    True when registered *tool_name* satisfies *required* from the plan.

    Priority (most → least specific):
      1. Exact                "Gmail.send_gmail" == "Gmail.send_gmail"
      2. Normalised exact     "gmail.send_gmail" == "Gmail.send_gmail"
      3. Category prefix      "gmail"  matches  "Gmail.send_gmail"
      4. Action suffix        "send_gmail" matches "Gmail.send_gmail"
      5. Substring            "send" in "gmail.send_gmail"
      6. FIX-4: category word overlap
                              "email" matches "Gmail.send_gmail" because
                              "mail" is in "gmail"
    """
    tn = _normalise(tool_name)
    rq = _normalise(required)

    if (
        tn == rq
        or tn.startswith(rq + ".")
        or tn.endswith("." + rq)
        or rq in tn
    ):
        logger.debug("[fn:_tool_matches] tool=%s required=%s matched=True (standard)", tool_name, required)
        return True

    # FIX-4: category-word overlap — handles "email" → "Gmail.send_gmail"
    # Split both sides into words and check for any common meaningful word
    tn_words = set(tn.replace(".", "_").split("_"))
    rq_words = set(rq.replace(".", "_").split("_"))
    # Remove very short words that would cause false positives
    tn_words = {w for w in tn_words if len(w) > 2}
    rq_words = {w for w in rq_words if len(w) > 2}

    # Also check if required word is a substring of any tool word (email ⊂ gmail)
    for rw in rq_words:
        for tw in tn_words:
            if rw in tw or tw in rw:
                logger.debug(
                    "[fn:_tool_matches] tool=%s required=%s matched=True (word-overlap rw=%s tw=%s)",
                    tool_name, required, rw, tw,
                )
                return True

    logger.debug("[fn:_tool_matches] tool=%s required=%s matched=False", tool_name, required)
    return False


def _filter_tools_for_worker(
    all_tools: list,
    required_tools: List[str],
) -> Tuple[list, List[str]]:
    """
    Returns (matched_tools, unmatched_requirements).
    Deduplicates matched tools. Caller decides how to handle unmatched.
    """
    if not required_tools:
        logger.debug("[fn:_filter_tools_for_worker] no required tools")
        return [], []

    matched: list = []
    unmatched: List[str] = []
    for req in required_tools:
        hits = [t for t in all_tools if _tool_matches(getattr(t, "name", ""), req)]
        if hits:
            matched.extend(hits)
        else:
            unmatched.append(req)

    # Deduplicate by tool name
    seen: set = set()
    deduped = []
    for t in matched:
        key = getattr(t, "name", id(t))
        if key not in seen:
            seen.add(key)
            deduped.append(t)

    logger.info(
        "[fn:_filter_tools_for_worker] required=%d matched=%d unmatched=%s",
        len(required_tools), len(deduped), unmatched,
    )
    return deduped, unmatched


def _dedup_tools(tools: list) -> list:
    """Remove duplicate tools by name (FIX-5: config had same tool twice)."""
    seen: set = set()
    out = []
    for t in tools:
        key = getattr(t, "name", id(t))
        if key not in seen:
            seen.add(key)
            out.append(t)
    if len(out) < len(tools):
        logger.warning("[fn:_dedup_tools] removed %d duplicate tool(s)", len(tools) - len(out))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 3: Worker execution
# ─────────────────────────────────────────────────────────────────────────────

_WORKER_TIMEOUT_SECS = 600
_WORKER_MAX_ITERATIONS = 10


async def _run_single_worker(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: AgentConfig,
    ctx: WorkerContext,
) -> WorkerResult:
    """
    Execute one worker.

    PATH A — no tools required: plain LLM chain.
    PATH B — tools matched: ReAct AgentExecutor.
    PATH C — tools required but unmatched: structured error (no silent fallback).
    """
    t0 = time.monotonic()
    wid = worker_spec.worker_id
    logger.info("[fn:_run_single_worker] start worker_id=%s subtask=%s", wid, worker_spec.subtask[:120])
    worker_tools, unmatched = _filter_tools_for_worker(tools, worker_spec.required_tools)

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
        chain = _build_no_tool_worker_prompt(config, wid) | llm | StrOutputParser()
        try:
            output = await asyncio.wait_for(
                chain.ainvoke({
                    "task": ctx.task,
                    "parameters": ctx.full_parameters,
                    "input": worker_spec.subtask,
                }),
                timeout=_WORKER_TIMEOUT_SECS,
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
                error=f"Timed out after {_WORKER_TIMEOUT_SECS}s",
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
        _build_worker_prompt(config, wid, ctx.task, ctx.full_parameters),
    )
    executor = AgentExecutor(
        agent=agent,
        tools=worker_tools,
        verbose=True,
        handle_parsing_errors=True,
        return_intermediate_steps=True,
        max_iterations=_WORKER_MAX_ITERATIONS,
        max_execution_time=_WORKER_TIMEOUT_SECS,
        callbacks=[logger_callback] if logger_callback else [],
    )
    try:
        res = await asyncio.wait_for(
            executor.ainvoke({
                "input": worker_spec.subtask,
                "task": ctx.task,
                "parameters": ctx.full_parameters,
            }),
            timeout=_WORKER_TIMEOUT_SECS + 30,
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
            error=f"Timed out after {_WORKER_TIMEOUT_SECS + 30}s",
        )
    except Exception as exc:
        logger.error("[worker][%s] PATH B error: %s", wid, exc, exc_info=True)
        return WorkerResult(
            worker_id=wid, subtask=worker_spec.subtask, output="",
            tool_outputs=[], success=False, error=str(exc),
        )


async def _run_worker_with_retry(
    worker_spec: WorkerSpec,
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: AgentConfig,
    ctx: WorkerContext,
    max_retries: int = 1,
) -> WorkerResult:
    logger.info(
        "[fn:_run_worker_with_retry] worker_id=%s max_retries=%d",
        worker_spec.worker_id, max_retries,
    )
    result: WorkerResult = WorkerResult(
        worker_id=worker_spec.worker_id,
        subtask=worker_spec.subtask,
        output="",
        tool_outputs=[],
        success=False,
        error="No attempts made",
    )
    for attempt in range(max_retries + 1):
        logger.debug(
            "[fn:_run_worker_with_retry] worker_id=%s attempt=%d/%d",
            worker_spec.worker_id, attempt + 1, max_retries + 1,
        )
        result = await _run_single_worker(worker_spec, tools, llm, logger_callback, config, ctx)
        if result.success:
            logger.info(
                "[fn:_run_worker_with_retry] worker_id=%s success attempt=%d",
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
        "[fn:_run_worker_with_retry] worker_id=%s exhausted retries error=%s",
        worker_spec.worker_id, result.error,
    )
    return result


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 4: Wave planner + parallel executor
# ─────────────────────────────────────────────────────────────────────────────

_WAVE_TIMEOUT_SECS = 180


def _build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
    """Topological sort into dependency waves."""
    logger.info("[fn:_build_wave_plan] start workers=%d", len(workers))
    executed: set = set()
    remaining = list(workers)
    waves: List[List[WorkerSpec]] = []

    for _ in range(len(workers) + 1):
        if not remaining:
            break
        ready = [w for w in remaining if all(dep in executed for dep in w.depends_on)]
        if not ready:
            logger.warning(
                "[wave_plan] unresolvable deps — running %d remaining as one wave: %s",
                len(remaining), [w.worker_id for w in remaining],
            )
            waves.append(remaining)
            break
        waves.append(ready)
        executed.update(w.worker_id for w in ready)
        remaining = [w for w in remaining if w not in ready]

    logger.info(
        "[wave_plan] %d workers → %d wave(s): %s",
        len(workers), len(waves),
        [[w.worker_id for w in wv] for wv in waves],
    )
    logger.info("[fn:_build_wave_plan] done waves=%d", len(waves))
    return waves


async def _execute_all_waves(
    workers: List[WorkerSpec],
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: AgentConfig,
    ctx: WorkerContext,
    wave_timeout: int = _WAVE_TIMEOUT_SECS,
    worker_retries: int = 1,
) -> Tuple[List[WorkerResult], str]:
    """
    Run all workers in dependency waves.
    Returns (all_results, final_accumulated_context).
    After each wave, ctx.with_wave_results() appends successful outputs so
    the next wave receives them under "Prior step results".
    """
    waves = _build_wave_plan(workers)
    logger.info(
        "[fn:_execute_all_waves] start total_workers=%d total_waves=%d",
        len(workers), len(waves),
    )
    all_results: List[WorkerResult] = []

    for wave_idx, wave in enumerate(waves):
        logger.info(
            "[executor] wave %d/%d — workers: %s",
            wave_idx + 1, len(waves), [w.worker_id for w in wave],
        )
        t0 = time.monotonic()

        try:
            wave_results: List[WorkerResult] = list(
                await asyncio.wait_for(
                    asyncio.gather(*[
                        _run_worker_with_retry(
                            w, tools, llm, logger_callback, config, ctx,
                            max_retries=worker_retries,
                        )
                        for w in wave
                    ]),
                    timeout=wave_timeout,
                )
            )
        except asyncio.TimeoutError:
            logger.error("[executor] wave %d timed out after %ds", wave_idx + 1, wave_timeout)
            wave_results = [
                WorkerResult(
                    worker_id=w.worker_id, subtask=w.subtask, output="",
                    tool_outputs=[], success=False,
                    error=f"Wave timed out after {wave_timeout}s",
                )
                for w in wave
            ]

        all_results.extend(wave_results)
        successes = [r for r in wave_results if r.success]

        logger.info(
            "[executor] wave %d done %.1fs — %d/%d succeeded",
            wave_idx + 1, time.monotonic() - t0, len(successes), len(wave_results),
        )

        if not successes:
            logger.error(
                "[executor] wave %d: all workers failed — aborting remaining waves",
                wave_idx + 1,
            )
            break

        ctx = ctx.with_wave_results(successes)

    logger.info(
        "[fn:_execute_all_waves] done results=%d accumulated_chars=%d",
        len(all_results), len(ctx.accumulated),
    )
    return all_results, ctx.accumulated


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 5: Routing (pure — no side effects)
# ─────────────────────────────────────────────────────────────────────────────

def _route_after_workers(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    n_results = len(state.get("worker_results", []))
    logger.debug(
        "[fn:_route_after_workers] has_result=%s worker_results=%d",
        has_result, n_results,
    )
    if has_result:
        logger.info("[fn:_route_after_workers] route=END")
        return END
    worker_results = state.get("worker_results", [])
    if not worker_results:
        logger.info("[fn:_route_after_workers] route=replan (no worker_results)")
        return "replan"
    if not any(r.get("success") for r in worker_results):
        logger.info("[fn:_route_after_workers] route=replan (all failed)")
        return "replan"
    logger.info("[fn:_route_after_workers] route=aggregate")
    return "aggregate"


def _route_after_replan(state: AgentState) -> str:
    has_result = isinstance(state.get("result"), str) and bool(state.get("result", "").strip())
    logger.debug(
        "[fn:_route_after_replan] status=%s has_result=%s",
        state.get("status"), has_result,
    )
    if has_result:
        logger.info("[fn:_route_after_replan] route=END (has result)")
        return END
    if state.get("status") == "error":
        logger.info("[fn:_route_after_replan] route=END (error)")
        return END
    logger.info("[fn:_route_after_replan] route=execute_workers")
    return "execute_workers"


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 6: Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _get_params_text(state: AgentState) -> str:
    out = state.get("parameters_text") or safe_parameters(state.get("parameters", {}))
    logger.debug("[fn:_get_params_text] len=%d", len(out or ""))
    return out


def _fallback_worker(task: str) -> Dict[str, Any]:
    logger.warning("[fn:_fallback_worker] using fallback for task=%s", task[:120])
    return {
        "worker_id": "w1",
        "subtask": task,
        "required_tools": [],
        "depends_on": [],
        "priority": 1,
    }


def _format_tool_calls(calls: List[Dict[str, Any]]) -> str:
    if not calls:
        return ""
    out = "\n" + "\n".join(
        f"    [{c.get('tool_name')}] "
        f"input={json.dumps(c.get('input', {}), ensure_ascii=False, default=str)} "
        f"→ {json.dumps(c.get('observation'), ensure_ascii=False, default=str)}"
        for c in calls
    )
    logger.debug("[fn:_format_tool_calls] formatted_calls=%d chars=%d", len(calls), len(out))
    return out


def _available_tools_text(tools: list) -> str:
    """
    FIX-2: Build a plain-text list of available tool names to inject into
    the replanner so it never hallucinates generic names like "email".
    """
    names = sorted({getattr(t, "name", "") for t in tools if getattr(t, "name", "")})
    return "\n".join(f"  - {n}" for n in names) or "  (none)"


# ─────────────────────────────────────────────────────────────────────────────
# SECTION 7: Graph builder
# ─────────────────────────────────────────────────────────────────────────────

def build_planner_graph(builder: Any, task: str = "") -> StateGraph:
    
    """
    Build and return a LangGraph StateGraph for dynamic multi-task planning.

    `task` is read from AgentState at runtime by every node — the same
    compiled graph handles any task without rebuilding. The optional `task`
    parameter is accepted for API compatibility only and is NOT used inside.

    IMPORTANT — callers must pass task in the initial state:
        compiled.ainvoke({"task": "...", "parameters": {...}})

    Parameters
    ----------
    builder : AgentBuilder-like object
        Required : config, tools, llm, run_id, node_id, agent_id, bot_id, diagram_id
        Optional : session_id, max_replans (default 2)
    task : str
        Accepted for signature compatibility — ignored inside this function.
    """
    logger.info("[fn:build_planner_graph] start run_id=%s", getattr(builder, "run_id", ""))

    config: AgentConfig = builder.config
    # FIX-5: deduplicate tools at graph-build time
    tools: list = _dedup_tools(builder.tools or [])
    llm = builder.llm
    session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
    max_replans: int = getattr(builder, "max_replans", 2)

    # Pre-compute available tool names once for use in replanner (FIX-2)
    available_tools_str: str = _available_tools_text(tools)
    logger.info("[fn:build_planner_graph] available tools:\n%s", available_tools_str)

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

    # Pre-build chains once — shared across all invocations of the compiled graph
    supervisor_chain = (
        _build_supervisor_prompt(config)
        | llm.with_structured_output(SupervisorPlan, method="function_calling")
    )
    aggregator_chain = _build_aggregator_prompt(config) | llm | StrOutputParser()

    # FIX-3: build_replanner_prompt called with (config, task="") for
    # positional compatibility; actual task is injected at invoke time via
    # the "input" field — no closure needed, no stale empty string baked in.
    replanner_chain = (
        build_replanner_prompt(config, "")
        | llm.with_structured_output(Act, method="function_calling")
    )

    # ── NODE 1: supervisor ────────────────────────────────────────────────────
    async def supervisor_node(state: AgentState) -> dict:
        # FIX-1: task is ALWAYS read from state — never from a closure
        task: str = state.get("task", "")
        if not task:
            logger.error("[supervisor] no task in state — ensure ainvoke receives {'task': '...'}")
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
        params_text = _get_params_text(state)   # FIX: always read from state directly

        try:
            plan: SupervisorPlan = await supervisor_chain.ainvoke({
                "task": task,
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
                    "worker_id": w.worker_id,
                    "subtask": w.subtask,
                    "required_tools": w.required_tools or [],
                    "depends_on": w.depends_on or [],
                    "priority": w.priority or 1,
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

    # ── NODE 2: execute_workers ───────────────────────────────────────────────
    async def worker_execution_node(state: AgentState) -> dict:
        task: str = state.get("task", "")
        workers_dicts = state.get("workers", [])
        if not workers_dicts:
            logger.error("[executor] no workers in state")
            return {
                "status": "error", "result": None, "error": "No workers spawned.",
                "worker_results": [], "steps_taken": [], "tool_calls": [],
            }

        workers = [WorkerSpec(**w) for w in workers_dicts]
        params_text = _get_params_text(state)

        ctx = WorkerContext(
            task=task,
            original_parameters=params_text,
            accumulated=state.get("accumulated_context", ""),
        )

        logger.info("[executor] executing %d worker(s) for task=%s", len(workers), task[:80])

        results, final_accumulated = await _execute_all_waves(
            workers=workers, tools=tools, llm=llm,
            logger_callback=logger_callback, config=config, ctx=ctx,
        )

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
            # Optional error logging
            if not r.success:
                logger.error(
                    "[worker:%s] FAILED\nOutput/Error: %s",
                    r.worker_id,
                    r.output,
                )

        tool_calls = [tc for r in results for tc in r.tool_outputs]
        steps_taken = [
            {
                "thought": f"Worker {r.worker_id}: {r.subtask}",
                "action": r.subtask,
                "action_input": {},
                "observation": r.output,
                "success": r.success,
            }
            for r in results
        ]

        logger.info(
            "[executor] complete — %d/%d succeeded",
            sum(1 for r in results if r.success), len(results),
        )
        return {
            "worker_results": [r.model_dump() for r in results],
            "tool_calls": tool_calls,
            "steps_taken": steps_taken,
            "accumulated_context": final_accumulated,
            "result": None, "error": None,
        }
        
    # ── NODE 3: aggregate ─────────────────────────────────────────────────────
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

        params_text = _get_params_text(state)
        results_text = "\n\n".join(
            f"[{r['worker_id']}] {r['subtask']}\n"
            f"Status: {'✓' if r.get('success') else '✗'}\n"
            f"Output: {r['output']}"
            + _format_tool_calls(r.get("tool_outputs", []))
            for r in worker_results
        )

        try:
            final: str = await aggregator_chain.ainvoke({
                "task": task,
                "parameters": params_text,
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
                "last_plan": state.get("supervisor_plan", {}),
                "last_result": final,
            },
            "steps_taken": state.get("steps_taken", []),
            "tool_calls": state.get("tool_calls", []),
            "session_id": session_id, "agent_name": "planner_agent",
            "messages": state.get("messages", []) + [AIMessage(content=final)],
        }

    # ── NODE 4: replan ────────────────────────────────────────────────────────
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
                "tool_calls": state.get("tool_calls", []),
                "session_id": session_id, "agent_name": "planner_agent",
                "messages": state.get("messages", []) + [AIMessage(content=msg)],
            }

        past_steps_text = "\n".join(
            f"{r['worker_id']} ({r.get('subtask', '')[:60]}): "
            f"{'OK' if r.get('success') else 'FAIL'} — {r['output'][:200]}"
            for r in state.get("worker_results", [])
        ) or "(none)"
        params_text = _get_params_text(state)

        # FIX-2: inject available tool names so replanner uses exact names
        replanner_input = (
            f"Task:\n{task}\n\n"
            f"Parameters:\n{params_text}\n\n"
            f"Available tools (use EXACT names, e.g. 'Gmail.send_gmail'):\n"
            f"{available_tools_str}"
        )

        try:
            out: Act = await replanner_chain.ainvoke({
                "input": replanner_input,
                "plan": json.dumps(state.get("supervisor_plan", {})),
                "past_steps": past_steps_text,
            })
        except Exception as exc:
            logger.error("[replan] replanner failed: %s", exc, exc_info=True)
            return {
                "status": "error", "result": None,
                "error": f"Replanner failed: {exc}",
                "replan_count": count,
                "updated_context": state.get("updated_context", {}),
                "steps_taken": state.get("steps_taken", []),
                "tool_calls": state.get("tool_calls", []),
                "session_id": session_id, "agent_name": "planner_agent",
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
                "tool_calls": state.get("tool_calls", []),
                "session_id": session_id, "agent_name": "planner_agent",
            }

        new_workers = [
            {
                "worker_id": f"r{count}_w{i + 1}",
                "subtask": s.description or s.step_id,
                "required_tools": [s.tool] if getattr(s, "tool", None) else [],
                "depends_on": getattr(s, "depends_on", []) or [],
                "priority": getattr(s, "priority", 1) or 1,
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

    # ── Graph wiring ──────────────────────────────────────────────────────────
    graph = StateGraph(AgentState)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("execute_workers", worker_execution_node)
    graph.add_node("aggregate", aggregator_node)
    graph.add_node("replan", replan_node)

    graph.set_entry_point("supervisor")
    graph.add_edge("supervisor", "execute_workers")
    graph.add_conditional_edges(
        "execute_workers",
        _route_after_workers,
        {"aggregate": "aggregate", "replan": "replan", END: END},
    )
    graph.add_conditional_edges(
        "replan",
        _route_after_replan,
        {END: END, "execute_workers": "execute_workers"},
    )
    graph.add_edge("aggregate", END)

    logger.info("[fn:build_planner_graph] graph ready nodes=4")
    return graph

