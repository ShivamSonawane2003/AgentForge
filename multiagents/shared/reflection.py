from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END

from models import AgentState
from multiagents.shared.helpers import safe_parameters
from multiagents.core.logger import get_logger

logger = get_logger("shared.reflection")


def _build_reflection_prompt() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        ("system", "Evaluate assistant response and return JSON quality assessment."),
        ("human",
         "User interaction:\n{messages}\n\n"
         "Additional input/context:\n{parameters}\n\n"
         "Final response:\n{response}"),
    ])


def reflect_node(state: AgentState, llm: Any, config: Any) -> AgentState:
    """Evaluate the last response and flag whether revision is needed."""
    if not getattr(config, "think_back", False):
        return state

    messages = state.get("messages", [])
    final_response = state.get("response") or (messages and messages[-1].content) or ""
    if not final_response:
        return state
    if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
        state["needs_revision"] = False
        return state

    chain = _build_reflection_prompt() | llm | StrOutputParser()
    try:
        raw = chain.invoke({
            "messages":   "\n".join(getattr(m, "content", "") for m in messages[-4:]),
            "parameters": safe_parameters(state.get("parameters")),
            "response":   final_response,
        })
        reflection = json.loads(raw)
    except Exception:
        reflection = {
            "quality": "unknown", "issues": [], "improvements": [],
            "follow_up_needed": False, "confidence": 0.0,
        }

    state["reflection"] = reflection
    state["needs_revision"] = (
        reflection.get("quality") in ["poor", "needs_improvement"]
        or reflection.get("follow_up_needed", False)
    )
    state["reflection_count"] = state.get("reflection_count", 0) + 1
    return state


def make_revision_node(agent_executor: Any):
    """Factory that returns a revision node closed over *agent_executor*."""
    async def revision_node(state: AgentState) -> AgentState:
        if agent_executor is None:
            return state
        feedback = state.get("reflection", {})
        prev = state.get("response", "")
        prompt = (
            f"Revise the previous answer.\n"
            f"Previous:\n{prev}\n"
            f"Feedback:\n{json.dumps(feedback, indent=2)}"
        )
        result = await agent_executor.ainvoke({"input": prompt})
        revised = result.get("output", "")
        state["response"] = revised
        state["messages"] = list(state.get("messages", [])) + [AIMessage(content=revised)]
        return state

    return revision_node


def should_continue_reflection(state: AgentState) -> str:
    if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
        return END
    return "revise" if state.get("needs_revision") else END

