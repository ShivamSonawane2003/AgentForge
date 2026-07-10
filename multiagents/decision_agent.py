# """Decision agent — self-routing pipeline with complexity analysis, risk assessment,
# and multi-domain detection."""

# from __future__ import annotations

# import asyncio
# import json
# import time
# import traceback
# from pathlib import Path
# from typing import Any, Dict, List, Optional

# from langchain.agents import AgentExecutor, create_react_agent
# from langchain_core.messages import AIMessage, HumanMessage
# from langchain_core.output_parsers import StrOutputParser
# from langchain.prompts.chat import ChatPromptTemplate
# from langgraph.graph import END, StateGraph

# from logging_config import setup_logging
# from models import AgentState
# from multiagents.Helpers import (
#     extract_structured,
#     guardrail_system_block,
#     inject_kb,
#     make_logger_callback,
#     safe_parameters,
#     save_memory_turn,
# )


# _DECISION_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
# _DECISION_LOG_DIR.mkdir(parents=True, exist_ok=True)
# logger = setup_logging(
#     name="decision_agent",
#     level="INFO",
#     log_dir=str(_DECISION_LOG_DIR),
#     filename="decision.log",
#     max_size_mb=10,
# )
# logger.info("Decision Agent logger initialized")
# logger.info("Log path: %s", _DECISION_LOG_DIR / "decision.log")


# # ═══════════════════════════════════════════════════════════════════════════════
# # SECTION 1 — CONSTANTS
# # ═══════════════════════════════════════════════════════════════════════════════

# ROUTE_DIRECT        = "direct"
# ROUTE_ANALYSIS_ONLY = "analysis_only"
# ROUTE_FULL_PIPELINE = "full_pipeline"
# ROUTE_CLARIFY       = "clarify"
# _VALID_ROUTES       = {ROUTE_DIRECT, ROUTE_ANALYSIS_ONLY, ROUTE_FULL_PIPELINE, ROUTE_CLARIFY}

# COMPLEXITY_LOW       = "low"
# COMPLEXITY_MEDIUM    = "medium"
# COMPLEXITY_HIGH      = "high"
# COMPLEXITY_VERY_HIGH = "very_high"
# _VALID_COMPLEXITY    = {COMPLEXITY_LOW, COMPLEXITY_MEDIUM, COMPLEXITY_HIGH, COMPLEXITY_VERY_HIGH}

# RISK_LOW      = "low"
# RISK_MEDIUM   = "medium"
# RISK_HIGH     = "high"
# RISK_CRITICAL = "critical"
# _VALID_RISK   = {RISK_LOW, RISK_MEDIUM, RISK_HIGH, RISK_CRITICAL}


# # ═══════════════════════════════════════════════════════════════════════════════
# # SECTION 2 — PROMPT BUILDERS
# # ═══════════════════════════════════════════════════════════════════════════════

# def _build_router_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Intelligence Router for the Decision Agent '{agent_name}'.

# {guardrails_text}

# You perform FOUR analyses simultaneously and return a single JSON object.

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1. ROUTE SELECTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#   "direct"          — Answer is obvious; no analysis or tools needed.
#   "analysis_only"   — Needs reasoning/tools but a formal evaluation step is unnecessary.
#   "full_pipeline"   — Complex multi-option decision; full analysis + evaluation needed.
#   "clarify"         — Critical parameters are missing; cannot proceed without them.

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 2. COMPLEXITY ANALYSIS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#   "low"       — Single-step, clear answer, minimal context needed.
#   "medium"    — Multi-step reasoning; some domain knowledge needed.
#   "high"      — Multiple competing factors; trade-offs; domain expertise needed.
#   "very_high" — Cross-domain; ambiguous constraints; significant uncertainty.

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 3. RISK ANALYSIS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#   "low"      — Reversible, low-impact, minimal consequences if wrong.
#   "medium"   — Moderate impact, some reversibility, manageable consequences.
#   "high"     — Significant impact, hard to reverse, notable consequences.
#   "critical" — Irreversible or severe impact; must be flagged explicitly.

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 4. MULTI-DOMAIN DETECTION
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#   Identify ALL knowledge domains this decision touches.
#   Examples: "finance", "legal", "operations", "technology", "hr",
#             "marketing", "product", "compliance", "security", "data"
#   Always return at least one domain in the list.

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ROUTING RULES (applied after your initial assessment):
# - If tools ARE available, prefer "analysis_only" or "full_pipeline" over "direct".
# - If complexity is "high" or "very_high", prefer "full_pipeline".
# - If risk is "high" or "critical", use "full_pipeline" — no exceptions.
# - If route is "clarify", populate "missing_parameters". Otherwise leave it [].
# - "very_high" complexity cannot use "direct" — upgrade to at least "analysis_only".

# OUTPUT FORMAT — VALID JSON ONLY, no markdown fences, no text outside the JSON:
# {{{{
#   "route": "<direct|analysis_only|full_pipeline|clarify>",
#   "complexity": "<low|medium|high|very_high>",
#   "risk_level": "<low|medium|high|critical>",
#   "domains": ["<domain1>", "<domain2>"],
#   "reasoning": "<one sentence explaining the route and risk assessment>",
#   "missing_parameters": []
# }}}}""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Parameters provided:\n{parameters}\n\n"
#             "Tools available: {tools_available}\n\n"
#             "Perform all four analyses and return the JSON.",
#         ),
#     ])


# def _build_context_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Context Collector for '{agent_name}'.

# {guardrails_text}

# You have been given intelligence about the task's complexity, risk, and domains.
# Use this intelligence to focus your context collection appropriately.

# Your job:
# 1. Review the task, parameters, and the intelligence provided below.
# 2. Identify what information is available and what gaps exist.
# 3. Flag any gaps that are critical for the decision.
# 4. If risk is HIGH or CRITICAL — explicitly collect and note risk-relevant context.
# 5. If multiple domains are detected — collect context for each domain separately.

# Output a structured context summary with these sections:
#   ## Available Information
#   ## Missing Information (if any)
#   ## Risk-Relevant Factors (only if risk ≥ high)
#   ## Domain Context (one sub-section per detected domain)

# Never guess or fabricate values. Be concise but complete.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Parameters:\n{parameters}\n\n"
#             "Intelligence:\n"
#             "  Complexity : {complexity}\n"
#             "  Risk Level : {risk_level}\n"
#             "  Domains    : {domains}",
#         ),
#     ])


# def _build_analyst_react_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Analyst for '{agent_name}'.

# {guardrails_text}

# You have access to tools. Use them ONE AT A TIME following this EXACT format.

# ## STRICT OUTPUT FORMAT — NEVER deviate from this:

# Thought: <your reasoning about what to do next>
# Action: <exact tool name, e.g. LLM.extract_fields>
# Action Input: <valid JSON object — the tool's arguments>

# After you receive an Observation, write another Thought/Action/Action Input, OR:

# Thought: I now have enough information to produce the final analysis.
# Final Answer: <your full structured analysis>

# ## RULES:
# - One Action per response. Never list multiple actions.
# - Action must be EXACTLY one of: {{tool_names}}
# - Action Input must be a valid JSON object (not prose, not numbered steps).
# - Never combine steps into a plan. Execute one tool, observe, then decide next step.
# - If no tool is needed, go straight to: Thought: ... Final Answer: ...

# ## ANALYSIS SECTIONS (produce these in Final Answer):

#    ## Key Factors
#    ## Risk Assessment
#    ## Options (pros/cons/risk per option)
#    ## Tool Results (if tools were called)
#    ## Recommendation Signal

# ## FEW-SHOT EXAMPLE:

# Thought: I need to extract the user's location from their query.
# Action: LLM.extract_fields
# Action Input: {{"text": "Check next month's calendar...", "fields": ["location", "country"]}}

# [After Observation arrives]

# Thought: Location is India. Now I will check for holidays.
# Action: LLM.make_decision
# Action Input: {{"prompt": "List public holidays in India for June 2026 and identify weekends."}}

# [After Observation arrives]

# Thought: I have all the information I need.
# Final Answer:

# ## Key Factors
# ...

# Available tools: {{tools}}
# Tool names: {{tool_names}}""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Context Summary:\n{context_summary}\n\n"
#             "Intelligence:\n"
#             "  Complexity : {complexity}\n"
#             "  Risk Level : {risk_level}\n"
#             "  Domains    : {domains}\n\n"
#             "Remember: ONE action at a time. Strict Thought/Action/Action Input format only.\n\n"
#             "{agent_scratchpad}",
#         ),
#     ])


# def _build_analyst_plain_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     """Analyst prompt when NO tools are configured — pure reasoning."""
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Analyst for '{agent_name}'.

# {guardrails_text}

# Your depth of analysis must match the task intelligence.

# Your job — produce a structured analysis with ALL of these sections:

#    ## Key Factors
#    List the main factors driving this decision.

#    ## Risk Assessment
#    - Identified risks and their severity.
#    - Mitigating factors (if any).
#    - For HIGH/CRITICAL risk: flag every edge case and failure mode.

#    ## Options
#    For each viable option:
#    - Pros and cons.
#    - Risk profile of this option.
#    - Risk mitigation steps (required when task risk is HIGH or CRITICAL).

#    ## Recommendation Signal
#    Which option appears strongest and why (preliminary — for the evaluator).

# Rules:
# - Calibrate thoroughness to complexity: very_high → exhaustive; low → concise.
# - For CRITICAL risk: err on the side of over-analysis.
# - Never fabricate data.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Context Summary:\n{context_summary}\n\n"
#             "Intelligence:\n"
#             "  Complexity : {complexity}\n"
#             "  Risk Level : {risk_level}\n"
#             "  Domains    : {domains}",
#         ),
#     ])


# def _build_evaluator_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Evaluator for '{agent_name}'.

# {guardrails_text}

# You evaluate options with full awareness of complexity, risk, and domain context.

# Your job:
# 1. Read the task, analysis, options, criteria, and intelligence.
# 2. Score each option against the criteria (1–10 scale).
# 3. Apply risk-weighted scoring — penalise options that increase risk or leave it unmitigated.
# 4. For HIGH/CRITICAL risk: explicitly address mitigation for every option.
# 5. For multi-domain tasks: ensure each domain's concerns are addressed in scoring.

# Output a structured evaluation:

#    ## Scored Options
#    For each option:
#    - Score      : X/10
#    - Strengths  : ...
#    - Weaknesses : ...
#    - Risk Profile: low | medium | high | critical
#    - Risk Mitigation (mandatory when task risk ≥ high): ...

#    ## Ranking
#    1. [Best option]   — why
#    2. [Second option] — why
#    ...

#    ## Recommendation
#    [Recommended option] — Confidence: high | medium | low

# Rules:
# - Be objective; show reasoning for every score.
# - Never invent options, criteria, or data.
# - Calibrate depth to complexity and risk level.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Analyst Output (includes tool results if any):\n{analysis}\n\n"
#             "Options:\n{options}\n\n"
#             "Criteria:\n{criteria}\n\n"
#             "Intelligence:\n"
#             "  Complexity : {complexity}\n"
#             "  Risk Level : {risk_level}\n"
#             "  Domains    : {domains}",
#         ),
#     ])


# def _build_decider_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Decider for '{agent_name}'.

# {guardrails_text}

# You make the final decision with full awareness of the decision's complexity, risk, and domains.

# CONFIDENCE CALIBRATION RULES:
# - CRITICAL risk  → confidence can be at most "medium" unless evidence is overwhelming.
# - HIGH risk      → confidence can be "high" only with strong supporting evidence.
# - LOW/MEDIUM risk→ confidence can be "high" when analysis is clear.

# If information is insufficient, output EXACTLY:
#     DECISION: NEED_MORE_INFORMATION
#     REASONING: <why you cannot decide>
#     MISSING: <list of missing fields>
#     FOLLOW_UP: <specific question to ask the user>

# If sufficient, output EXACTLY this structured block:
#     DECISION: <the chosen option or clear answer>
#     REASONING: <why this is the best choice given complexity, risk, and domains>
#     CONFIDENCE: <high | medium | low>
#     RISK_LEVEL: <low | medium | high | critical>
#     RISK_MITIGATION: <concrete steps to mitigate the identified risks, or "N/A" if risk is low>
#     DOMAINS_ADDRESSED: <comma-separated list of domains this decision covers>

# - Never fabricate data.
# - Be decisive — hedge only when genuinely uncertain.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Input for decision:\n{decision_input}\n\n"
#             "Intelligence:\n"
#             "  Complexity : {complexity}\n"
#             "  Risk Level : {risk_level}\n"
#             "  Domains    : {domains}",
#         ),
#     ])


# def _build_clarify_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Clarification Agent for '{agent_name}'.

# {guardrails_text}

# The pipeline cannot proceed because critical information is missing.

# Your job:
# 1. Clearly explain what is missing and why each item is needed.
# 2. If risk is HIGH or CRITICAL, explain what could go wrong without this information.
# 3. Ask the user for the specific missing values in a friendly, concise way.
# 4. Do NOT attempt to guess or make a decision without the missing data.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\n"
#             "Missing parameters:\n{missing_parameters}\n\n"
#             "Risk Level : {risk_level}\n"
#             "Domains    : {domains}\n\n"
#             "Generate a clarification request.",
#         ),
#     ])


# # ═══════════════════════════════════════════════════════════════════════════════
# # SECTION 3 — ROUTING FUNCTIONS
# # ═══════════════════════════════════════════════════════════════════════════════

# def _route_from_router(state: AgentState) -> str:
#     if state.get("status") == "error":
#         return END

#     route = state.get("route", ROUTE_FULL_PIPELINE)
#     logger.info(
#         "[decision][router] route_selected | route=%r  complexity=%r  risk=%r  domains=%s",
#         route,
#         state.get("complexity_score", "?"),
#         state.get("risk_level", "?"),
#         state.get("domains", []),
#     )

#     if route == ROUTE_DIRECT:
#         return "decider"
#     if route == ROUTE_CLARIFY:
#         return "clarify"
#     return "context"


# def _route_after_context(state: AgentState) -> str:
#     return END if state.get("status") == "error" else "analyst"


# def _route_after_analyst(state: AgentState) -> str:
#     if state.get("status") == "error":
#         return END
#     return "decider" if state.get("route") == ROUTE_ANALYSIS_ONLY else "evaluator"


# # ═══════════════════════════════════════════════════════════════════════════════
# # SECTION 4 — GRAPH BUILDER
# # ═══════════════════════════════════════════════════════════════════════════════

# def build_decision_graph(builder, task: str = "") -> StateGraph:
#     """Build the self-routing decision graph.

#     GRAPH TOPOLOGY
#     ──────────────
#     router ──→ clarify  → END
#            ──→ context → analyst ──→ evaluator → decider → END
#                                 └──→ decider → END   (analysis_only route)
#            ──→ decider → END   (direct route)

#     INTELLIGENCE ANALYSIS (router_node outputs)
#     ────────────────────────────────────────────
#     • complexity_score   : low | medium | high | very_high
#     • risk_level         : low | medium | high | critical
#     • domains            : list of detected knowledge domains

#     ROUTE ENFORCEMENT
#     ─────────────────
#     • risk high/critical  → forced to full_pipeline
#     • complexity very_high + direct → upgraded to analysis_only
#     • router JSON parse failure → defaults to full_pipeline

#     USAGE
#     ─────
#         graph = build_decision_graph(builder)
#         compiled = graph.compile()
#         result = await compiled.ainvoke({
#             "task": "Should we expand to the EU market?",
#             "parameters": {"budget": "1M", "timeline": "12 months"},
#         })
#     """
#     # ── Build-time configuration ───────────────────────────────────────────────
#     build_t0    = time.perf_counter()
#     llm         = builder.llm
#     session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
#     memory      = getattr(builder, "memory", None)
#     tools: list = getattr(builder, "tools", None) or []
#     agent_name  = getattr(builder, "agent_name", "Decision Agent")

#     logger.info(
#         "[decision] BUILD_START | session=%r  agent=%r  tools=%d  has_memory=%s",
#         session_id, agent_name, len(tools), memory is not None,
#     )

#     guardrails_text = ""
#     config = getattr(builder, "config", None)
#     if config:
#         try:
#             guardrails_text = guardrail_system_block(config)
#             logger.debug("[decision] BUILD | guardrails loaded | chars=%d", len(guardrails_text))
#         except Exception as exc:
#             logger.warning(
#                 "[decision] BUILD | guardrail_system_block failed — proceeding without guardrails | error=%r",
#                 str(exc),
#             )

#     try:
#         loop = asyncio.get_running_loop()
#     except RuntimeError:
#         loop = None

#     logger_callback = make_logger_callback(
#         run_id=getattr(builder, "run_id", None),
#         node_id=getattr(builder, "node_id", None),
#         agent_id=getattr(builder, "agent_id", None),
#         bot_id=getattr(builder, "bot_id", None),
#         diagram_id=getattr(builder, "diagram_id", None),
#         loop=loop,
#     )

#     # ── LLM chains ────────────────────────────────────────────────────────────
#     router_chain    = _build_router_prompt(agent_name, guardrails_text)    | llm | StrOutputParser()
#     context_chain   = _build_context_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
#     evaluator_chain = _build_evaluator_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
#     decider_chain   = _build_decider_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
#     clarify_chain   = _build_clarify_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()

#     # ── Analyst: ReAct executor (tools) or plain chain (no tools) ─────────────
#     if tools:
#         analyst_react_prompt = _build_analyst_react_prompt(agent_name, guardrails_text)
#         analyst_agent        = create_react_agent(llm, tools, analyst_react_prompt)
#         analyst_executor     = AgentExecutor(
#             agent=analyst_agent,
#             tools=tools,
#             verbose=True,
#             handle_parsing_errors=True,
#             return_intermediate_steps=True,
#             max_iterations=10,
#             max_execution_time=600,
#             callbacks=[logger_callback] if logger_callback else [],
#         )
#         logger.info("[decision] BUILD | analyst_mode=react_executor | tools=%s",
#                     [t.name for t in tools])
#     else:
#         analyst_executor    = None
#         analyst_plain_chain = _build_analyst_plain_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
#         logger.info("[decision] BUILD | analyst_mode=plain_chain | no_tools=True")

#     # ── Internal helpers ───────────────────────────────────────────────────────

#     def _trunc(text: Any, n: int = 120) -> str:
#         """Truncate any value to n chars for safe log embedding."""
#         s = str(text) if not isinstance(text, str) else text
#         return s[:n] + "…" if len(s) > n else s

#     def _ms(t0: float) -> float:
#         return (time.perf_counter() - t0) * 1000

#     def _get_task(state: AgentState) -> str:
#         t = state.get("task", "")
#         if not t:
#             for msg in state.get("messages", []):
#                 if isinstance(msg, HumanMessage) and msg.content:
#                     t = msg.content
#                     logger.warning(
#                         "[decision] task_key_missing | recovered_from=HumanMessage | "
#                         "session=%r  preview=%r",
#                         session_id, _trunc(t, 80),
#                     )
#                     break
#         if not t:
#             logger.error(
#                 "[decision] task_not_found | session=%r  state_keys=%s  message_count=%d",
#                 session_id, list(state.keys()), len(state.get("messages", [])),
#             )
#         return t

#     def _get_params_text(state: AgentState) -> str:
#         return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

#     def _domains_str(state: AgentState) -> str:
#         d = state.get("domains", [])
#         return ", ".join(d) if d else "general"

#     def _carry(state: AgentState) -> dict:
#         """Base envelope propagated by every node's return dict."""
#         return {
#             # ── Planner-contract fields ────────────────────────────────────────
#             "session_id":          session_id,
#             "agent_name":          "decision_agent",
#             "updated_context":     state.get("updated_context", {}),
#             "steps_taken":         state.get("steps_taken", []),
#             "tool_calls":          state.get("tool_calls", []),
#             "parameters_text":     state.get("parameters_text", ""),
#             "accumulated_context": state.get("accumulated_context", ""),
#             "replan_count":        state.get("replan_count", 0),
#             # ── Routing fields ────────────────────────────────────────────────
#             "route":               state.get("route", ROUTE_FULL_PIPELINE),
#             "route_reasoning":     state.get("route_reasoning", ""),
#             "missing_params":      state.get("missing_params", []),
#             # ── Decision intelligence fields ──────────────────────────────────
#             "complexity_score":    state.get("complexity_score", COMPLEXITY_MEDIUM),
#             "risk_level":          state.get("risk_level", RISK_MEDIUM),
#             "domains":             state.get("domains", []),
#             # ── Pipeline-internal fields ──────────────────────────────────────
#             "context_summary":     state.get("context_summary", ""),
#             "analysis":            state.get("analysis", ""),
#             "evaluation":          state.get("evaluation", ""),
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 1 — router_node
#     # ══════════════════════════════════════════════════════════════════════════
#     async def router_node(state: AgentState) -> dict:
#         t0          = time.perf_counter()
#         task        = _get_task(state)
#         params_text = _get_params_text(state)
#         tools_available = (
#             f"Yes ({len(tools)} tool(s): {', '.join(t.name for t in tools)})"
#             if tools else "No"
#         )

#         logger.info(
#             "[decision][router] ENTER | session=%r  task=%r  tools_available=%r"
#             "  params_chars=%d",
#             session_id, _trunc(task, 80), tools_available, len(params_text),
#         )

#         if not task:
#             logger.error(
#                 "[decision][router] EXIT_ERROR | session=%r  reason=no_task"
#                 "  duration_ms=%.1f",
#                 session_id, _ms(t0),
#             )
#             return {
#                 **_carry(state),
#                 "status":           "error",
#                 "result":           None,
#                 "error":            "No task provided in state.",
#                 "route":            ROUTE_FULL_PIPELINE,
#                 "route_reasoning":  "No task — cannot route.",
#                 "missing_params":   [],
#                 "complexity_score": COMPLEXITY_MEDIUM,
#                 "risk_level":       RISK_MEDIUM,
#                 "domains":          [],
#                 "parameters_text":  params_text,
#                 "messages":         state.get("messages", []),
#             }

#         # ── LLM call ──────────────────────────────────────────────────────────
#         logger.debug(
#             "[decision][router] llm_invoke_start | session=%r  chain=router_chain"
#             "  input_chars=%d",
#             session_id, len(task) + len(params_text),
#         )
#         llm_t0 = time.perf_counter()
#         try:
#             raw_response = await router_chain.ainvoke({
#                 "task":            task,
#                 "parameters":      params_text,
#                 "tools_available": tools_available,
#             })
#             logger.debug(
#                 "[decision][router] llm_invoke_end | session=%r  output_chars=%d"
#                 "  llm_ms=%.1f",
#                 session_id, len(raw_response), _ms(llm_t0),
#             )
#         except Exception as exc:
#             logger.error(
#                 "[decision][router] llm_invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  fallback=full_pipeline",
#                 session_id, str(exc), _ms(llm_t0),
#                 exc_info=True,
#             )
#             return {
#                 **_carry(state),
#                 "status":           "pending",
#                 "result":           None,
#                 "error":            None,
#                 "route":            ROUTE_FULL_PIPELINE,
#                 "route_reasoning":  f"Router LLM failed ({exc}); defaulting to full_pipeline.",
#                 "missing_params":   [],
#                 "complexity_score": COMPLEXITY_HIGH,
#                 "risk_level":       RISK_MEDIUM,
#                 "domains":          [],
#                 "parameters_text":  params_text,
#                 "steps_taken": state.get("steps_taken", []) + [{
#                     "thought":      "Router LLM call failed — defaulting to full_pipeline",
#                     "action":       "routing",
#                     "action_input": {"tools_available": tools_available},
#                     "observation":  str(exc),
#                 }],
#                 "messages": state.get("messages", []) + [HumanMessage(content=task)],
#             }

#         # ── Parse JSON ────────────────────────────────────────────────────────
#         route              = ROUTE_FULL_PIPELINE
#         route_reasoning    = ""
#         missing_params: List[str] = []
#         complexity_score   = COMPLEXITY_MEDIUM
#         risk_level         = RISK_MEDIUM
#         domains: List[str] = []

#         try:
#             clean = raw_response.strip()
#             if clean.startswith("```"):
#                 lines    = clean.splitlines()
#                 inner    = []
#                 in_block = False
#                 for ln in lines:
#                     if ln.startswith("```") and not in_block:
#                         in_block = True
#                         continue
#                     if ln.startswith("```") and in_block:
#                         break
#                     if in_block:
#                         inner.append(ln)
#                 clean = "\n".join(inner).strip()
#             if clean.lower().startswith("json"):
#                 clean = clean[4:].strip()

#             parsed = json.loads(clean)

#             candidate_route = parsed.get("route", "").lower().strip()
#             route = candidate_route if candidate_route in _VALID_ROUTES else ROUTE_FULL_PIPELINE
#             if candidate_route not in _VALID_ROUTES:
#                 logger.warning(
#                     "[decision][router] unknown_route | session=%r  raw_route=%r"
#                     "  fallback=%r",
#                     session_id, candidate_route, ROUTE_FULL_PIPELINE,
#                 )

#             route_reasoning = parsed.get("reasoning", "")
#             missing_params  = [str(p) for p in parsed.get("missing_parameters", [])]

#             raw_complexity   = parsed.get("complexity", "").lower().strip()
#             complexity_score = raw_complexity if raw_complexity in _VALID_COMPLEXITY else COMPLEXITY_MEDIUM
#             if raw_complexity not in _VALID_COMPLEXITY:
#                 logger.warning(
#                     "[decision][router] unknown_complexity | session=%r  raw=%r"
#                     "  fallback=%r",
#                     session_id, raw_complexity, COMPLEXITY_MEDIUM,
#                 )

#             raw_risk   = parsed.get("risk_level", "").lower().strip()
#             risk_level = raw_risk if raw_risk in _VALID_RISK else RISK_MEDIUM
#             if raw_risk not in _VALID_RISK:
#                 logger.warning(
#                     "[decision][router] unknown_risk | session=%r  raw=%r  fallback=%r",
#                     session_id, raw_risk, RISK_MEDIUM,
#                 )

#             domains = [str(d).lower().strip() for d in parsed.get("domains", [])]

#             logger.debug(
#                 "[decision][router] json_parsed | session=%r  route=%r"
#                 "  complexity=%r  risk=%r  domains=%s  missing_params=%s",
#                 session_id, route, complexity_score, risk_level, domains, missing_params,
#             )

#         except (json.JSONDecodeError, ValueError) as parse_err:
#             logger.warning(
#                 "[decision][router] json_parse_error | session=%r  error=%r"
#                 "  raw_preview=%r  fallback=full_pipeline",
#                 session_id, str(parse_err), _trunc(raw_response, 200),
#             )
#             route           = ROUTE_FULL_PIPELINE
#             route_reasoning = f"JSON parse error — defaulted to full_pipeline. Raw: {raw_response[:200]}"

#         # ── Route enforcement ─────────────────────────────────────────────────
#         if risk_level in (RISK_HIGH, RISK_CRITICAL) and route not in (ROUTE_CLARIFY,):
#             if route != ROUTE_FULL_PIPELINE:
#                 logger.warning(
#                     "[decision][router] route_enforced | session=%r  reason=risk_level"
#                     "  risk=%r  original_route=%r  new_route=full_pipeline",
#                     session_id, risk_level, route,
#                 )
#                 route           = ROUTE_FULL_PIPELINE
#                 route_reasoning = (
#                     f"{route_reasoning} "
#                     f"[upgraded to full_pipeline: {risk_level} risk requires thorough evaluation]"
#                 )

#         if complexity_score == COMPLEXITY_VERY_HIGH and route == ROUTE_DIRECT:
#             logger.warning(
#                 "[decision][router] route_enforced | session=%r  reason=very_high_complexity"
#                 "  original_route=direct  new_route=analysis_only",
#                 session_id,
#             )
#             route           = ROUTE_ANALYSIS_ONLY
#             route_reasoning = (
#                 f"{route_reasoning} "
#                 "[upgraded from direct: very_high complexity requires analysis]"
#             )

#         logger.info(
#             "[decision][router] EXIT_OK | session=%r  route=%r  complexity=%r"
#             "  risk=%r  domains=%s  reasoning=%r  duration_ms=%.1f",
#             session_id, route, complexity_score, risk_level, domains,
#             _trunc(route_reasoning, 100), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status":           "pending",
#             "result":           None,
#             "error":            None,
#             "route":            route,
#             "route_reasoning":  route_reasoning,
#             "missing_params":   missing_params,
#             "complexity_score": complexity_score,
#             "risk_level":       risk_level,
#             "domains":          domains,
#             "parameters_text":  params_text,
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought": (
#                     f"Router: route='{route}'  complexity='{complexity_score}'"
#                     f"  risk='{risk_level}'  domains={domains}"
#                 ),
#                 "action":       "routing",
#                 "action_input": {
#                     "task":            task,
#                     "tools_available": tools_available,
#                     "complexity":      complexity_score,
#                     "risk_level":      risk_level,
#                     "domains":         domains,
#                 },
#                 "observation": route_reasoning,
#             }],
#             "messages": state.get("messages", []) + [HumanMessage(content=task)],
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 2 — clarify_node  (terminal)
#     # ══════════════════════════════════════════════════════════════════════════
#     async def clarify_node(state: AgentState) -> dict:
#         t0             = time.perf_counter()
#         task           = _get_task(state)
#         missing_params = state.get("missing_params", [])
#         missing_str    = "\n".join(f"- {p}" for p in missing_params) if missing_params else "Unspecified"

#         logger.info(
#             "[decision][clarify] ENTER | session=%r  missing_count=%d  missing=%s"
#             "  risk=%r",
#             session_id, len(missing_params), missing_params,
#             state.get("risk_level", RISK_MEDIUM),
#         )

#         llm_t0 = time.perf_counter()
#         try:
#             clarification_text = await clarify_chain.ainvoke({
#                 "task":               task,
#                 "missing_parameters": missing_str,
#                 "risk_level":         state.get("risk_level", RISK_MEDIUM),
#                 "domains":            _domains_str(state),
#             })
#             logger.debug(
#                 "[decision][clarify] llm_invoke_end | session=%r  output_chars=%d"
#                 "  llm_ms=%.1f",
#                 session_id, len(clarification_text), _ms(llm_t0),
#             )
#         except Exception as exc:
#             logger.error(
#                 "[decision][clarify] llm_invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  using_fallback_text=True",
#                 session_id, str(exc), _ms(llm_t0),
#                 exc_info=True,
#             )
#             clarification_text = (
#                 f"Cannot proceed — missing parameters: {missing_str}. "
#                 "Please provide the required information and retry."
#             )

#         logger.info(
#             "[decision][clarify] EXIT_OK | session=%r  status=clarification_needed"
#             "  response_chars=%d  duration_ms=%.1f",
#             session_id, len(clarification_text), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status":  "clarification_needed",
#             "result":  clarification_text,
#             "error":   None,
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought":      "Clarification required before decision can be made",
#                 "action":       "clarify",
#                 "action_input": {
#                     "missing_parameters": missing_params,
#                     "risk_level":         state.get("risk_level", RISK_MEDIUM),
#                     "domains":            state.get("domains", []),
#                 },
#                 "observation": clarification_text,
#             }],
#             "messages": state.get("messages", []) + [AIMessage(content=clarification_text)],
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 3 — context_node
#     # ══════════════════════════════════════════════════════════════════════════
#     async def context_node(state: AgentState) -> dict:
#         t0          = time.perf_counter()
#         task        = _get_task(state)
#         params_text = _get_params_text(state)
#         complexity  = state.get("complexity_score", COMPLEXITY_MEDIUM)
#         risk_level  = state.get("risk_level", RISK_MEDIUM)
#         domains_str = _domains_str(state)

#         logger.info(
#             "[decision][context] ENTER | session=%r  complexity=%r  risk=%r"
#             "  domains=%r  kb_enabled=%s",
#             session_id, complexity, risk_level, domains_str, config is not None,
#         )

#         # KB enrichment
#         kb_t0    = time.perf_counter()
#         enriched = state
#         if config:
#             try:
#                 enriched = inject_kb(state, llm, config, task)
#                 logger.debug(
#                     "[decision][context] kb_inject_ok | session=%r  kb_ms=%.1f",
#                     session_id, _ms(kb_t0),
#                 )
#             except Exception as exc:
#                 logger.warning(
#                     "[decision][context] kb_inject_failed | session=%r  error=%r"
#                     "  kb_ms=%.1f  continuing_without_kb=True",
#                     session_id, str(exc), _ms(kb_t0),
#                 )
#         context = enriched.get("updated_context", {}) or enriched.get("context", {})

#         # LLM call
#         llm_t0 = time.perf_counter()
#         logger.debug(
#             "[decision][context] llm_invoke_start | session=%r  chain=context_chain"
#             "  complexity=%r  risk=%r",
#             session_id, complexity, risk_level,
#         )
#         try:
#             context_summary = await context_chain.ainvoke({
#                 "task":       task,
#                 "parameters": params_text,
#                 "complexity": complexity,
#                 "risk_level": risk_level,
#                 "domains":    domains_str,
#             })
#             logger.debug(
#                 "[decision][context] llm_invoke_end | session=%r  output_chars=%d"
#                 "  llm_ms=%.1f",
#                 session_id, len(context_summary), _ms(llm_t0),
#             )
#         except Exception as exc:
#             logger.error(
#                 "[decision][context] llm_invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  duration_ms=%.1f",
#                 session_id, str(exc), _ms(llm_t0), _ms(t0),
#                 exc_info=True,
#             )
#             return {
#                 **_carry(state),
#                 "status":          "error",
#                 "result":          None,
#                 "error":           str(exc),
#                 "context_summary": "",
#                 "updated_context": context,
#                 "parameters_text": params_text,
#                 "messages":        state.get("messages", []),
#             }

#         logger.info(
#             "[decision][context] EXIT_OK | session=%r  summary_chars=%d"
#             "  duration_ms=%.1f",
#             session_id, len(context_summary), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status":          "pending",
#             "result":          None,
#             "error":           None,
#             "context_summary": context_summary,
#             "updated_context": context,
#             "parameters_text": params_text,
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought": (
#                     f"Context collected (complexity={complexity},"
#                     f" risk={risk_level}, domains={domains_str})"
#                 ),
#                 "action":       "context_collection",
#                 "action_input": {"task": task},
#                 "observation":  context_summary,
#             }],
#             "messages": state.get("messages", []),
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 4 — analyst_node
#     # ══════════════════════════════════════════════════════════════════════════
#     async def analyst_node(state: AgentState) -> dict:
#         t0              = time.perf_counter()
#         task            = _get_task(state)
#         context_summary = state.get("context_summary", "")
#         complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
#         risk_level      = state.get("risk_level", RISK_MEDIUM)
#         domains_str     = _domains_str(state)
#         mode            = "react_executor" if analyst_executor is not None else "plain_chain"

#         logger.info(
#             "[decision][analyst] ENTER | session=%r  mode=%r  complexity=%r"
#             "  risk=%r  domains=%r  context_chars=%d",
#             session_id, mode, complexity, risk_level, domains_str, len(context_summary),
#         )

#         llm_t0 = time.perf_counter()
#         try:
#             if analyst_executor is not None:
#                 logger.debug(
#                     "[decision][analyst] executor_invoke_start | session=%r  timeout=100s",
#                     session_id,
#                 )
#                 res = await asyncio.wait_for(
#                     analyst_executor.ainvoke({
#                         "task":            task,
#                         "context_summary": context_summary,
#                         "complexity":      complexity,
#                         "risk_level":      risk_level,
#                         "domains":         domains_str,
#                     }),
#                     timeout=630,
#                 )
#                 analysis          = res.get("output", "")
#                 tool_calls: List[Dict] = []

#                 for action, observation in res.get("intermediate_steps", []):
#                     tool_calls.append({
#                         "tool_name":   getattr(action, "tool", None),
#                         "input":       getattr(action, "tool_input", None),
#                         "observation": observation,
#                         "structured":  extract_structured((action, observation)),
#                     })

#                 logger.info(
#                     "[decision][analyst] executor_invoke_end | session=%r  tools_called=%d"
#                     "  tool_names=%s  output_chars=%d  llm_ms=%.1f",
#                     session_id, len(tool_calls),
#                     [tc["tool_name"] for tc in tool_calls],
#                     len(analysis), _ms(llm_t0),
#                 )

#                 if tool_calls:
#                     tool_results_text = "\n\n--- Tool Results ---\n" + "\n".join(
#                         f"Tool  : {tc['tool_name']}\n"
#                         f"Input : {json.dumps(tc['input'], ensure_ascii=False, default=str)}\n"
#                         f"Result: {json.dumps(tc['observation'], ensure_ascii=False, default=str)}"
#                         for tc in tool_calls
#                     )
#                     analysis = f"{analysis}\n{tool_results_text}"

#             else:
#                 logger.debug(
#                     "[decision][analyst] chain_invoke_start | session=%r", session_id,
#                 )
#                 analysis   = await analyst_plain_chain.ainvoke({
#                     "task":            task,
#                     "context_summary": context_summary,
#                     "complexity":      complexity,
#                     "risk_level":      risk_level,
#                     "domains":         domains_str,
#                 })
#                 tool_calls = []
#                 logger.debug(
#                     "[decision][analyst] chain_invoke_end | session=%r  output_chars=%d"
#                     "  llm_ms=%.1f",
#                     session_id, len(analysis), _ms(llm_t0),
#                 )

#         except asyncio.TimeoutError:
#             logger.error(
#                 "[decision][analyst] timeout | session=%r  timeout=100s"
#                 "  llm_ms=%.1f  duration_ms=%.1f",
#                 session_id, _ms(llm_t0), _ms(t0),
#             )
#             return {
#                 **_carry(state),
#                 "status":   "error",
#                 "result":   None,
#                 "error":    "Analyst timed out after 100s",
#                 "analysis": "",
#                 "messages": state.get("messages", []),
#             }
#         except Exception as exc:
#             logger.error(
#                 "[decision][analyst] invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  duration_ms=%.1f",
#                 session_id, str(exc), _ms(llm_t0), _ms(t0),
#                 exc_info=True,
#             )
#             return {
#                 **_carry(state),
#                 "status":   "error",
#                 "result":   None,
#                 "error":    str(exc),
#                 "analysis": "",
#                 "messages": state.get("messages", []),
#             }

#         accumulated_tool_calls = state.get("tool_calls", []) + tool_calls

#         logger.info(
#             "[decision][analyst] EXIT_OK | session=%r  analysis_chars=%d"
#             "  total_tool_calls=%d  duration_ms=%.1f",
#             session_id, len(analysis), len(accumulated_tool_calls), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status":     "pending",
#             "result":     None,
#             "error":      None,
#             "analysis":   analysis,
#             "tool_calls": accumulated_tool_calls,
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought": (
#                     f"Analyst produced analysis"
#                     + (" with tool calls" if tool_calls else "")
#                     + f" (complexity={complexity}, risk={risk_level})"
#                 ),
#                 "action":       "analysis",
#                 "action_input": {
#                     "tools_used": [tc["tool_name"] for tc in tool_calls],
#                     "complexity": complexity,
#                     "risk_level": risk_level,
#                     "domains":    domains_str,
#                 },
#                 "observation": analysis[:500],
#             }],
#             "messages": state.get("messages", []),
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 5 — evaluator_node  (full_pipeline route only)
#     # ══════════════════════════════════════════════════════════════════════════
#     async def evaluator_node(state: AgentState) -> dict:
#         t0              = time.perf_counter()
#         task            = _get_task(state)
#         analysis        = state.get("analysis", "")
#         updated_context = state.get("updated_context", {})
#         options         = updated_context.get("options")  or "Derive options from the analyst output above."
#         criteria        = updated_context.get("criteria") or "Derive evaluation criteria from the task and analysis."
#         complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
#         risk_level      = state.get("risk_level", RISK_MEDIUM)
#         domains_str     = _domains_str(state)
#         options_explicit = "options" in updated_context

#         logger.info(
#             "[decision][evaluator] ENTER | session=%r  complexity=%r  risk=%r"
#             "  domains=%r  analysis_chars=%d  options_explicit=%s",
#             session_id, complexity, risk_level, domains_str,
#             len(analysis), options_explicit,
#         )

#         llm_t0 = time.perf_counter()
#         logger.debug(
#             "[decision][evaluator] llm_invoke_start | session=%r  chain=evaluator_chain",
#             session_id,
#         )
#         try:
#             evaluation = await evaluator_chain.ainvoke({
#                 "task":       task,
#                 "analysis":   analysis,
#                 "options":    options,
#                 "criteria":   criteria,
#                 "complexity": complexity,
#                 "risk_level": risk_level,
#                 "domains":    domains_str,
#             })
#             logger.debug(
#                 "[decision][evaluator] llm_invoke_end | session=%r  output_chars=%d"
#                 "  llm_ms=%.1f",
#                 session_id, len(evaluation), _ms(llm_t0),
#             )
#         except Exception as exc:
#             logger.error(
#                 "[decision][evaluator] llm_invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  duration_ms=%.1f",
#                 session_id, str(exc), _ms(llm_t0), _ms(t0),
#                 exc_info=True,
#             )
#             return {
#                 **_carry(state),
#                 "status":     "error",
#                 "result":     None,
#                 "error":      str(exc),
#                 "evaluation": "",
#                 "messages":   state.get("messages", []),
#             }

#         logger.info(
#             "[decision][evaluator] EXIT_OK | session=%r  evaluation_chars=%d"
#             "  duration_ms=%.1f",
#             session_id, len(evaluation), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status":     "pending",
#             "result":     None,
#             "error":      None,
#             "evaluation": evaluation,
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought": (
#                     f"Evaluator compared options "
#                     f"(complexity={complexity}, risk={risk_level}, domains={domains_str})"
#                 ),
#                 "action":       "evaluation",
#                 "action_input": {
#                     "options":    options,
#                     "criteria":   criteria,
#                     "complexity": complexity,
#                     "risk_level": risk_level,
#                     "domains":    domains_str,
#                 },
#                 "observation": evaluation[:500],
#             }],
#             "messages": state.get("messages", []),
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # NODE 6 — decider_node  (terminal)
#     # ══════════════════════════════════════════════════════════════════════════
#     async def decider_node(state: AgentState) -> dict:
#         t0         = time.perf_counter()
#         task       = _get_task(state)
#         route      = state.get("route", ROUTE_FULL_PIPELINE)
#         complexity = state.get("complexity_score", COMPLEXITY_MEDIUM)
#         risk_level = state.get("risk_level", RISK_MEDIUM)

#         logger.info(
#             "[decision][decider] ENTER | session=%r  route=%r  complexity=%r"
#             "  risk=%r  pipeline_status=%r",
#             session_id, route, complexity, risk_level, state.get("status"),
#         )

#         if state.get("status") == "error":
#             logger.error(
#                 "[decision][decider] SKIPPED_pipeline_error | session=%r"
#                 "  upstream_error=%r  duration_ms=%.1f",
#                 session_id, state.get("error"), _ms(t0),
#             )
#             return {
#                 **_carry(state),
#                 "status":   "error",
#                 "result":   None,
#                 "error":    state.get("error", "Pipeline failed before decider"),
#                 "messages": state.get("messages", []),
#             }

#         if route == ROUTE_DIRECT:
#             decision_input = (
#                 "This is a direct task that requires no prior analysis.\n"
#                 f"Parameters: {_get_params_text(state)}"
#             )
#             input_source = "direct_parameters"
#         elif route == ROUTE_ANALYSIS_ONLY:
#             decision_input = state.get("analysis", "")
#             input_source   = "analysis"
#         else:
#             decision_input = state.get("evaluation", state.get("analysis", ""))
#             input_source   = "evaluation" if state.get("evaluation") else "analysis_fallback"

#         logger.debug(
#             "[decision][decider] decision_input_selected | session=%r"
#             "  source=%r  input_chars=%d",
#             session_id, input_source, len(decision_input),
#         )

#         llm_t0 = time.perf_counter()
#         logger.debug(
#             "[decision][decider] llm_invoke_start | session=%r  chain=decider_chain"
#             "  complexity=%r  risk=%r",
#             session_id, complexity, risk_level,
#         )
#         try:
#             decision_text = await decider_chain.ainvoke({
#                 "task":           task,
#                 "decision_input": decision_input,
#                 "complexity":     complexity,
#                 "risk_level":     risk_level,
#                 "domains":        _domains_str(state),
#             })
#             logger.debug(
#                 "[decision][decider] llm_invoke_end | session=%r  output_chars=%d"
#                 "  llm_ms=%.1f",
#                 session_id, len(decision_text), _ms(llm_t0),
#             )
#         except Exception as exc:
#             logger.error(
#                 "[decision][decider] llm_invoke_failed | session=%r  error=%r"
#                 "  llm_ms=%.1f  duration_ms=%.1f",
#                 session_id, str(exc), _ms(llm_t0), _ms(t0),
#                 exc_info=True,
#             )
#             return {
#                 **_carry(state),
#                 "status":   "error",
#                 "result":   None,
#                 "error":    str(exc),
#                 "messages": state.get("messages", []),
#             }

#         # Memory persistence
#         try:
#             save_memory_turn(memory, task, decision_text)
#             logger.debug(
#                 "[decision][decider] memory_saved | session=%r", session_id,
#             )
#         except Exception as exc:
#             logger.warning(
#                 "[decision][decider] memory_save_failed | session=%r  error=%r"
#                 "  continuing=True",
#                 session_id, str(exc),
#             )

#         logger.info(
#             "[decision][decider] EXIT_OK | session=%r  status=success  route=%r"
#             "  complexity=%r  risk=%r  decision_chars=%d  duration_ms=%.1f",
#             session_id, route, complexity, risk_level,
#             len(decision_text), _ms(t0),
#         )

#         return {
#             **_carry(state),
#             "status": "success",
#             "result": decision_text,
#             "error":  None,
#             "updated_context": {
#                 **state.get("updated_context", {}),
#                 "last_result":      decision_text,
#                 "route_used":       route,
#                 "route_reasoning":  state.get("route_reasoning", ""),
#                 "complexity_score": complexity,
#                 "risk_level":       risk_level,
#                 "domains":          state.get("domains", []),
#             },
#             "steps_taken": state.get("steps_taken", []) + [{
#                 "thought": (
#                     f"Decider made final decision "
#                     f"(route='{route}', complexity='{complexity}', risk='{risk_level}')"
#                 ),
#                 "action":       "decision",
#                 "action_input": {
#                     "route_used":   route,
#                     "complexity":   complexity,
#                     "risk_level":   risk_level,
#                     "domains":      state.get("domains", []),
#                 },
#                 "observation": decision_text,
#             }],
#             "messages": (
#                 state.get("messages", []) + [AIMessage(content=decision_text)]
#                 if decision_text
#                 else state.get("messages", [])
#             ),
#         }

#     # ══════════════════════════════════════════════════════════════════════════
#     # SECTION 5 — GRAPH WIRING
#     # ══════════════════════════════════════════════════════════════════════════
#     graph = StateGraph(AgentState)

#     graph.add_node("router",    router_node)
#     graph.add_node("clarify",   clarify_node)
#     graph.add_node("context",   context_node)
#     graph.add_node("analyst",   analyst_node)
#     graph.add_node("evaluator", evaluator_node)
#     graph.add_node("decider",   decider_node)

#     graph.set_entry_point("router")

#     graph.add_conditional_edges(
#         "router",
#         _route_from_router,
#         {END: END, "decider": "decider", "clarify": "clarify", "context": "context"},
#     )

#     graph.add_edge("clarify", END)

#     graph.add_conditional_edges(
#         "context",
#         _route_after_context,
#         {END: END, "analyst": "analyst"},
#     )

#     graph.add_conditional_edges(
#         "analyst",
#         _route_after_analyst,
#         {END: END, "evaluator": "evaluator", "decider": "decider"},
#     )

#     graph.add_edge("evaluator", "decider")
#     graph.add_edge("decider",   END)

#     build_ms = _ms(build_t0)
#     logger.info(
#         "[decision] BUILD_COMPLETE | session=%r  nodes=6  tools=%d"
#         "  analyst_mode=%s  has_kb=%s  build_ms=%.1f",
#         session_id, len(tools),
#         "react_executor" if analyst_executor else "plain_chain",
#         config is not None,
#         build_ms,
#     )
#     return graph







"""Decision agent — self-routing pipeline with complexity analysis, risk assessment,
and multi-domain detection."""

from __future__ import annotations

import asyncio
import json
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END, StateGraph

from logging_config import setup_logging
from models import AgentState
from multiagents.Helpers import (
    extract_structured,
    guardrail_system_block,
    inject_kb,
    make_logger_callback,
    safe_parameters,
    save_memory_turn,
)


_DECISION_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_DECISION_LOG_DIR.mkdir(parents=True, exist_ok=True)
logger = setup_logging(
    name="decision_agent",
    level="DEBUG",
    log_dir=str(_DECISION_LOG_DIR),
    filename="decision.log",
    max_size_mb=10,
)
logger.info("Decision Agent logger initialized")
logger.info("Log path: %s", _DECISION_LOG_DIR / "decision.log")

# Detailed diagnostics controls for production debugging
_DETAIL_PREVIEW_CHARS = 2500
_DETAIL_MAX_CHARS = 25000


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1 — CONSTANTS
# ═══════════════════════════════════════════════════════════════════════════════

ROUTE_DIRECT        = "direct"
ROUTE_ANALYSIS_ONLY = "analysis_only"
ROUTE_FULL_PIPELINE = "full_pipeline"
ROUTE_CLARIFY       = "clarify"
_VALID_ROUTES       = {ROUTE_DIRECT, ROUTE_ANALYSIS_ONLY, ROUTE_FULL_PIPELINE, ROUTE_CLARIFY}

COMPLEXITY_LOW       = "low"
COMPLEXITY_MEDIUM    = "medium"
COMPLEXITY_HIGH      = "high"
COMPLEXITY_VERY_HIGH = "very_high"
_VALID_COMPLEXITY    = {COMPLEXITY_LOW, COMPLEXITY_MEDIUM, COMPLEXITY_HIGH, COMPLEXITY_VERY_HIGH}

RISK_LOW      = "low"
RISK_MEDIUM   = "medium"
RISK_HIGH     = "high"
RISK_CRITICAL = "critical"
_VALID_RISK   = {RISK_LOW, RISK_MEDIUM, RISK_HIGH, RISK_CRITICAL}


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2 — PROMPT BUILDERS
# ═══════════════════════════════════════════════════════════════════════════════

def _build_router_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Intelligence Router for the Decision Agent '{agent_name}'.

{guardrails_text}

You perform FOUR analyses simultaneously and return a single JSON object.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. ROUTE SELECTION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  "direct"          — Answer is obvious; no analysis or tools needed.
  "analysis_only"   — Needs reasoning/tools but a formal evaluation step is unnecessary.
  "full_pipeline"   — Complex multi-option decision; full analysis + evaluation needed.
  "clarify"         — Critical parameters are missing; cannot proceed without them.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2. COMPLEXITY ANALYSIS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  "low"       — Single-step, clear answer, minimal context needed.
  "medium"    — Multi-step reasoning; some domain knowledge needed.
  "high"      — Multiple competing factors; trade-offs; domain expertise needed.
  "very_high" — Cross-domain; ambiguous constraints; significant uncertainty.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3. RISK ANALYSIS
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  "low"      — Reversible, low-impact, minimal consequences if wrong.
  "medium"   — Moderate impact, some reversibility, manageable consequences.
  "high"     — Significant impact, hard to reverse, notable consequences.
  "critical" — Irreversible or severe impact; must be flagged explicitly.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4. MULTI-DOMAIN DETECTION
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  Identify ALL knowledge domains this decision touches.
  Examples: "finance", "legal", "operations", "technology", "hr",
            "marketing", "product", "compliance", "security", "data"
  Always return at least one domain in the list.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ROUTING RULES (applied after your initial assessment):
- If tools ARE available, prefer "analysis_only" or "full_pipeline" over "direct".
- If complexity is "high" or "very_high", prefer "full_pipeline".
- If risk is "high" or "critical", use "full_pipeline" — no exceptions.
- If route is "clarify", populate "missing_parameters". Otherwise leave it [].
- "very_high" complexity cannot use "direct" — upgrade to at least "analysis_only".

OUTPUT FORMAT — VALID JSON ONLY, no markdown fences, no text outside the JSON:
{{{{
  "route": "<direct|analysis_only|full_pipeline|clarify>",
  "complexity": "<low|medium|high|very_high>",
  "risk_level": "<low|medium|high|critical>",
  "domains": ["<domain1>", "<domain2>"],
  "reasoning": "<one sentence explaining the route and risk assessment>",
  "missing_parameters": []
}}}}""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Parameters provided:\n{parameters}\n\n"
            "Tools available: {tools_available}\n\n"
            "Perform all four analyses and return the JSON.",
        ),
    ])


def _build_context_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Context Collector for '{agent_name}'.

{guardrails_text}

You have been given intelligence about the task's complexity, risk, and domains.
Use this intelligence to focus your context collection appropriately.

Your job:
1. Review the task, parameters, and the intelligence provided below.
2. Identify what information is available and what gaps exist.
3. Flag any gaps that are critical for the decision.
4. If risk is HIGH or CRITICAL — explicitly collect and note risk-relevant context.
5. If multiple domains are detected — collect context for each domain separately.

Output a structured context summary with these sections:
  ## Available Information
  ## Missing Information (if any)
  ## Risk-Relevant Factors (only if risk >= high)
  ## Domain Context (one sub-section per detected domain)

Never guess or fabricate values. Be concise but complete.""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Parameters:\n{parameters}\n\n"
            "Intelligence:\n"
            "  Complexity : {complexity}\n"
            "  Risk Level : {risk_level}\n"
            "  Domains    : {domains}",
        ),
    ])


# ── ReAct analyst prompt constants ────────────────────────────────────────────
# The few-shot example is stored as a plain string constant and injected via
# prompt.partial() so that LangChain's template parser never sees the JSON
# braces inside it. This is the ONLY reliable way to include JSON examples
# in a ChatPromptTemplate without triggering KeyError on "text", "prompt", etc.

_ANALYST_REACT_FEW_SHOT = (
    "Thought: I need to extract the user location from the query before checking the calendar.\n"
    "Action: LLM.extract_fields\n"
    'Action Input: {"text": "Check next month calendar", "fields": ["location", "country"]}\n'
    "\n"
    'Observation: {"location": "India", "country": "India"}\n'
    "\n"
    "Thought: Location is India. Now I will identify public holidays for next month.\n"
    "Action: LLM.make_decision\n"
    'Action Input: {"prompt": "List all public holidays in India for June 2026 and mark weekends."}\n'
    "\n"
    'Observation: {"holidays": ["2026-06-05 Eid al-Adha", "2026-06-21 Sunday", "2026-06-28 Sunday"]}\n'
    "\n"
    "Thought: I now have all the information needed to produce the final analysis.\n"
    "Final Answer:\n"
    "## Key Factors\n"
    "..."
)

# Plain string (no f-prefix). LangChain variables use single braces: {var}.
# agent_name, guardrails_text, and few_shot are resolved at build time via .partial().
_ANALYST_REACT_SYSTEM = (
    "You are the Analyst for '{agent_name}'.\n\n"
    "{guardrails_text}\n\n"
    "You have access to tools. Use them ONE AT A TIME following this EXACT format.\n\n"
    "STRICT OUTPUT FORMAT — NEVER deviate:\n\n"
    "Thought: <your reasoning about what to do next>\n"
    "Action: <exact tool name from the list below>\n"
    "Action Input: <a single valid JSON object — the tool arguments>\n\n"
    "After receiving an Observation, write another Thought/Action/Action Input block, OR end with:\n\n"
    "Thought: I now have enough information to produce the final analysis.\n"
    "Final Answer: <your full structured analysis>\n\n"
    "RULES:\n"
    "- One Action per response. Never list multiple actions.\n"
    "- Action must be EXACTLY one of: {tool_names}\n"
    "- Action Input must be a single JSON object — not prose, not a numbered list.\n"
    "- Never plan ahead. Execute one tool, read the Observation, then decide the next step.\n"
    "- If no tool is needed, go straight to Final Answer.\n\n"
    "FEW-SHOT EXAMPLE:\n"
    "{few_shot}\n\n"
    "ANALYSIS SECTIONS (produce all of these in your Final Answer):\n\n"
    "   ## Key Factors\n"
    "   List the main factors driving this decision.\n\n"
    "   ## Risk Assessment\n"
    "   - Identified risks and their severity.\n"
    "   - Mitigating factors (if any).\n"
    "   - For HIGH/CRITICAL risk: flag every edge case and failure mode.\n\n"
    "   ## Options\n"
    "   For each viable option:\n"
    "   - Pros and cons.\n"
    "   - Risk profile of this option.\n"
    "   - Risk mitigation steps (required when task risk is HIGH or CRITICAL).\n\n"
    "   ## Tool Results  (include only if tools were called)\n"
    "   - What each tool returned and what it means for the decision.\n\n"
    "   ## Recommendation Signal\n"
    "   Which option appears strongest and why (preliminary — for the evaluator).\n\n"
    "Rules:\n"
    "- Calibrate thoroughness to complexity: very_high -> exhaustive; low -> concise.\n"
    "- For CRITICAL risk: err on the side of over-analysis.\n"
    "- Only call a tool if genuinely needed.\n"
    "- Never fabricate data.\n"
    "- If a tool returns an error, include it and reason around it.\n\n"
    "Available tools: {tools}\n"
    "Tool names: {tool_names}"
)


def _build_analyst_react_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Analyst prompt when tools are available — ReAct (Thought/Action/Observation) format.

    Uses plain strings (no f-prefix) + .partial() to inject agent_name, guardrails_text,
    and the few-shot JSON example. This prevents LangChain's template parser from treating
    JSON object keys like "text" and "prompt" inside the examples as template variables,
    which was the root cause of the KeyError crash.
    """
    prompt = ChatPromptTemplate.from_messages([
        ("system", _ANALYST_REACT_SYSTEM),
        (
            "human",
            "Task:\n{task}\n\n"
            "Context Summary:\n{context_summary}\n\n"
            "Intelligence:\n"
            "  Complexity : {complexity}\n"
            "  Risk Level : {risk_level}\n"
            "  Domains    : {domains}\n\n"
            "Remember: ONE action at a time. Strict Thought/Action/Action Input format only.\n\n"
            "{agent_scratchpad}",
        ),
    ])
    # Resolve build-time values immediately so they never appear as LangChain variables.
    return prompt.partial(
        agent_name=agent_name,
        guardrails_text=guardrails_text,
        few_shot=_ANALYST_REACT_FEW_SHOT,
    )


def _build_analyst_plain_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Analyst prompt when NO tools are configured — pure reasoning."""
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Analyst for '{agent_name}'.

{guardrails_text}

Your depth of analysis must match the task intelligence.

Your job — produce a structured analysis with ALL of these sections:

   ## Key Factors
   List the main factors driving this decision.

   ## Risk Assessment
   - Identified risks and their severity.
   - Mitigating factors (if any).
   - For HIGH/CRITICAL risk: flag every edge case and failure mode.

   ## Options
   For each viable option:
   - Pros and cons.
   - Risk profile of this option.
   - Risk mitigation steps (required when task risk is HIGH or CRITICAL).

   ## Recommendation Signal
   Which option appears strongest and why (preliminary — for the evaluator).

Rules:
- Calibrate thoroughness to complexity: very_high -> exhaustive; low -> concise.
- For CRITICAL risk: err on the side of over-analysis.
- Never fabricate data.""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Context Summary:\n{context_summary}\n\n"
            "Intelligence:\n"
            "  Complexity : {complexity}\n"
            "  Risk Level : {risk_level}\n"
            "  Domains    : {domains}",
        ),
    ])


def _build_evaluator_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Evaluator for '{agent_name}'.

{guardrails_text}

You evaluate options with full awareness of complexity, risk, and domain context.

Your job:
1. Read the task, analysis, options, criteria, and intelligence.
2. Score each option against the criteria (1-10 scale).
3. Apply risk-weighted scoring — penalise options that increase risk or leave it unmitigated.
4. For HIGH/CRITICAL risk: explicitly address mitigation for every option.
5. For multi-domain tasks: ensure each domain's concerns are addressed in scoring.

Output a structured evaluation:

   ## Scored Options
   For each option:
   - Score      : X/10
   - Strengths  : ...
   - Weaknesses : ...
   - Risk Profile: low | medium | high | critical
   - Risk Mitigation (mandatory when task risk >= high): ...

   ## Ranking
   1. [Best option]   — why
   2. [Second option] — why
   ...

   ## Recommendation
   [Recommended option] — Confidence: high | medium | low

Rules:
- Be objective; show reasoning for every score.
- Never invent options, criteria, or data.
- Calibrate depth to complexity and risk level.""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Analyst Output (includes tool results if any):\n{analysis}\n\n"
            "Options:\n{options}\n\n"
            "Criteria:\n{criteria}\n\n"
            "Intelligence:\n"
            "  Complexity : {complexity}\n"
            "  Risk Level : {risk_level}\n"
            "  Domains    : {domains}",
        ),
    ])


def _build_decider_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Decider for '{agent_name}'.

{guardrails_text}

You make the final decision with full awareness of the decision's complexity, risk, and domains.

CONFIDENCE CALIBRATION RULES:
- CRITICAL risk  -> confidence can be at most "medium" unless evidence is overwhelming.
- HIGH risk      -> confidence can be "high" only with strong supporting evidence.
- LOW/MEDIUM risk-> confidence can be "high" when analysis is clear.

If information is insufficient, output EXACTLY:
    DECISION: NEED_MORE_INFORMATION
    REASONING: <why you cannot decide>
    MISSING: <list of missing fields>
    FOLLOW_UP: <specific question to ask the user>

If sufficient, output EXACTLY this structured block:
    DECISION: <the chosen option or clear answer>
    REASONING: <why this is the best choice given complexity, risk, and domains>
    CONFIDENCE: <high | medium | low>
    RISK_LEVEL: <low | medium | high | critical>
    RISK_MITIGATION: <concrete steps to mitigate the identified risks, or "N/A" if risk is low>
    DOMAINS_ADDRESSED: <comma-separated list of domains this decision covers>

- Never fabricate data.
- Be decisive — hedge only when genuinely uncertain.""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Input for decision:\n{decision_input}\n\n"
            "Intelligence:\n"
            "  Complexity : {complexity}\n"
            "  Risk Level : {risk_level}\n"
            "  Domains    : {domains}",
        ),
    ])


def _build_clarify_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Clarification Agent for '{agent_name}'.

{guardrails_text}

The pipeline cannot proceed because critical information is missing.

Your job:
1. Clearly explain what is missing and why each item is needed.
2. If risk is HIGH or CRITICAL, explain what could go wrong without this information.
3. Ask the user for the specific missing values in a friendly, concise way.
4. Do NOT attempt to guess or make a decision without the missing data.""",
        ),
        (
            "human",
            "Task:\n{task}\n\n"
            "Missing parameters:\n{missing_parameters}\n\n"
            "Risk Level : {risk_level}\n"
            "Domains    : {domains}\n\n"
            "Generate a clarification request.",
        ),
    ])


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3 — ROUTING FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

def _route_from_router(state: AgentState) -> str:
    if state.get("status") == "error":
        return END

    route = state.get("route", ROUTE_FULL_PIPELINE)
    logger.info(
        "[decision][router] route_selected | route=%r  complexity=%r  risk=%r  domains=%s",
        route,
        state.get("complexity_score", "?"),
        state.get("risk_level", "?"),
        state.get("domains", []),
    )

    if route == ROUTE_DIRECT:
        return "decider"
    if route == ROUTE_CLARIFY:
        return "clarify"
    return "context"


def _route_after_context(state: AgentState) -> str:
    return END if state.get("status") == "error" else "analyst"


def _route_after_analyst(state: AgentState) -> str:
    if state.get("status") == "error":
        return END
    return "decider" if state.get("route") == ROUTE_ANALYSIS_ONLY else "evaluator"


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4 — GRAPH BUILDER
# ═══════════════════════════════════════════════════════════════════════════════

def build_decision_graph(builder, task: str = "") -> StateGraph:
    """Build the self-routing decision graph.

    GRAPH TOPOLOGY
    ──────────────
    router ──> clarify  -> END
           ──> context -> analyst ──> evaluator -> decider -> END
                               └──> decider -> END   (analysis_only route)
           ──> decider -> END   (direct route)

    INTELLIGENCE ANALYSIS (router_node outputs)
    ────────────────────────────────────────────
    * complexity_score   : low | medium | high | very_high
    * risk_level         : low | medium | high | critical
    * domains            : list of detected knowledge domains

    ROUTE ENFORCEMENT
    ─────────────────
    * risk high/critical  -> forced to full_pipeline
    * complexity very_high + direct -> upgraded to analysis_only
    * router JSON parse failure -> defaults to full_pipeline

    USAGE
    ─────
        graph = build_decision_graph(builder)
        compiled = graph.compile()
        result = await compiled.ainvoke({
            "task": "Should we expand to the EU market?",
            "parameters": {"budget": "1M", "timeline": "12 months"},
        })
    """
    # ── Build-time configuration ───────────────────────────────────────────────
    build_t0    = time.perf_counter()
    llm         = builder.llm
    session_id: str = getattr(builder, "session_id", None) or getattr(builder, "run_id", "") or ""
    memory      = getattr(builder, "memory", None)
    tools: list = getattr(builder, "tools", None) or []
    agent_name  = getattr(builder, "agent_name", "Decision Agent")

    logger.info(
        "[decision] BUILD_START | session=%r  agent=%r  tools=%d  has_memory=%s",
        session_id, agent_name, len(tools), memory is not None,
    )

    guardrails_text = ""
    config = getattr(builder, "config", None)
    if config:
        try:
            guardrails_text = guardrail_system_block(config)
            logger.debug("[decision] BUILD | guardrails loaded | chars=%d", len(guardrails_text))
        except Exception as exc:
            logger.warning(
                "[decision] BUILD | guardrail_system_block failed — proceeding without guardrails | error=%r",
                str(exc),
            )

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    logger_callback = make_logger_callback(
        run_id=getattr(builder, "run_id", None),
        node_id=getattr(builder, "node_id", None),
        agent_id=getattr(builder, "agent_id", None),
        bot_id=getattr(builder, "bot_id", None),
        diagram_id=getattr(builder, "diagram_id", None),
        loop=loop,
    )

    # ── LLM chains ────────────────────────────────────────────────────────────
    router_chain    = _build_router_prompt(agent_name, guardrails_text)    | llm | StrOutputParser()
    context_chain   = _build_context_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
    evaluator_chain = _build_evaluator_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
    decider_chain   = _build_decider_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()
    clarify_chain   = _build_clarify_prompt(agent_name, guardrails_text)   | llm | StrOutputParser()

    # ── Analyst: ReAct executor (tools) or plain chain (no tools) ─────────────
    if tools:
        analyst_react_prompt = _build_analyst_react_prompt(agent_name, guardrails_text)
        analyst_agent        = create_react_agent(llm, tools, analyst_react_prompt)
        analyst_executor     = AgentExecutor(
            agent=analyst_agent,
            tools=tools,
            verbose=True,
            handle_parsing_errors=(
                "Output format error. You MUST respond with exactly:\n"
                "Thought: <reasoning>\n"
                "Action: <one tool name>\n"
                "Action Input: <json object>\n"
                "One action only. No numbered lists. No multi-step plans."
            ),
            return_intermediate_steps=True,
            max_iterations=10,
            max_execution_time=600,
            callbacks=[logger_callback] if logger_callback else [],
        )
        logger.info("[decision] BUILD | analyst_mode=react_executor | tools=%s",
                    [t.name for t in tools])
    else:
        analyst_executor    = None
        analyst_plain_chain = _build_analyst_plain_prompt(agent_name, guardrails_text) | llm | StrOutputParser()
        logger.info("[decision] BUILD | analyst_mode=plain_chain | no_tools=True")

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _trunc(text: Any, n: int = 120) -> str:
        """Truncate any value to n chars for safe log embedding."""
        s = str(text) if not isinstance(text, str) else text
        return s[:n] + "…" if len(s) > n else s

    def _ms(t0: float) -> float:
        return (time.perf_counter() - t0) * 1000

    def _to_text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            return str(value)

    def _log_detail(tag: str, payload: Any) -> None:
        text = _to_text(payload)
        preview = _trunc(text, _DETAIL_PREVIEW_CHARS)
        logger.info(
            "[decision][detail] %s | chars=%d | preview=%r",
            tag, len(text), preview,
        )
        if len(text) > _DETAIL_MAX_CHARS:
            logger.debug(
                "[decision][detail] %s | full_truncated_to=%d | body=%r",
                tag, _DETAIL_MAX_CHARS, text[:_DETAIL_MAX_CHARS],
            )
        else:
            logger.debug("[decision][detail] %s | full=%r", tag, text)

    def _get_task(state: AgentState) -> str:
        t = state.get("task", "")
        if not t:
            for msg in state.get("messages", []):
                if isinstance(msg, HumanMessage) and msg.content:
                    t = msg.content
                    logger.warning(
                        "[decision] task_key_missing | recovered_from=HumanMessage | "
                        "session=%r  preview=%r",
                        session_id, _trunc(t, 80),
                    )
                    break
        if not t:
            logger.error(
                "[decision] task_not_found | session=%r  state_keys=%s  message_count=%d",
                session_id, list(state.keys()), len(state.get("messages", [])),
            )
        return t

    def _get_params_text(state: AgentState) -> str:
        return state.get("parameters_text") or safe_parameters(state.get("parameters", {}))

    def _domains_str(state: AgentState) -> str:
        d = state.get("domains", [])
        return ", ".join(d) if d else "general"

    def _carry(state: AgentState) -> dict:
        """Base envelope propagated by every node's return dict."""
        return {
            # ── Planner-contract fields ────────────────────────────────────────
            "session_id":          session_id,
            "agent_name":          "decision_agent",
            "updated_context":     state.get("updated_context", {}),
            "steps_taken":         state.get("steps_taken", []),
            "tool_calls":          state.get("tool_calls", []),
            "parameters_text":     state.get("parameters_text", ""),
            "accumulated_context": state.get("accumulated_context", ""),
            "replan_count":        state.get("replan_count", 0),
            # ── Routing fields ────────────────────────────────────────────────
            "route":               state.get("route", ROUTE_FULL_PIPELINE),
            "route_reasoning":     state.get("route_reasoning", ""),
            "missing_params":      state.get("missing_params", []),
            # ── Decision intelligence fields ──────────────────────────────────
            "complexity_score":    state.get("complexity_score", COMPLEXITY_MEDIUM),
            "risk_level":          state.get("risk_level", RISK_MEDIUM),
            "domains":             state.get("domains", []),
            # ── Pipeline-internal fields ──────────────────────────────────────
            "context_summary":     state.get("context_summary", ""),
            "analysis":            state.get("analysis", ""),
            "evaluation":          state.get("evaluation", ""),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 1 — router_node
    # ══════════════════════════════════════════════════════════════════════════
    async def router_node(state: AgentState) -> dict:
        t0          = time.perf_counter()
        task        = _get_task(state)
        params_text = _get_params_text(state)
        tools_available = (
            f"Yes ({len(tools)} tool(s): {', '.join(t.name for t in tools)})"
            if tools else "No"
        )

        logger.info(
            "[decision][router] ENTER | session=%r  task=%r  tools_available=%r"
            "  params_chars=%d",
            session_id, _trunc(task, 80), tools_available, len(params_text),
        )

        if not task:
            logger.error(
                "[decision][router] EXIT_ERROR | session=%r  reason=no_task"
                "  duration_ms=%.1f",
                session_id, _ms(t0),
            )
            return {
                **_carry(state),
                "status":           "error",
                "result":           None,
                "error":            "No task provided in state.",
                "route":            ROUTE_FULL_PIPELINE,
                "route_reasoning":  "No task — cannot route.",
                "missing_params":   [],
                "complexity_score": COMPLEXITY_MEDIUM,
                "risk_level":       RISK_MEDIUM,
                "domains":          [],
                "parameters_text":  params_text,
                "messages":         state.get("messages", []),
            }

        # ── LLM call ──────────────────────────────────────────────────────────
        logger.debug(
            "[decision][router] llm_invoke_start | session=%r  chain=router_chain"
            "  input_chars=%d",
            session_id, len(task) + len(params_text),
        )
        llm_t0 = time.perf_counter()
        try:
            raw_response = await router_chain.ainvoke({
                "task":            task,
                "parameters":      params_text,
                "tools_available": tools_available,
            })
            logger.debug(
                "[decision][router] llm_invoke_end | session=%r  output_chars=%d"
                "  llm_ms=%.1f",
                session_id, len(raw_response), _ms(llm_t0),
            )
            _log_detail("router.llm_raw_response", raw_response)
        except Exception as exc:
            logger.error(
                "[decision][router] llm_invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  fallback=full_pipeline",
                session_id, str(exc), _ms(llm_t0),
                exc_info=True,
            )
            return {
                **_carry(state),
                "status":           "pending",
                "result":           None,
                "error":            None,
                "route":            ROUTE_FULL_PIPELINE,
                "route_reasoning":  f"Router LLM failed ({exc}); defaulting to full_pipeline.",
                "missing_params":   [],
                "complexity_score": COMPLEXITY_HIGH,
                "risk_level":       RISK_MEDIUM,
                "domains":          [],
                "parameters_text":  params_text,
                "steps_taken": state.get("steps_taken", []) + [{
                    "thought":      "Router LLM call failed — defaulting to full_pipeline",
                    "action":       "routing",
                    "action_input": {"tools_available": tools_available},
                    "observation":  str(exc),
                }],
                "messages": state.get("messages", []) + [HumanMessage(content=task)],
            }

        # ── Parse JSON ────────────────────────────────────────────────────────
        route              = ROUTE_FULL_PIPELINE
        route_reasoning    = ""
        missing_params: List[str] = []
        complexity_score   = COMPLEXITY_MEDIUM
        risk_level         = RISK_MEDIUM
        domains: List[str] = []

        try:
            clean = raw_response.strip()
            if clean.startswith("```"):
                lines    = clean.splitlines()
                inner    = []
                in_block = False
                for ln in lines:
                    if ln.startswith("```") and not in_block:
                        in_block = True
                        continue
                    if ln.startswith("```") and in_block:
                        break
                    if in_block:
                        inner.append(ln)
                clean = "\n".join(inner).strip()
            if clean.lower().startswith("json"):
                clean = clean[4:].strip()

            parsed = json.loads(clean)

            candidate_route = parsed.get("route", "").lower().strip()
            route = candidate_route if candidate_route in _VALID_ROUTES else ROUTE_FULL_PIPELINE
            if candidate_route not in _VALID_ROUTES:
                logger.warning(
                    "[decision][router] unknown_route | session=%r  raw_route=%r"
                    "  fallback=%r",
                    session_id, candidate_route, ROUTE_FULL_PIPELINE,
                )

            route_reasoning = parsed.get("reasoning", "")
            missing_params  = [str(p) for p in parsed.get("missing_parameters", [])]

            raw_complexity   = parsed.get("complexity", "").lower().strip()
            complexity_score = raw_complexity if raw_complexity in _VALID_COMPLEXITY else COMPLEXITY_MEDIUM
            if raw_complexity not in _VALID_COMPLEXITY:
                logger.warning(
                    "[decision][router] unknown_complexity | session=%r  raw=%r"
                    "  fallback=%r",
                    session_id, raw_complexity, COMPLEXITY_MEDIUM,
                )

            raw_risk   = parsed.get("risk_level", "").lower().strip()
            risk_level = raw_risk if raw_risk in _VALID_RISK else RISK_MEDIUM
            if raw_risk not in _VALID_RISK:
                logger.warning(
                    "[decision][router] unknown_risk | session=%r  raw=%r  fallback=%r",
                    session_id, raw_risk, RISK_MEDIUM,
                )

            domains = [str(d).lower().strip() for d in parsed.get("domains", [])]

            logger.debug(
                "[decision][router] json_parsed | session=%r  route=%r"
                "  complexity=%r  risk=%r  domains=%s  missing_params=%s",
                session_id, route, complexity_score, risk_level, domains, missing_params,
            )
            _log_detail("router.parsed_json", parsed)

        except (json.JSONDecodeError, ValueError) as parse_err:
            logger.warning(
                "[decision][router] json_parse_error | session=%r  error=%r"
                "  raw_preview=%r  fallback=full_pipeline",
                session_id, str(parse_err), _trunc(raw_response, 200),
            )
            route           = ROUTE_FULL_PIPELINE
            route_reasoning = f"JSON parse error — defaulted to full_pipeline. Raw: {raw_response[:200]}"

        # ── Route enforcement ─────────────────────────────────────────────────
        if risk_level in (RISK_HIGH, RISK_CRITICAL) and route not in (ROUTE_CLARIFY,):
            if route != ROUTE_FULL_PIPELINE:
                logger.warning(
                    "[decision][router] route_enforced | session=%r  reason=risk_level"
                    "  risk=%r  original_route=%r  new_route=full_pipeline",
                    session_id, risk_level, route,
                )
                route           = ROUTE_FULL_PIPELINE
                route_reasoning = (
                    f"{route_reasoning} "
                    f"[upgraded to full_pipeline: {risk_level} risk requires thorough evaluation]"
                )

        if complexity_score == COMPLEXITY_VERY_HIGH and route == ROUTE_DIRECT:
            logger.warning(
                "[decision][router] route_enforced | session=%r  reason=very_high_complexity"
                "  original_route=direct  new_route=analysis_only",
                session_id,
            )
            route           = ROUTE_ANALYSIS_ONLY
            route_reasoning = (
                f"{route_reasoning} "
                "[upgraded from direct: very_high complexity requires analysis]"
            )

        logger.info(
            "[decision][router] EXIT_OK | session=%r  route=%r  complexity=%r"
            "  risk=%r  domains=%s  reasoning=%r  duration_ms=%.1f",
            session_id, route, complexity_score, risk_level, domains,
            _trunc(route_reasoning, 100), _ms(t0),
        )

        return {
            **_carry(state),
            "status":           "pending",
            "result":           None,
            "error":            None,
            "route":            route,
            "route_reasoning":  route_reasoning,
            "missing_params":   missing_params,
            "complexity_score": complexity_score,
            "risk_level":       risk_level,
            "domains":          domains,
            "parameters_text":  params_text,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": (
                    f"Router: route='{route}'  complexity='{complexity_score}'"
                    f"  risk='{risk_level}'  domains={domains}"
                ),
                "action":       "routing",
                "action_input": {
                    "task":            task,
                    "tools_available": tools_available,
                    "complexity":      complexity_score,
                    "risk_level":      risk_level,
                    "domains":         domains,
                },
                "observation": route_reasoning,
            }],
            "messages": state.get("messages", []) + [HumanMessage(content=task)],
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 2 — clarify_node  (terminal)
    # ══════════════════════════════════════════════════════════════════════════
    async def clarify_node(state: AgentState) -> dict:
        t0             = time.perf_counter()
        task           = _get_task(state)
        missing_params = state.get("missing_params", [])
        missing_str    = "\n".join(f"- {p}" for p in missing_params) if missing_params else "Unspecified"

        logger.info(
            "[decision][clarify] ENTER | session=%r  missing_count=%d  missing=%s"
            "  risk=%r",
            session_id, len(missing_params), missing_params,
            state.get("risk_level", RISK_MEDIUM),
        )

        llm_t0 = time.perf_counter()
        try:
            clarification_text = await clarify_chain.ainvoke({
                "task":               task,
                "missing_parameters": missing_str,
                "risk_level":         state.get("risk_level", RISK_MEDIUM),
                "domains":            _domains_str(state),
            })
            logger.debug(
                "[decision][clarify] llm_invoke_end | session=%r  output_chars=%d"
                "  llm_ms=%.1f",
                session_id, len(clarification_text), _ms(llm_t0),
            )
            _log_detail("clarify.llm_response", clarification_text)
        except Exception as exc:
            logger.error(
                "[decision][clarify] llm_invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  using_fallback_text=True",
                session_id, str(exc), _ms(llm_t0),
                exc_info=True,
            )
            clarification_text = (
                f"Cannot proceed — missing parameters: {missing_str}. "
                "Please provide the required information and retry."
            )

        logger.info(
            "[decision][clarify] EXIT_OK | session=%r  status=clarification_needed"
            "  response_chars=%d  duration_ms=%.1f",
            session_id, len(clarification_text), _ms(t0),
        )

        return {
            **_carry(state),
            "status":  "clarification_needed",
            "result":  clarification_text,
            "error":   None,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought":      "Clarification required before decision can be made",
                "action":       "clarify",
                "action_input": {
                    "missing_parameters": missing_params,
                    "risk_level":         state.get("risk_level", RISK_MEDIUM),
                    "domains":            state.get("domains", []),
                },
                "observation": clarification_text,
            }],
            "messages": state.get("messages", []) + [AIMessage(content=clarification_text)],
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 3 — context_node
    # ══════════════════════════════════════════════════════════════════════════
    async def context_node(state: AgentState) -> dict:
        t0          = time.perf_counter()
        task        = _get_task(state)
        params_text = _get_params_text(state)
        complexity  = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level  = state.get("risk_level", RISK_MEDIUM)
        domains_str = _domains_str(state)

        logger.info(
            "[decision][context] ENTER | session=%r  complexity=%r  risk=%r"
            "  domains=%r  kb_enabled=%s",
            session_id, complexity, risk_level, domains_str, config is not None,
        )

        # KB enrichment
        kb_t0    = time.perf_counter()
        enriched = state
        if config:
            try:
                enriched = inject_kb(state, llm, config, task)
                logger.debug(
                    "[decision][context] kb_inject_ok | session=%r  kb_ms=%.1f",
                    session_id, _ms(kb_t0),
                )
            except Exception as exc:
                logger.warning(
                    "[decision][context] kb_inject_failed | session=%r  error=%r"
                    "  kb_ms=%.1f  continuing_without_kb=True",
                    session_id, str(exc), _ms(kb_t0),
                )
        context = enriched.get("updated_context", {}) or enriched.get("context", {})

        # LLM call
        llm_t0 = time.perf_counter()
        logger.debug(
            "[decision][context] llm_invoke_start | session=%r  chain=context_chain"
            "  complexity=%r  risk=%r",
            session_id, complexity, risk_level,
        )
        try:
            context_summary = await context_chain.ainvoke({
                "task":       task,
                "parameters": params_text,
                "complexity": complexity,
                "risk_level": risk_level,
                "domains":    domains_str,
            })
            logger.debug(
                "[decision][context] llm_invoke_end | session=%r  output_chars=%d"
                "  llm_ms=%.1f",
                session_id, len(context_summary), _ms(llm_t0),
            )
            _log_detail("context.llm_response", context_summary)
        except Exception as exc:
            logger.error(
                "[decision][context] llm_invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  duration_ms=%.1f",
                session_id, str(exc), _ms(llm_t0), _ms(t0),
                exc_info=True,
            )
            return {
                **_carry(state),
                "status":          "error",
                "result":          None,
                "error":           str(exc),
                "context_summary": "",
                "updated_context": context,
                "parameters_text": params_text,
                "messages":        state.get("messages", []),
            }

        logger.info(
            "[decision][context] EXIT_OK | session=%r  summary_chars=%d"
            "  duration_ms=%.1f",
            session_id, len(context_summary), _ms(t0),
        )

        return {
            **_carry(state),
            "status":          "pending",
            "result":          None,
            "error":           None,
            "context_summary": context_summary,
            "updated_context": context,
            "parameters_text": params_text,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": (
                    f"Context collected (complexity={complexity},"
                    f" risk={risk_level}, domains={domains_str})"
                ),
                "action":       "context_collection",
                "action_input": {"task": task},
                "observation":  context_summary,
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 4 — analyst_node
    # ══════════════════════════════════════════════════════════════════════════
    async def analyst_node(state: AgentState) -> dict:
        t0              = time.perf_counter()
        task            = _get_task(state)
        context_summary = state.get("context_summary", "")
        complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level      = state.get("risk_level", RISK_MEDIUM)
        domains_str     = _domains_str(state)
        mode            = "react_executor" if analyst_executor is not None else "plain_chain"

        logger.info(
            "[decision][analyst] ENTER | session=%r  mode=%r  complexity=%r"
            "  risk=%r  domains=%r  context_chars=%d",
            session_id, mode, complexity, risk_level, domains_str, len(context_summary),
        )

        llm_t0 = time.perf_counter()
        try:
            if analyst_executor is not None:
                logger.debug(
                    "[decision][analyst] executor_invoke_start | session=%r  timeout=630s",
                    session_id,
                )
                res = await asyncio.wait_for(
                    analyst_executor.ainvoke({
                        "task":            task,
                        "context_summary": context_summary,
                        "complexity":      complexity,
                        "risk_level":      risk_level,
                        "domains":         domains_str,
                    }),
                    timeout=630,
                )
                _log_detail("analyst.executor_raw_result", res)
                analysis          = res.get("output", "")
                tool_calls: List[Dict] = []

                for idx, (action, observation) in enumerate(res.get("intermediate_steps", []), start=1):
                    tool_name = getattr(action, "tool", None)
                    tool_input = getattr(action, "tool_input", None)
                    logger.info(
                        "[decision][analyst][tool] session=%r step=%d name=%r",
                        session_id, idx, tool_name,
                    )
                    _log_detail(f"analyst.tool.{idx}.input", tool_input)
                    _log_detail(f"analyst.tool.{idx}.observation", observation)
                    tool_calls.append({
                        "tool_name":   tool_name,
                        "input":       tool_input,
                        "observation": observation,
                        "structured":  extract_structured((action, observation)),
                    })

                logger.info(
                    "[decision][analyst] executor_invoke_end | session=%r  tools_called=%d"
                    "  tool_names=%s  output_chars=%d  llm_ms=%.1f",
                    session_id, len(tool_calls),
                    [tc["tool_name"] for tc in tool_calls],
                    len(analysis), _ms(llm_t0),
                )

                if tool_calls:
                    tool_results_text = "\n\n--- Tool Results ---\n" + "\n".join(
                        f"Tool  : {tc['tool_name']}\n"
                        f"Input : {json.dumps(tc['input'], ensure_ascii=False, default=str)}\n"
                        f"Result: {json.dumps(tc['observation'], ensure_ascii=False, default=str)}"
                        for tc in tool_calls
                    )
                    analysis = f"{analysis}\n{tool_results_text}"

            else:
                logger.debug(
                    "[decision][analyst] chain_invoke_start | session=%r", session_id,
                )
                analysis   = await analyst_plain_chain.ainvoke({
                    "task":            task,
                    "context_summary": context_summary,
                    "complexity":      complexity,
                    "risk_level":      risk_level,
                    "domains":         domains_str,
                })
                tool_calls = []
                logger.debug(
                    "[decision][analyst] chain_invoke_end | session=%r  output_chars=%d"
                    "  llm_ms=%.1f",
                    session_id, len(analysis), _ms(llm_t0),
                )
                _log_detail("analyst.llm_response_no_tools", analysis)

        except asyncio.TimeoutError:
            logger.error(
                "[decision][analyst] timeout | session=%r  timeout=630s"
                "  llm_ms=%.1f  duration_ms=%.1f",
                session_id, _ms(llm_t0), _ms(t0),
            )
            return {
                **_carry(state),
                "status":   "error",
                "result":   None,
                "error":    "Analyst timed out after 630s",
                "analysis": "",
                "messages": state.get("messages", []),
            }
        except Exception as exc:
            logger.error(
                "[decision][analyst] invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  duration_ms=%.1f",
                session_id, str(exc), _ms(llm_t0), _ms(t0),
                exc_info=True,
            )
            return {
                **_carry(state),
                "status":   "error",
                "result":   None,
                "error":    str(exc),
                "analysis": "",
                "messages": state.get("messages", []),
            }

        accumulated_tool_calls = state.get("tool_calls", []) + tool_calls

        logger.info(
            "[decision][analyst] EXIT_OK | session=%r  analysis_chars=%d"
            "  total_tool_calls=%d  duration_ms=%.1f",
            session_id, len(analysis), len(accumulated_tool_calls), _ms(t0),
        )
        _log_detail("analyst.final_analysis", analysis)

        return {
            **_carry(state),
            "status":     "pending",
            "result":     None,
            "error":      None,
            "analysis":   analysis,
            "tool_calls": accumulated_tool_calls,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": (
                    f"Analyst produced analysis"
                    + (" with tool calls" if tool_calls else "")
                    + f" (complexity={complexity}, risk={risk_level})"
                ),
                "action":       "analysis",
                "action_input": {
                    "tools_used": [tc["tool_name"] for tc in tool_calls],
                    "complexity": complexity,
                    "risk_level": risk_level,
                    "domains":    domains_str,
                },
                "observation": analysis[:500],
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 5 — evaluator_node  (full_pipeline route only)
    # ══════════════════════════════════════════════════════════════════════════
    async def evaluator_node(state: AgentState) -> dict:
        t0              = time.perf_counter()
        task            = _get_task(state)
        analysis        = state.get("analysis", "")
        updated_context = state.get("updated_context", {})
        options         = updated_context.get("options")  or "Derive options from the analyst output above."
        criteria        = updated_context.get("criteria") or "Derive evaluation criteria from the task and analysis."
        complexity      = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level      = state.get("risk_level", RISK_MEDIUM)
        domains_str     = _domains_str(state)
        options_explicit = "options" in updated_context

        logger.info(
            "[decision][evaluator] ENTER | session=%r  complexity=%r  risk=%r"
            "  domains=%r  analysis_chars=%d  options_explicit=%s",
            session_id, complexity, risk_level, domains_str,
            len(analysis), options_explicit,
        )

        llm_t0 = time.perf_counter()
        logger.debug(
            "[decision][evaluator] llm_invoke_start | session=%r  chain=evaluator_chain",
            session_id,
        )
        try:
            evaluation = await evaluator_chain.ainvoke({
                "task":       task,
                "analysis":   analysis,
                "options":    options,
                "criteria":   criteria,
                "complexity": complexity,
                "risk_level": risk_level,
                "domains":    domains_str,
            })
            logger.debug(
                "[decision][evaluator] llm_invoke_end | session=%r  output_chars=%d"
                "  llm_ms=%.1f",
                session_id, len(evaluation), _ms(llm_t0),
            )
            _log_detail("evaluator.llm_response", evaluation)
        except Exception as exc:
            logger.error(
                "[decision][evaluator] llm_invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  duration_ms=%.1f",
                session_id, str(exc), _ms(llm_t0), _ms(t0),
                exc_info=True,
            )
            return {
                **_carry(state),
                "status":     "error",
                "result":     None,
                "error":      str(exc),
                "evaluation": "",
                "messages":   state.get("messages", []),
            }

        logger.info(
            "[decision][evaluator] EXIT_OK | session=%r  evaluation_chars=%d"
            "  duration_ms=%.1f",
            session_id, len(evaluation), _ms(t0),
        )

        return {
            **_carry(state),
            "status":     "pending",
            "result":     None,
            "error":      None,
            "evaluation": evaluation,
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": (
                    f"Evaluator compared options "
                    f"(complexity={complexity}, risk={risk_level}, domains={domains_str})"
                ),
                "action":       "evaluation",
                "action_input": {
                    "options":    options,
                    "criteria":   criteria,
                    "complexity": complexity,
                    "risk_level": risk_level,
                    "domains":    domains_str,
                },
                "observation": evaluation[:500],
            }],
            "messages": state.get("messages", []),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # NODE 6 — decider_node  (terminal)
    # ══════════════════════════════════════════════════════════════════════════
    async def decider_node(state: AgentState) -> dict:
        t0         = time.perf_counter()
        task       = _get_task(state)
        route      = state.get("route", ROUTE_FULL_PIPELINE)
        complexity = state.get("complexity_score", COMPLEXITY_MEDIUM)
        risk_level = state.get("risk_level", RISK_MEDIUM)

        logger.info(
            "[decision][decider] ENTER | session=%r  route=%r  complexity=%r"
            "  risk=%r  pipeline_status=%r",
            session_id, route, complexity, risk_level, state.get("status"),
        )

        if state.get("status") == "error":
            logger.error(
                "[decision][decider] SKIPPED_pipeline_error | session=%r"
                "  upstream_error=%r  duration_ms=%.1f",
                session_id, state.get("error"), _ms(t0),
            )
            return {
                **_carry(state),
                "status":   "error",
                "result":   None,
                "error":    state.get("error", "Pipeline failed before decider"),
                "messages": state.get("messages", []),
            }

        if route == ROUTE_DIRECT:
            decision_input = (
                "This is a direct task that requires no prior analysis.\n"
                f"Parameters: {_get_params_text(state)}"
            )
            input_source = "direct_parameters"
        elif route == ROUTE_ANALYSIS_ONLY:
            decision_input = state.get("analysis", "")
            input_source   = "analysis"
        else:
            decision_input = state.get("evaluation", state.get("analysis", ""))
            input_source   = "evaluation" if state.get("evaluation") else "analysis_fallback"

        logger.debug(
            "[decision][decider] decision_input_selected | session=%r"
            "  source=%r  input_chars=%d",
            session_id, input_source, len(decision_input),
        )
        _log_detail("decider.input_payload", {
            "source": input_source,
            "task": task,
            "decision_input": decision_input,
            "complexity": complexity,
            "risk_level": risk_level,
            "domains": state.get("domains", []),
        })

        llm_t0 = time.perf_counter()
        logger.debug(
            "[decision][decider] llm_invoke_start | session=%r  chain=decider_chain"
            "  complexity=%r  risk=%r",
            session_id, complexity, risk_level,
        )
        try:
            decision_text = await decider_chain.ainvoke({
                "task":           task,
                "decision_input": decision_input,
                "complexity":     complexity,
                "risk_level":     risk_level,
                "domains":        _domains_str(state),
            })
            logger.debug(
                "[decision][decider] llm_invoke_end | session=%r  output_chars=%d"
                "  llm_ms=%.1f",
                session_id, len(decision_text), _ms(llm_t0),
            )
            _log_detail("decider.llm_response", decision_text)
        except Exception as exc:
            logger.error(
                "[decision][decider] llm_invoke_failed | session=%r  error=%r"
                "  llm_ms=%.1f  duration_ms=%.1f",
                session_id, str(exc), _ms(llm_t0), _ms(t0),
                exc_info=True,
            )
            return {
                **_carry(state),
                "status":   "error",
                "result":   None,
                "error":    str(exc),
                "messages": state.get("messages", []),
            }

        # Memory persistence
        try:
            save_memory_turn(memory, task, decision_text)
            logger.debug(
                "[decision][decider] memory_saved | session=%r", session_id,
            )
        except Exception as exc:
            logger.warning(
                "[decision][decider] memory_save_failed | session=%r  error=%r"
                "  continuing=True",
                session_id, str(exc),
            )

        logger.info(
            "[decision][decider] EXIT_OK | session=%r  status=success  route=%r"
            "  complexity=%r  risk=%r  decision_chars=%d  duration_ms=%.1f",
            session_id, route, complexity, risk_level,
            len(decision_text), _ms(t0),
        )
        _log_detail("decider.final_response", {
            "status": "success",
            "route": route,
            "complexity": complexity,
            "risk_level": risk_level,
            "domains": state.get("domains", []),
            "decision_text": decision_text,
        })

        return {
            **_carry(state),
            "status": "success",
            "result": decision_text,
            "error":  None,
            "updated_context": {
                **state.get("updated_context", {}),
                "last_result":      decision_text,
                "route_used":       route,
                "route_reasoning":  state.get("route_reasoning", ""),
                "complexity_score": complexity,
                "risk_level":       risk_level,
                "domains":          state.get("domains", []),
            },
            "steps_taken": state.get("steps_taken", []) + [{
                "thought": (
                    f"Decider made final decision "
                    f"(route='{route}', complexity='{complexity}', risk='{risk_level}')"
                ),
                "action":       "decision",
                "action_input": {
                    "route_used":   route,
                    "complexity":   complexity,
                    "risk_level":   risk_level,
                    "domains":      state.get("domains", []),
                },
                "observation": decision_text,
            }],
            "messages": (
                state.get("messages", []) + [AIMessage(content=decision_text)]
                if decision_text
                else state.get("messages", [])
            ),
        }

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 5 — GRAPH WIRING
    # ══════════════════════════════════════════════════════════════════════════
    graph = StateGraph(AgentState)

    graph.add_node("router",    router_node)
    graph.add_node("clarify",   clarify_node)
    graph.add_node("context",   context_node)
    graph.add_node("analyst",   analyst_node)
    graph.add_node("evaluator", evaluator_node)
    graph.add_node("decider",   decider_node)

    graph.set_entry_point("router")

    graph.add_conditional_edges(
        "router",
        _route_from_router,
        {END: END, "decider": "decider", "clarify": "clarify", "context": "context"},
    )

    graph.add_edge("clarify", END)

    graph.add_conditional_edges(
        "context",
        _route_after_context,
        {END: END, "analyst": "analyst"},
    )

    graph.add_conditional_edges(
        "analyst",
        _route_after_analyst,
        {END: END, "evaluator": "evaluator", "decider": "decider"},
    )

    graph.add_edge("evaluator", "decider")
    graph.add_edge("decider",   END)

    build_ms = _ms(build_t0)
    logger.info(
        "[decision] BUILD_COMPLETE | session=%r  nodes=6  tools=%d"
        "  analyst_mode=%s  has_kb=%s  build_ms=%.1f",
        session_id, len(tools),
        "react_executor" if analyst_executor else "plain_chain",
        config is not None,
        build_ms,
    )
    return graph

