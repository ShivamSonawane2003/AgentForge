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
Multi-agent module for AF_langraph.

Routing logic:
  agent_type == "none"     →  Default ReAct in app.py  (this module is NOT called)
  agent_type == "react"    →  multiagents/react_agent.py
  agent_type == "planner"  →  multiagents/planner_agent.py
  agent_type == "reflex"   →  multiagents/reflex_agent.py
  agent_type == "decision" →  multiagents/decision_agent.py

Usage (from main.py or wherever AgentBuilder is invoked):

    from multiagents import build_multiagent_graph

    agent_type = input.config.agent_type   # comes from the API request

    if agent_type == "none":
        graph = builder.build_graph(task, tool_tokens=resolved_tool_tokens)  # unchanged app.py default
    else:
        graph = build_multiagent_graph(agent_type, builder, task)

    result = await builder.execute(task, graph, initial_state)
"""

from multiagents.agent_factory import build_multiagent_graph

__all__ = ["build_multiagent_graph"]
