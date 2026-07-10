"""Decision-specific prompt builders."""
from __future__ import annotations

from langchain.prompts.chat import ChatPromptTemplate
from langchain_core.prompts import PromptTemplate


def build_router_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Router for '{agent_name}'.
{guardrails_text}

Analyse the incoming task and output a JSON object with these fields:
  route            : "direct" | "analysis_only" | "full_pipeline" | "clarify"
  complexity_score : "low" | "medium" | "high" | "very_high"
  risk_level       : "low" | "medium" | "high" | "critical"
  domains          : list of knowledge domains relevant to this task
  reasoning        : one-sentence justification for your route choice
  missing_params   : list of parameter names that are missing (empty list if none)

Routing guidelines:
- "direct"        → trivial or factual tasks that need no analysis.
- "analysis_only" → moderate tasks requiring research but no evaluation step.
- "full_pipeline" → complex or high-risk tasks needing full analysis + evaluation.
- "clarify"       → critical information is missing; cannot proceed without it.

Return ONLY valid JSON — no markdown, no explanation.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nParameters:\n{parameters}\n\nTools available:\n{tools_available}",
        ),
    ])


def build_context_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Context Collector for '{agent_name}'.
{guardrails_text}

Summarise all relevant context needed to analyse the task.
Include: key facts from parameters, domain knowledge, constraints, and assumptions.
Output a concise context summary — no JSON, just clear prose.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nParameters:\n{parameters}\n\n"
            "Complexity: {complexity}\nRisk level: {risk_level}\nDomains: {domains}",
        ),
    ])


def build_analyst_react_prompt(agent_name: str, guardrails_text: str) -> PromptTemplate:
    safe_name = agent_name.replace("{", "{{").replace("}", "}}")
    safe_guard = guardrails_text.replace("{", "{{").replace("}", "}}")
    return PromptTemplate(
        input_variables=["task", "context_summary", "complexity", "risk_level", "domains",
                         "agent_scratchpad", "tools", "tool_names"],
        template=(
            f"You are the Analyst for '{safe_name}'.\n"
            f"{safe_guard}\n\n"
            "Analyse the task using available tools. Be thorough but efficient.\n\n"
            "Task: {task}\n"
            "Context summary: {context_summary}\n"
            "Complexity: {complexity}\nRisk level: {risk_level}\nDomains: {domains}\n\n"
            "You have access to the following tools:\n{tools}\n\n"
            "FORMAT:\n"
            "Question: the input question you must answer\n"
            "Thought: reasoning step\n"
            "Action: one of [{tool_names}]\n"
            "Action Input: pure JSON object\n"
            "Observation: result of the action\n"
            "... (repeat as needed)\n"
            "Final Answer: the final analysis\n\n"
            "Begin!\n\n"
            "Question: {task}\n"
            "Thought: {agent_scratchpad}\n"
        ),
    )


def build_analyst_plain_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Analyst for '{agent_name}'.
{guardrails_text}

You have no tools. Analyse the task using the context provided.
Be thorough, identify key factors, risks, and considerations.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nContext summary:\n{context_summary}\n\n"
            "Complexity: {complexity}\nRisk level: {risk_level}\nDomains: {domains}",
        ),
    ])


def build_evaluator_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Evaluator for '{agent_name}'.
{guardrails_text}

Compare and evaluate the options against the given criteria.
Provide a structured evaluation with pros/cons and a ranking.
Be objective and consider the complexity and risk level.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nAnalysis:\n{analysis}\n\n"
            "Options:\n{options}\n\nCriteria:\n{criteria}\n\n"
            "Complexity: {complexity}\nRisk level: {risk_level}\nDomains: {domains}",
        ),
    ])


def build_decider_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Decider for '{agent_name}'.
{guardrails_text}

Make a clear, actionable decision based on the input provided.
State the decision, key reasoning, and any caveats or next steps.
Be decisive — avoid hedging unless the risk level warrants it.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nDecision input:\n{decision_input}\n\n"
            "Complexity: {complexity}\nRisk level: {risk_level}\nDomains: {domains}",
        ),
    ])


def build_clarify_prompt(agent_name: str, guardrails_text: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            f"""You are the Clarification agent for '{agent_name}'.
{guardrails_text}

The task cannot proceed because required information is missing.
Generate a clear, specific request for the missing parameters.
Be polite and explain why each piece of information is needed.""",
        ),
        (
            "human",
            "Task:\n{task}\n\nMissing parameters:\n{missing_parameters}\n\n"
            "Risk level: {risk_level}\nDomains: {domains}",
        ),
    ])


__all__ = [
    "build_router_prompt",
    "build_context_prompt",
    "build_analyst_react_prompt",
    "build_analyst_plain_prompt",
    "build_evaluator_prompt",
    "build_decider_prompt",
    "build_clarify_prompt",
]

