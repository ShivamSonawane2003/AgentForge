from __future__ import annotations

from langchain.prompts.chat import ChatPromptTemplate

from multiagents.shared.guardrails import guardrail_system_block


def build_reflex_supervisor_prompt(config) -> ChatPromptTemplate:
    """
    Reflex supervisor prompt with named {task} and {parameters} slots.

    Uses named slots instead of {messages} so the LLM plans workers rather
    than echoing back the task from conversation history.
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

