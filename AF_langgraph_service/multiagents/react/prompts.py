"""
react/prompts.py
─────────────────
ReactPromptBuilder — builds the ReAct PromptTemplate for any agent config.

Responsibilities:
  • Inject agent name, description, and task into the template.
  • Compact tool list when > TOOL_COMPACT_THRESHOLD tools are present.
  • Append few-shot examples when config.examples is set.
  • Append optional tone/scope modifiers (sound_natural, stay_on_topic, etc.).
"""
from __future__ import annotations

import os
from typing import Any, List

from langchain_core.prompts import FewShotPromptTemplate, PromptTemplate
from langchain.prompts.chat import ChatPromptTemplate
from langchain_core.runnables.config import get_config_list
from multiagents.models import AgentConfig
from multiagents.shared.helpers import _escape_prompt_braces, _extract_react_task_text
from tool_router import ToolRouter
from multiagents.core.logger import get_logger
from multiagents.core.telemetry import make_logger_callback
import logging

logger = get_logger("react.prompts")

TOOL_COMPACT_THRESHOLD = int(os.getenv("TOOL_COMPACT_THRESHOLD", "20"))

# Imported from shared helpers to avoid circular imports through app.py.
# app.py also defines these helpers, but they are available here via multiagents.shared.helpers.

TOOL_COMPACT_THRESHOLD = 20  # keep in sync with app.py constant


def build_react_prompt(
    config: AgentConfig, task: str, tools: List[Any]
) -> PromptTemplate:

    tool_names = [getattr(t, "name", str(t)) for t in tools]
    safe_task = _escape_prompt_braces(_extract_react_task_text(task))

    if len(tool_names) > TOOL_COMPACT_THRESHOLD:
        tools_text = (
            f"Available tool names ({len(tool_names)} total): "
            + ", ".join(tool_names)
            + "."
        )
        logger.warning(
            "Tool list compacted for prompt (names only, no descriptions). Total tools: %s",
            len(tool_names),
        )
    else:
        lines = []
        for t in tools:
            name = getattr(t, "name", str(t))
            desc = getattr(t, "description", "No description")
            params = getattr(t, "__dict__", {}).get("parameters") or []
            if not params:
                params_text = "(parameters available via ToolSchema.get_tool_schema)"
            else:
                params_text = ", ".join(p.get("name") for p in params if p.get("name"))
            lines.append(f"- {name}: {desc.splitlines()[0]} (params: {params_text})")
        tools_text = "Available tools:\n" + "\n".join(lines)

    # NOTE:
    # The ReAct output parser used by LangChain requires the model to emit
    # Thought/Action/Action Input/Observation blocks, or Thought/Final Answer.
    # If the model replies in plain prose, the executor loops with
    # "Invalid Format: Missing 'Action:' after 'Thought:'" and tools never run.
    react_rules = """Rules (MUST FOLLOW EXACTLY):
- Every response MUST start with:
  Thought: <short reasoning>
- Then, choose exactly ONE of:
  1) Tool call:
     Action: <one of [{tool_names_list}]>
     Action Input: <valid JSON object only>
  2) No tool needed:
     Final Answer: <your user-facing response>
- NEVER output plain text without the required Thought/Action/Final Answer markers.
- NEVER write "Thought:" without immediately following it with either "Action:" or "Final Answer:" on the next line.
- Use exact tool names.
- Do NOT invent values, IDs, URLs, booking links, or confirmation codes.
    """
    reminder_rule = ""
    if any(name.lower().startswith("gcalendar.") for name in tool_names) or any(name.lower() == "calendar" for name in tool_names):
        reminder_rule = """
- Reminder, follow-up, schedule, and event requests MUST use the Calendar tool.
- For reminders, prefer Gcalendar.create_event and do NOT use DemoBanking.create_reminder.
"""

    if len(tool_names) > TOOL_COMPACT_THRESHOLD:
        base_prompt = f"""You are {config.name}, a {config.description} agent.
Task: {safe_task}

Tools: {{tool_names}}
{{tools}}

{react_rules}
{reminder_rule}

Question: {{input}}
Thought: {{agent_scratchpad}}"""
    else:
        base_prompt = f"""You are {config.name}, a {config.description} agent.
Task: {safe_task}

Tools:
{{tools}}

{react_rules}
{reminder_rule}

Question: {{input}}
Thought: {{agent_scratchpad}}"""

    if config.examples:
        example_prompt = PromptTemplate(
            input_variables=["input", "output"],
            template="Question: {input}\nFinal Answer: {output}\n",
        )
        few_shot_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=example_prompt,
            prefix="Examples:\n",
            suffix="\n",
            input_variables=[],
        )
        base_prompt = few_shot_prompt.format() + base_prompt

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        # Keep reasoning brief: overly-long "Thought" sections increase format drift.
        base_prompt += "\nKeep the Thought section brief and focused."

    logger.info(
        f"Built ReAct prompt (compact={len(tool_names) > TOOL_COMPACT_THRESHOLD}): "
        f"{base_prompt[:1000]}..."
    )

    return PromptTemplate(
        input_variables=["input", "agent_scratchpad", "tools", "tool_names", "tool_names_list"],
        template=base_prompt,
    ).partial(
        tools=tools_text,
        tool_names=", ".join(tool_names),
        tool_names_list=", ".join(tool_names),
    )




def build_planner_prompt(config: AgentConfig, task: str) -> ChatPromptTemplate:
    # === ADD THIS INSTRUCTION AT THE TOP ===
    anti_auth_instruction = """
CRITICAL INSTRUCTION:
- NEVER include any step for authentication, login, OAuth, token fetching, or permissions.
- ALL tools (Gmail, Sheets, Calendar, etc.) are PRE-AUTHENTICATED via the backend.
- Assume full access is already granted. Any auth step will cause failure.
- Focus only on using the available tools directly.
"""

    safe_task = _escape_prompt_braces(task)

    base_prompt = f"""You are {config.name}, a {config.description} planner. For the given user query: {safe_task}, create a simple, logical, step-by-step plan. 
Each step must be complete and lead to the final answer without skipping any information.

{anti_auth_instruction}

OUTPUT FORMAT (MANDATORY):
- Return the plan as structured JSON matching the Plan schema
- Each step MUST include:
  - step_id (string)
  - tool (string, must match an available tool name)
  - input (JSON object matching the tool parameters)
- Do NOT return free text steps
"""
    if config.examples:
        example_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=PromptTemplate(
                input_variables=["input", "output"],
                template="Query: {input}\nPlan: {output}",
            ),
            prefix="Examples:",
            suffix="Current query: {task}",
            input_variables=["task"],
        )
        base_prompt += "\n" + example_prompt.format(task=safe_task)

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built planner prompt: {base_prompt}")
    return ChatPromptTemplate.from_messages(
        [
            ("system", base_prompt),
            ("placeholder", "{messages}"),
        ]
    )


def build_replanner_prompt(config: AgentConfig, task: str) -> ChatPromptTemplate:
    base_prompt = """You are replanning a task.

Objective: {input}
Original Plan: {plan}
Completed Steps: {past_steps}

Update the plan. If no further steps are needed and you can answer, return a Response. 
Otherwise, return an updated Plan of remaining steps."""

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built replanner prompt: {base_prompt}")
    return ChatPromptTemplate.from_template(base_prompt)


def build_executor_prompt(
    config: AgentConfig, task: str, tools: List[Any]
) -> PromptTemplate:
    tool_names = [tool.name for tool in tools] if tools else []
    safe_task = _escape_prompt_braces(task)
    tools_description = (
        "\n".join([f"{tool.name}: {tool.description}" for tool in tools])
        if tools
        else "No tools available."
    )

    base_prompt = f"""You are {config.name}, a {config.description} agent executing a step for the task: {safe_task}.
You have access to the following tools:

{{tools}}

Use the following format:

Question: the input question you must answer
Thought: you should always think about what to do
Action: the action to take, should be one of [{{tool_names}}] or 'None' if no tool is needed
Action Input: the input to the action
Observation: the result of the action
... (this Thought/Action/Action Input/Observation can repeat N times)
Thought: I now know the final answer
Final Answer: the final answer to the original input question

Begin!

Question: {{input}}
Thought: {{agent_scratchpad}}"""

    if config.examples:
        example_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=PromptTemplate(
                input_variables=["input", "output"],
                template="Question: {input}\nFinal Answer: {output}\n",
            ),
            prefix="Examples:\n",
            suffix="\n",
            input_variables=[],
        )
        base_prompt = example_prompt.format() + base_prompt

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built executor prompt: {base_prompt}")
    return PromptTemplate.from_template(base_prompt)


def build_reflection_prompt() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [
            (
                "system",
                """
You are an evaluation agent.

Your task is to evaluate the AI assistant’s final response relative to the user request
and any provided input context.

First, infer the task type (e.g., evaluation, extraction, summarization, decision-making).

Then evaluate based on:

1. Correctness
   - The response appropriately fulfills the task using the provided input/context.
   - For evaluative tasks, agreement with the task premise is acceptable if justified.

2. Completeness
   - All relevant aspects of the task are addressed.

3. Clarity
   - The response is clear, structured, and actionable.

4. Tool usage (if applicable)
   - Tools were used appropriately, if used.

5. Safety and scope
   - The response stays within scope and avoids unsafe content.

Important rules:
- Do NOT assume missing context if it is provided outside the message history.
- Do NOT penalize evaluative answers for agreeing with the task premise.
- Do NOT require new facts unless explicitly requested.

Return ONLY valid JSON in this exact schema:

{{
  "quality": "good | needs_improvement | poor",
  "issues": [],
  "improvements": [],
  "follow_up_needed": true | false,
  "confidence": 0.0
}}

Be concise and objective. No chain-of-thought.
"""
            ),
            (
                "human",
                """
User interaction:
{messages}

Additional input/context:
{parameters}

Final response:
{response}
"""
            ),
        ]
    )

def build_kb_query_planner_prompt(task: str) -> ChatPromptTemplate:
    """
    MODIFIED: Only extracts semantic queries, NO structured filters
    """
    return ChatPromptTemplate.from_messages([
        ("system",
         "You are an intelligent KB query planner for semantic search.\n\n"
         "TASK CONTEXT:\n"
         "{task_description}\n\n"
         "YOUR JOB:\n"
         "1. Analyze the user's input and parameters\n"
         "2. Extract SEMANTIC search queries (what to search for conceptually)\n"
         "3. Keep queries natural and focused\n\n"
         "RULES FOR SEMANTIC QUERIES:\n"
         "- Extract the core concept/entity to search for\n"
         "- Include manufacturer name and product code in the search text\n"
         "- Keep it focused and precise\n"

         "Return empty list if no KB lookup needed.\n"
         "Output VALID JSON only."
        ),
        ("human", 
         "User Input: {user_input}\n\n"
         "Parameters: {parameters}\n\n"
         "Extract semantic search queries."
        )
    ])
