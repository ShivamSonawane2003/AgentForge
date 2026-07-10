"""
shared/kb/
──────────
Knowledge-base pipeline classes used by every agent that has KB access.

Each class owns one stage of the pipeline:

    KBRouter        →  decides *which* collections to query
    KBQueryPlanner  →  generates semantic search queries
    RAGRetriever    →  runs vector search and formats context
    LLMExtractor    →  extracts structured data from retrieved candidates
    KBPipeline      →  assembles all four and wires them into a LangGraph

Import only KBPipeline unless you need a specific stage standalone:

    from multiagents.shared.kb import KBPipeline
    pipeline = KBPipeline(builder, task)
    pipeline.wire_graph(graph, next_node="agent")
"""

from multiagents.shared.kb.router import KBRouter
from multiagents.shared.kb.query_planner import KBQueryPlanner
from multiagents.shared.kb.retriever import RAGRetriever
from multiagents.shared.kb.extractor import LLMExtractor
from multiagents.shared.kb.pipeline import KBPipeline

__all__ = [
    "KBRouter",
    "KBQueryPlanner",
    "RAGRetriever",
    "LLMExtractor",
    "KBPipeline",
]

