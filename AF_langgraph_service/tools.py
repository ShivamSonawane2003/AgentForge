"""Lazy wrappers to avoid circular imports with app.py."""

from langchain.prompts.chat import ChatPromptTemplate


def create_tools(*args, **kwargs):
    from app import create_tools as _f
    return _f(*args, **kwargs)


def build_react_prompt(*args, **kwargs):
    from app import build_react_prompt as _f
    return _f(*args, **kwargs)


def build_planner_prompt(*args, **kwargs):
    from app import build_planner_prompt as _f
    return _f(*args, **kwargs)


def build_replanner_prompt(*args, **kwargs):
    from app import build_replanner_prompt as _f
    return _f(*args, **kwargs)


def build_executor_prompt(*args, **kwargs):
    from app import build_executor_prompt as _f
    return _f(*args, **kwargs)


def build_kb_query_planner_prompt(*args, **kwargs):
    from app import build_kb_query_planner_prompt as _f
    return _f(*args, **kwargs)


def build_hierarchical_planner_prompt(config, task: str):
    return build_planner_prompt(config, task)


def build_hierarchical_reflex_prompt(config, task: str):
    return build_planner_prompt(config, task)

