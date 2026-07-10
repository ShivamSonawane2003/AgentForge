from __future__ import annotations

from langchain.prompts.chat import ChatPromptTemplate


def build_router_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Intelligence router — performs four analyses and returns a single JSON."""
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


def build_context_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Context collector — gathers and structures all relevant context."""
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


# Few-shot example stored as a plain constant and injected via .partial() so that
# LangChain's template parser never sees the JSON braces inside the example.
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

# Plain string (no f-prefix). agent_name / guardrails_text / few_shot resolved via .partial().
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


def build_analyst_react_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """
    Analyst prompt when tools are available — ReAct (Thought/Action/Observation) format.

    Uses plain strings + .partial() to inject build-time values so LangChain's
    template parser never encounters JSON braces in the few-shot example.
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
    return prompt.partial(
        agent_name=agent_name,
        guardrails_text=guardrails_text,
        few_shot=_ANALYST_REACT_FEW_SHOT,
    )


def build_analyst_plain_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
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


def build_evaluator_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Evaluator prompt — scores options with risk-weighted criteria."""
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


def build_decider_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Decider prompt — makes the final decision with confidence calibration."""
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


def build_clarify_prompt(agent_name: str = "Decision Agent", guardrails_text: str = "") -> ChatPromptTemplate:
    """Clarify prompt — requests missing parameters before the pipeline can proceed."""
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

