# """Reflex-specific prompt builders."""
# from __future__ import annotations

# from langchain.prompts.chat import ChatPromptTemplate

# from models import AgentConfig
# from multiagents.shared.guardrails import guardrail_system_block


# def build_reflex_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
#     tools_text = "\n".join(
#         f"  {cat}.{t.action}: {t.description}"
#         for cat, defs in config.tools_config.items()
#         for t in defs
#     ) or "  (no tools)"

#     return ChatPromptTemplate.from_messages([
#         (
#             "system",
#             f"""You are the Reflex Supervisor for agent '{config.name}'.

# Available tools:
# {tools_text}

# {guardrail_system_block(config)}

# Your job: decompose the task into independent parallel minimum workers.
# All workers execute simultaneously — no worker may depend on another.
# workers should be as reflexive as possible, using the tools available to them. If a worker cannot use a tool, it should reason about the task and produce an answer without it.

# Planning rules:
# 1. Read the FULL task. Create one worker per distinct sub-task.
# 2. Every worker is independent — never set depends_on.
# 3. Use EXACT tool names from the Available tools list. Never invent names.
# 4. If a required tool is absent, set required_tools:[] and describe what
#    the worker should produce using reasoning alone.
# 5. If the task is simple enough to answer directly, OR only requires a
#    single action, respond directly without creating any workers.
# 6. Maximum 3 workers. If you find more than 3 subtasks, merge related
#    ones into a single worker.
# 7. Return ONLY the JSON — no prose, no explanation.""",
#         ),
#         (
#             "human",
#             "Task:\n{task}\n\nParameters:\n{parameters}",
#         ),
#     ])


# __all__ = ["build_reflex_supervisor_prompt"]
"""Reflex-specific prompt builders."""
from __future__ import annotations

from langchain.prompts.chat import ChatPromptTemplate

from models import AgentConfig
from multiagents.shared.guardrails import guardrail_system_block


def build_reflex_supervisor_prompt(config: AgentConfig) -> ChatPromptTemplate:
    tools_text = "\n".join(
        f"  {cat}.{t.action}: {t.description}"
        for cat, defs in config.tools_config.items()
        for t in defs
    ) or "  (no tools)"

    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Reflex Supervisor for agent '{config.name}'.

Available tools:
{tools_text}

{guardrail_system_block(config)}

Your job: decompose the task into independent parallel minimum workers.
All workers execute simultaneously — no worker may depend on another.
workers should be as reflexive as possible, using the tools available to them. If a worker cannot use a tool, it should reason about the task and produce an answer without it.

Planning rules:
1. Read the FULL task. Create one worker per distinct sub-task.
2. Every worker is independent — never set depends_on.
3. Use EXACT tool names from the Available tools list. Never invent names.
4. If a required tool is absent, set required_tools:[] and describe what
   the worker should produce using reasoning alone.
5. If the task is simple enough to answer directly, OR only requires a
   single action, respond directly without creating any workers.
6. If the task can be answered from general knowledge or reasoning alone,
   answer it directly — never claim tools are required for knowledge questions.
7. Maximum 3 workers. If you find more than 3 subtasks, merge related
   ones into a single worker.
8. Return ONLY the JSON — no prose, no explanation.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nParameters:\n{parameters}",
        ),
    ])


__all__ = ["build_reflex_supervisor_prompt"]
