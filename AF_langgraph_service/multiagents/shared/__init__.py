"""
shared/
────────
Utilities shared across all agent modules.

Imports
───────
    from multiagents.shared import safe_parameters, inject_kb
    from multiagents.shared import guardrail_system_block
    from multiagents.shared import reflect_node, make_revision_node, should_continue_reflection
"""
from multiagents.shared.helpers import safe_parameters, inject_kb
from multiagents.shared.guardrails import guardrail_system_block
from multiagents.shared.reflection import (
    reflect_node,
    make_revision_node,
    should_continue_reflection,
)

__all__ = [
    "safe_parameters",
    "inject_kb",
    "guardrail_system_block",
    "reflect_node",
    "make_revision_node",
    "should_continue_reflection",
]

