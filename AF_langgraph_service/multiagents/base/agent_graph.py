"""
base/agent_graph.py
────────────────────
Abstract base class and immutable context dataclass for every agent graph builder.

Every concrete agent (React, Planner, Reflex, Decision) must:
  1. Inherit from BaseAgentGraph.
  2. Implement build() → StateGraph.

AgentGraphContext is an immutable snapshot of the builder state at graph-
construction time.  All node factories read from it so closures are pure and
no node silently mutates shared builder attributes.

Memory policy
─────────────
Agents are stateless.  Conversation history is injected into the initial state
by the caller via ``state["messages"]`` before each graph invocation.
There is no memory object anywhere in this context or its subclasses.
"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, List, Optional

from langgraph.graph import StateGraph

from multiagents.core.logger import get_logger
from multiagents.core.telemetry import make_logger_callback

logger = get_logger("base.agent_graph")


# ─────────────────────────────────────────────────────────────────────────────
# Immutable context snapshot
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class AgentGraphContext:
    """
    Immutable snapshot of the AgentBuilder state at graph-construction time.

    Passed to every node factory.  No mutable state, no memory object.
    """

    # LangChain primitives
    llm: Any
    tools: List[Any]
    config: Any

    # Execution metadata
    session_id: str
    run_id: Optional[str]
    node_id: Optional[str]
    agent_id: Optional[Any]
    bot_id: Optional[str]
    diagram_id: Optional[Any]

    # KB config
    knowledge_bases: List[Any]
    default_kb_id: Optional[int]

    # Telemetry
    logger_callback: Any

    # Raw builder reference (for edge cases that need it)
    builder: Any

    # Task string as provided at graph-build time
    task: str


# ─────────────────────────────────────────────────────────────────────────────
# Abstract base
# ─────────────────────────────────────────────────────────────────────────────

class BaseAgentGraph(ABC):
    """
    Abstract base for all four agent graph builders.

    Subclasses implement only build() — context setup and telemetry are handled here.

    Usage::

        class ReactGraphBuilder(BaseAgentGraph):
            def build(self) -> StateGraph:
                ctx = self.ctx
                ...
                return graph

        graph = ReactGraphBuilder(builder, task).build()
    """

    def __init__(self, builder: Any, task: str) -> None:
        self._builder = builder
        self._task    = task
        self._ctx: AgentGraphContext = self._make_context()

    @property
    def ctx(self) -> AgentGraphContext:
        """Read-only context snapshot.  Never mutate this."""
        return self._ctx

    @abstractmethod
    def build(self) -> StateGraph:
        """Build and return an *uncompiled* LangGraph StateGraph."""

    # ── Private ───────────────────────────────────────────────────────────────

    def _get_event_loop(self) -> asyncio.AbstractEventLoop:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.new_event_loop()

    def _make_context(self) -> AgentGraphContext:
        builder = self._builder
        task    = self._task
        loop    = self._get_event_loop()

        logger_callback = make_logger_callback(
            run_id=getattr(builder, "run_id", None),
            node_id=getattr(builder, "node_id", None),
            agent_id=getattr(builder, "agent_id", None),
            bot_id=getattr(builder, "bot_id", None),
            diagram_id=getattr(builder, "diagram_id", None),
            loop=loop,
        )

        # Expose on builder so AgentBuilder.execute() can close it cleanly.
        builder.logger_callback = logger_callback

        ctx = AgentGraphContext(
            llm=builder.llm,
            tools=list(builder.tools or []),
            config=builder.config,
            session_id=(
                getattr(builder, "session_id", None)
                or getattr(builder, "run_id", "")
                or ""
            ),
            run_id=getattr(builder, "run_id", None),
            node_id=getattr(builder, "node_id", None),
            agent_id=getattr(builder, "agent_id", None),
            bot_id=getattr(builder, "bot_id", None),
            diagram_id=getattr(builder, "diagram_id", None),
            knowledge_bases=list(getattr(builder, "knowledge_bases", []) or []),
            default_kb_id=getattr(builder, "default_kb_id", None),
            logger_callback=logger_callback,
            builder=builder,
            task=task,
        )

        logger.debug(
            "[%s] context built session=%r tools=%d kb=%d",
            type(self).__name__,
            ctx.session_id,
            len(ctx.tools),
            len(ctx.knowledge_bases),
        )
        return ctx

