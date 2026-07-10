"""
base/
─────
Abstract contracts shared by every agent graph builder.

Import from here to stay decoupled from internal layout:

    from multiagents.base import BaseAgentGraph, AgentGraphContext
"""

from multiagents.base.agent_graph import AgentGraphContext, BaseAgentGraph

__all__ = ["AgentGraphContext", "BaseAgentGraph"]

