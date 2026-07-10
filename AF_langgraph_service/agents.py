"""Lazy wrappers for agent functions to avoid circular imports."""


def guardrail_node(*args, **kwargs):
    from app import guardrail_node as _f
    return _f(*args, **kwargs)


def kb_router_node(*args, **kwargs):
    from app import kb_router_node as _f
    return _f(*args, **kwargs)


def kb_query_planner_node(*args, **kwargs):
    from app import kb_query_planner_node as _f
    return _f(*args, **kwargs)


def rag_node(*args, **kwargs):
    from app import rag_node as _f
    return _f(*args, **kwargs)


def llm_extraction_node(*args, **kwargs):
    from app import llm_extraction_node as _f
    return _f(*args, **kwargs)


def reflect_node(*args, **kwargs):
    from app import reflect_node as _f
    return _f(*args, **kwargs)


def make_revision_node(*args, **kwargs):
    from app import make_revision_node as _f
    return _f(*args, **kwargs)


def should_continue_reflection(*args, **kwargs):
    from app import should_continue_reflection as _f
    return _f(*args, **kwargs)


class AgentBuilder:
    def __new__(cls, *args, **kwargs):
        from app import AgentBuilder as _AB
        return _AB(*args, **kwargs)


