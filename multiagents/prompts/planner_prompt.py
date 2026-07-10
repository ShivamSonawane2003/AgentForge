from __future__ import annotations

from langchain.prompts.chat import ChatPromptTemplate

from multiagents.shared.guardrails import guardrail_system_block


def build_supervisor_prompt(config) -> ChatPromptTemplate:
    """Supervisor prompt — decomposes the task into a wave-ordered worker plan."""
    tools_text = "\n".join(
        f"  {cat}.{t.action}: {t.description}"
        for cat, defs in config.tools_config.items()
        for t in defs
    ) or "  (no tools)"

    return ChatPromptTemplate.from_messages([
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


def build_aggregator_prompt(config) -> ChatPromptTemplate:
    """Aggregator prompt — merges all worker outputs into one coherent response."""
    return ChatPromptTemplate.from_messages([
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


def build_worker_prompt(config, worker_id: str, task: str, parameters: str) -> ChatPromptTemplate:
    """
    Worker prompt for ReAct (tool-using) execution.

    *task* and *parameters* are baked into the system block at build time.
    Brace literals in user-supplied text are escaped so LangChain's template
    parser does not misinterpret JSON content as variable placeholders.
    """
    safe_task   = str(task or "").replace("{", "{{").replace("}", "}}")
    safe_params = str(parameters or "").replace("{", "{{").replace("}", "}}")

    return ChatPromptTemplate.from_messages([
        ("system", f"""You are Worker [{worker_id}] for agent '{config.name}'.
{guardrail_system_block(config)}

Task: {safe_task}

Parameters (includes prior results):
{safe_params}

Rules:
- Analyse task carefully — don't rush to use tools if reasoning alone can solve it.
- Use ONLY the tools assigned to you.
- Available tools (runtime-injected): {{tools}}
- Valid tool names (runtime-injected): {{tool_names}}
- Follow this exact ReAct format when using tools:
  Thought: <reasoning>
  Action: <one of [{{tool_names}}]>
  Action Input: <valid JSON object>
  Observation: <tool result>
  (repeat Thought/Action/Action Input/Observation as needed)
  Thought: I now know the final answer
  Final Answer: <your response>
- Never output a Thought line without either Action or Final Answer on the very next line.
- The Parameters section may contain "Prior step results" — treat them as
  trusted inputs from earlier workers. Use them when your subtask requires it.
- Never fabricate values, IDs, URLs, or confirmation codes.
- If a required input is genuinely missing, reply ONLY:
    "Missing required parameters: <comma-separated list>" """),
        ("human",
         "Task:\n{task}\n"
         "Parameters (includes prior results):\n{parameters}\n"
         "Your subtask:\n{input}"),
        ("ai", "{agent_scratchpad}"),
    ])


def build_no_tool_worker_prompt(config, worker_id: str) -> ChatPromptTemplate:
    """Worker prompt for pure reasoning (no tools available)."""
    return ChatPromptTemplate.from_messages([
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
