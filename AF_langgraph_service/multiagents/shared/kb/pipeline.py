# docker compose up -d --build mcp-service
"""
shared/kb/pipeline.py
──────────────────────
KBPipeline — assembles KBRouter → KBQueryPlanner → RAGRetriever → LLMExtractor
into a LangGraph sub-pipeline and wires it into any agent's StateGraph.

Usage (from any graph builder)::

    from multiagents.shared.kb import KBPipeline

    pipeline = KBPipeline(ctx)          # ctx is AgentGraphContext
    if pipeline.is_enabled:
        pipeline.wire_graph(graph, next_node="agent")
        # entry point is set to kb_router automatically
    else:
        graph.set_entry_point("agent")

Design notes
────────────
• ``wire_graph`` builds a closure over ``next_node`` so the conditional-edge
  function always knows the bypass target — no module-level sentinel strings,
  no monkey-patching.
• Node names are class-level constants so every agent sees the same names.
• ``entry=True`` (default) calls ``set_entry_point(NODE_ROUTER)``.
  Pass ``entry=False`` only when you need to set the entry point yourself.
"""
from __future__ import annotations

from typing import Any

from langgraph.graph import StateGraph

from multiagents.core.logger import get_logger
from multiagents.shared.kb.extractor import LLMExtractor
from multiagents.shared.kb.query_planner import KBQueryPlanner
from multiagents.shared.kb.retriever import RAGRetriever
from multiagents.shared.kb.router import KBRouter

logger = get_logger("shared.kb.pipeline")


class KBPipeline:
    """
    Assembles the four-stage KB pipeline for any agent graph.

    Parameters
    ----------
    ctx : AgentGraphContext | _AdapterLike
        Must expose: .llm, .config, .task, .knowledge_bases, .default_kb_id
    """

    # Node names — identical across every agent that uses this pipeline.
    NODE_ROUTER  = "kb_router"
    NODE_PLANNER = "kb_query_planner"
    NODE_RAG     = "rag"
    NODE_EXTRACT = "llm_extraction"

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

        self._router = KBRouter(
            llm=ctx.llm,
            knowledge_bases=ctx.knowledge_bases,
            default_kb_id=ctx.default_kb_id,
        )
        self._planner = KBQueryPlanner(
            llm=ctx.llm,
            config=ctx.config,
            task=getattr(ctx, "task", ""),
        )
        self._retriever = RAGRetriever(agent_config=ctx.config)
        self._extractor = LLMExtractor(
            llm=ctx.llm,
            config=ctx.config,
            task=getattr(ctx, "task", ""),
        )

    # ── Public ────────────────────────────────────────────────────────────────

    @property
    def is_enabled(self) -> bool:
        """True when at least one KB is attached to this agent."""
        return bool(self._ctx.knowledge_bases)

    def wire_graph(
        self,
        graph: StateGraph,
        next_node: str,
        entry: bool = True,
    ) -> None:
        """
        Add all four KB nodes and their edges to *graph*.

        The conditional edge from kb_router uses a closure over *next_node*
        so the bypass route is always correct regardless of which node follows
        the KB pipeline in a given agent.

        Parameters
        ----------
        graph : StateGraph
            In-progress agent graph (not yet compiled).
        next_node : str
            Name of the node that follows the KB pipeline
            (e.g. "agent", "supervisor", "reflex_supervisor", "router").
        entry : bool
            When True (default), sets kb_router as the graph entry point.
        """
        logger.info(
            "[KBPipeline] wiring nodes=%s next_node=%r entry=%s kb_count=%d",
            [self.NODE_ROUTER, self.NODE_PLANNER, self.NODE_RAG, self.NODE_EXTRACT],
            next_node, entry, len(self._ctx.knowledge_bases),
        )

        # Register nodes.
        graph.add_node(self.NODE_ROUTER,  self._router.as_node())
        graph.add_node(self.NODE_PLANNER, self._planner.as_node())
        graph.add_node(self.NODE_RAG,     self._retriever.as_node())
        graph.add_node(self.NODE_EXTRACT, self._extractor.as_node())

        # Conditional edge: KB needed → planner; KB not needed → next_node.
        # The routing function is a closure over next_node — no sentinel strings.
        graph.add_conditional_edges(
            self.NODE_ROUTER,
            self._make_router_condition(next_node),
            {
                self.NODE_PLANNER: self.NODE_PLANNER,
                next_node:         next_node,
            },
        )

        # Linear edges through the rest of the pipeline.
        graph.add_edge(self.NODE_PLANNER, self.NODE_RAG)
        graph.add_edge(self.NODE_RAG,     self.NODE_EXTRACT)
        graph.add_edge(self.NODE_EXTRACT, next_node)

        if entry:
            graph.set_entry_point(self.NODE_ROUTER)

        logger.info("[KBPipeline] wired — entry_point=%s", self.NODE_ROUTER if entry else "(caller manages)")

    # ── Private ───────────────────────────────────────────────────────────────

    @staticmethod
    def _make_router_condition(next_node: str):
        """
        Return a routing function closed over *next_node*.

        LangGraph calls this function after the kb_router node executes.
        The return value must match a key in the mapping dict passed to
        add_conditional_edges.
        """
        def _route(state: Any) -> str:
            if state.get("collections") or state.get("selected_kb_ids"):
                logger.debug("[KBPipeline] router → kb_query_planner (KB needed)")
                return KBPipeline.NODE_PLANNER
            logger.info("[KBPipeline] router → %r (KB not needed)", next_node)
            return next_node

        # Give it a stable name for LangGraph introspection / tracing.
        _route.__name__ = f"_kb_route_to_{next_node}"
        return _route

