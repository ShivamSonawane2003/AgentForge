"""
shared/reflection.py
─────────────────────
ReflectionPipeline — self-critique and revision loop for any agent.

Usage in a graph builder::

    rp = ReflectionPipeline(ctx.llm, ctx.config, agent_executor)
    if rp.is_enabled:
        rp.wire_graph(graph, entry_node="agent")

wire_graph() adds the reflect and revise nodes and connects them in
a loop.  The loop terminates when quality is acceptable or max_reflections
is reached.

Backward-compatible module-level functions (reflect_node, make_revision_node,
should_continue_reflection) are preserved so existing callers are unaffected.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END, StateGraph

from models import AgentState
from multiagents.shared.helpers import safe_parameters
from multiagents.core.logger import get_logger

logger = get_logger("shared.reflection")


# ─────────────────────────────────────────────────────────────────────────────
# Prompt (shared by class and legacy functions)
# ─────────────────────────────────────────────────────────────────────────────

def _build_reflection_prompt() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([
        (
            "system",
            "You are an evaluation agent. Assess the assistant response for correctness, "
            "completeness, clarity, and safety.\n"
            "Return ONLY valid JSON:\n"
            '{"quality": "good|needs_improvement|poor", "issues": [], '
            '"improvements": [], "follow_up_needed": true|false, "confidence": 0.0}',
        ),
        (
            "human",
            "User interaction:\n{messages}\n\n"
            "Additional input/context:\n{parameters}\n\n"
            "Final response:\n{response}",
        ),
    ])


# ─────────────────────────────────────────────────────────────────────────────
# Class
# ─────────────────────────────────────────────────────────────────────────────

class ReflectionPipeline:
    """
    Self-critique and revision pipeline.

    Parameters
    ----------
    llm : BaseLanguageModel
    config : AgentConfig
    agent_executor : AgentExecutor | None
        Used in the revision node to re-invoke the agent.
        Pass None for agents that do not support revision (Reflex, Decision).
    """

    NODE_REFLECT = "reflect"
    NODE_REVISE  = "revise"

    def __init__(self, llm: Any, config: Any, agent_executor: Any = None) -> None:
        self._llm            = llm
        self._config         = config
        self._agent_executor = agent_executor
        self._chain          = _build_reflection_prompt() | llm | StrOutputParser()

    # ── Public ────────────────────────────────────────────────────────────────

    @property
    def is_enabled(self) -> bool:
        return bool(getattr(self._config, "think_back", False))

    def wire_graph(self, graph: StateGraph, entry_node: str) -> None:
        """
        Append reflect → revise loop after *entry_node*.

        Adds NODE_REFLECT and NODE_REVISE to the graph and connects:
          entry_node → reflect → (revise → reflect)* → END
        """
        graph.add_node(self.NODE_REFLECT, self.reflect_node)
        graph.add_node(self.NODE_REVISE,  self.revise_node)
        graph.add_edge(entry_node, self.NODE_REFLECT)
        graph.add_conditional_edges(
            self.NODE_REFLECT,
            self._should_continue,
            {"revise": self.NODE_REVISE, END: END},
        )
        graph.add_edge(self.NODE_REVISE, self.NODE_REFLECT)
        logger.info("[ReflectionPipeline] wired after '%s'", entry_node)

    def reflect_node(self, state: AgentState) -> AgentState:
        """Evaluate the latest response and mark needs_revision."""
        if not self.is_enabled:
            return state

        messages       = state.get("messages", [])
        final_response = state.get("response") or (messages and messages[-1].content) or ""
        if not final_response:
            return state
        if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
            state["needs_revision"] = False
            return state

        try:
            raw = self._chain.invoke({
                "messages":   "\n".join(getattr(m, "content", "") for m in messages[-4:]),
                "parameters": safe_parameters(state.get("parameters")),
                "response":   final_response,
            })
            reflection = json.loads(raw)
        except Exception as exc:
            logger.warning("[ReflectionPipeline] reflect failed: %s", exc)
            reflection = {
                "quality": "unknown", "issues": [], "improvements": [],
                "follow_up_needed": False, "confidence": 0.0,
            }

        needs_revision = (
            reflection.get("quality") in ("poor", "needs_improvement")
            or reflection.get("follow_up_needed", False)
        )
        state["reflection"]       = reflection
        state["needs_revision"]   = needs_revision
        state["reflection_count"] = state.get("reflection_count", 0) + 1
        logger.info("[ReflectionPipeline] quality=%s needs_revision=%s", reflection.get("quality"), needs_revision)
        return state

    async def revise_node(self, state: AgentState) -> AgentState:
        """Re-invoke the agent with reflection feedback to produce a better response."""
        if self._agent_executor is None:
            return state
        feedback = state.get("reflection", {})
        prev     = state.get("response", "")
        prompt   = (
            f"Revise the previous answer based on this feedback.\n\n"
            f"Previous:\n{prev}\n\n"
            f"Feedback:\n{json.dumps(feedback, indent=2)}\n\n"
            "Provide an improved response."
        )
        try:
            result  = await self._agent_executor.ainvoke({"input": prompt})
            revised = result.get("output", "")
            state["response"] = revised
            state["messages"] = list(state.get("messages", [])) + [AIMessage(content=revised)]
        except Exception as exc:
            logger.warning("[ReflectionPipeline] revision failed: %s", exc)
        return state

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _should_continue(state: AgentState) -> str:
        if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
            return END
        return "revise" if state.get("needs_revision") else END


# ─────────────────────────────────────────────────────────────────────────────
# Backward-compatible module-level API (kept for existing callers)
# ─────────────────────────────────────────────────────────────────────────────

def reflect_node(state: AgentState, llm: Any, config: Any) -> AgentState:
    """Legacy function — delegates to ReflectionPipeline."""
    pipeline = ReflectionPipeline(llm=llm, config=config)
    return pipeline.reflect_node(state)


def make_revision_node(agent_executor: Any) -> Callable:
    """Legacy factory — returns an async revision callable."""
    pipeline = ReflectionPipeline(llm=None, config=None, agent_executor=agent_executor)
    return pipeline.revise_node


def should_continue_reflection(state: AgentState) -> str:
    """Legacy routing function."""
    return ReflectionPipeline._should_continue(state)

