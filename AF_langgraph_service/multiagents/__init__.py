# """
# app/
# ────
# AI Agent Backend package — multi-agent edition.

# Import from here to avoid coupling to internal module layout.
# """

# from config import logger, langsmith, TOOL_COMPACT_THRESHOLD, QDRANT_URL
# from models import (
#     LLMS,
#     AgentType,
#     AgentConfig,
#     AgentState,
#     AgentResponse,
#     TaskInput,
#     ToolDefinition,
#     KBMeta,
#     KBRouteDecision,
#     KBQueryOutput,
#     ExtractedQuery,
#     Plan,
#     PlanStep,
#     Act,
#     Response,
#     DecisionAgentInput,
#     DecisionOutput,
#     DiscoveredParameter,
#     TaskParameterAnalysis,
#     ReflectionTestRequest,
#     ReflectionTestResponse,
#     SupervisorPlan,
#     WorkerSpec,
#     WorkerResult,
# )
# from services import (
#     create_llm,
#     fetch_tool_token,
#     connect_mcp,
#     execute_decision_agent,
#     TaskParameterAnalyzer,
#     call_mcp_tool_http,
#     should_bypass_agent,
#     call_tool_directly,
#     sanitize_payload,
# )
# from tools import (
#     create_tools,
#     load_knowledge_retriever,
#     build_react_prompt,
#     build_replanner_prompt,
#     build_executor_prompt,
#     build_hierarchical_planner_prompt,
#     build_hierarchical_reflex_prompt,
#     build_kb_query_planner_prompt,
#     build_planner_prompt,
#     is_external_mcp_tool,
#     is_mcp_endpoint,
#     resolve_mcp_endpoint,
# )
# from agents import (
#     AgentBuilder,
#     reflect_node,
#     make_revision_node,
#     should_continue_reflection,
#     guardrail_node,
#     kb_router_node,
#     kb_query_planner_node,
#     rag_node,
#     llm_extraction_node,
#     unified_hybrid_retrieval,
#     has_relevant_candidate,
#     run_worker_agent,
#     execute_workers_in_parallel,
# )
# from main import app

# __all__ = [
#     # config
#     "logger", "langsmith", "TOOL_COMPACT_THRESHOLD", "QDRANT_URL",
#     # models
#     "LLMS", "AgentType", "AgentConfig", "AgentState", "AgentResponse",
#     "TaskInput", "ToolDefinition",
#     "KBMeta", "KBRouteDecision", "KBQueryOutput", "ExtractedQuery",
#     "Plan", "PlanStep", "Act", "Response",
#     "DecisionAgentInput", "DecisionOutput",
#     "DiscoveredParameter", "TaskParameterAnalysis",
#     "ReflectionTestRequest", "ReflectionTestResponse",
#     "SupervisorPlan", "WorkerSpec", "WorkerResult",
#     # services
#     "create_llm", "fetch_tool_token", "connect_mcp", "execute_decision_agent",
#     "TaskParameterAnalyzer", "call_mcp_tool_http",
#     "should_bypass_agent", "call_tool_directly", "sanitize_payload",
#     # tools
#     "create_tools", "load_knowledge_retriever",
#     "build_react_prompt", "build_replanner_prompt", "build_executor_prompt",
#     "build_hierarchical_planner_prompt", "build_hierarchical_reflex_prompt",
#     "build_kb_query_planner_prompt", "build_planner_prompt",
#     "is_external_mcp_tool", "is_mcp_endpoint", "resolve_mcp_endpoint",
#     # agents
#     "AgentBuilder", "reflect_node", "make_revision_node",
#     "should_continue_reflection", "guardrail_node",
#     "kb_router_node", "kb_query_planner_node", "rag_node",
#     "llm_extraction_node", "unified_hybrid_retrieval", "has_relevant_candidate",
#     "run_worker_agent", "execute_workers_in_parallel",
#     # app
#     "app",
# ]
"""
multiagents/
────────────
Class-based multi-agent framework for AF_langraph.

Architecture
────────────
  base/               BaseAgentGraph + AgentGraphContext  (abstract contracts)
  shared/kb/          KBPipeline — router → planner → retriever → extractor
  shared/reflection   ReflectionPipeline class
  shared/guardrails   guardrail_system_block helper
  react/              ReactGraphBuilder(BaseAgentGraph)
  planner/            PlannerGraphBuilder(BaseAgentGraph)
  reflex/             ReflexGraphBuilder(BaseAgentGraph)
  decision/           DecisionGraphBuilder(BaseAgentGraph)

Routing
───────
  agent_type == "react"    →  react.graph.ReactGraphBuilder
  agent_type == "planner"  →  planner.graph.PlannerGraphBuilder
  agent_type == "reflex"   →  reflex.graph.ReflexGraphBuilder
  agent_type == "decision" →  decision.graph.DecisionGraphBuilder
  agent_type == "none"     →  normalised to "react"

Usage
─────
    from multiagents import build_multiagent_graph

    graph  = build_multiagent_graph(agent_type, builder, task)
    result = await builder.execute(task, graph, initial_state)
"""

from multiagents.agent_factory import build_multiagent_graph

# Class-based builders — importable directly when needed.
from multiagents.react.graph import ReactGraphBuilder
from multiagents.planner.graph import PlannerGraphBuilder
from multiagents.reflex.graph import ReflexGraphBuilder
from multiagents.decision.graph import DecisionGraphBuilder

# Shared pipeline — importable for advanced use-cases.
from multiagents.shared.kb.pipeline import KBPipeline
from multiagents.shared.reflection import ReflectionPipeline
from multiagents.base.agent_graph import BaseAgentGraph, AgentGraphContext

__all__ = [
    # Primary entry point
    "build_multiagent_graph",
    # Graph builders
    "ReactGraphBuilder",
    "PlannerGraphBuilder",
    "ReflexGraphBuilder",
    "DecisionGraphBuilder",
    # Shared pipelines
    "KBPipeline",
    "ReflectionPipeline",
    # Base contracts
    "BaseAgentGraph",
    "AgentGraphContext",
]
