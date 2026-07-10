# import json
# from typing import Any, Dict, List, Optional

# from langchain_core.messages import AIMessage
# from langchain_core.output_parsers import StrOutputParser
# from langchain.prompts.chat import ChatPromptTemplate
# from langgraph.graph import END

# from config import logger
# from models import AgentConfig, AgentState, ResponseLength, responsebehaviour


# def extract_structured(tool_result: Any) -> Optional[Dict]:
#     try:
#         observation = tool_result[1] if isinstance(tool_result, tuple) and len(tool_result) == 2 else tool_result
#         if isinstance(observation, dict):
#             return observation.get("structuredContent") or observation.get("result")
#     except Exception as e:
#         logger.debug("[helpers] extract_structured failed: %s", e)
#     return None


# def safe_parameters(params, max_chars: int = 1500) -> str:
#     if not params:
#         return "{}"
#     raw = json.dumps(params, ensure_ascii=False)
#     if len(raw) <= max_chars:
#         return raw
#     return json.dumps({k: "[omitted]" for k in list(params.keys())[:10]})


# def guardrail_system_block(config: AgentConfig) -> str:
#     g = config.guardrails
#     lines: List[str] = []
#     restrictions = []
#     if g.no_financial_advice:
#         restrictions.append("Do NOT provide financial advice.")
#     if g.no_medical_advice:
#         restrictions.append("Do NOT provide medical advice.")
#     if g.no_legal_advice:
#         restrictions.append("Do NOT provide legal advice.")
#     if g.no_competitor_mentions:
#         restrictions.append("Do NOT mention or compare competitors.")
#     if g.no_personal_data:
#         restrictions.append("Do NOT collect or repeat personal data.")
#     if g.no_price_negotiations:
#         restrictions.append("Do NOT negotiate prices.")
#     if restrictions:
#         lines.append("Restrictions:\n" + "\n".join(f"- {r}" for r in restrictions))

#     uncertainty_map = {
#         responsebehaviour.ASK_FOR_CLARIFICATION: "If uncertain, ask the user for clarification before proceeding.",
#         responsebehaviour.ESCALATE_TO_HUMAN: "If uncertain, escalate to a human agent immediately.",
#         responsebehaviour.GIVE_BEST_GUESS: "If uncertain, give your best guess and flag it as uncertain.",
#         responsebehaviour.DECLINE_TO_ANSWER: "If uncertain, decline to answer and explain why.",
#     }
#     lines.append(uncertainty_map.get(g.response_behaviour, ""))

#     length_map = {
#         ResponseLength.CONCISE: "Keep responses concise and to the point.",
#         ResponseLength.MODERATE: "Keep responses at a moderate length.",
#         ResponseLength.DETAILED: "Provide detailed, thorough responses.",
#     }
#     lines.append(length_map.get(g.response_length, ""))
#     return "\n".join(filter(None, lines))


# def make_logger_callback(run_id=None, node_id=None, agent_id=None, bot_id=None, diagram_id=None, loop=None):
#     try:
#         from helpers.agent_logger_service import AgentStepLogger

#         return AgentStepLogger(
#             metadata={
#                 "run_id": run_id,
#                 "node_id": node_id,
#                 "agent_id": agent_id,
#                 "bot_id": bot_id,
#                 "diagram_id": diagram_id,
#             },
#             loop=loop,
#         )
#     except Exception:
#         return None


# def inject_kb(state: AgentState, llm, config: AgentConfig, task: str) -> AgentState:
#     from agents import kb_router_node, kb_query_planner_node, rag_node, llm_extraction_node

#     knowledge_bases = getattr(config, "knowledge_bases", []) or []
#     default_kb_id = getattr(config, "default_kb_id", None)
#     if not knowledge_bases:
#         return state
#     state = {**state, **kb_router_node(state, llm, knowledge_bases, default_kb_id)}
#     state = {**state, **kb_query_planner_node(state, llm, config, task)}
#     state = {**state, **rag_node(state, agent_config=config)}
#     state = {**state, **llm_extraction_node(state, llm, config, task)}
#     return state


# def build_reflection_prompt() -> ChatPromptTemplate:
#     return ChatPromptTemplate.from_messages(
#         [
#             ("system", "Evaluate assistant response and return JSON quality assessment."),
#             ("human", "User interaction:\n{messages}\n\nAdditional input/context:\n{parameters}\n\nFinal response:\n{response}"),
#         ]
#     )


# def reflect_node(state: AgentState, llm, config) -> AgentState:
#     if not getattr(config, "think_back", False):
#         return state
#     messages = state.get("messages", [])
#     final_response = state.get("response") or (messages and messages[-1].content) or ""
#     if not final_response:
#         return state
#     if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
#         state["needs_revision"] = False
#         return state
#     chain = build_reflection_prompt() | llm | StrOutputParser()
#     try:
#         raw = chain.invoke(
#             {
#                 "messages": "\n".join(getattr(m, "content", "") for m in messages[-4:]),
#                 "parameters": safe_parameters(state.get("parameters")),
#                 "response": final_response,
#             }
#         )
#         reflection = json.loads(raw)
#     except Exception:
#         reflection = {"quality": "unknown", "issues": [], "improvements": [], "follow_up_needed": False, "confidence": 0.0}
#     state["reflection"] = reflection
#     state["needs_revision"] = reflection.get("quality") in ["poor", "needs_improvement"] or reflection.get("follow_up_needed", False)
#     state["reflection_count"] = state.get("reflection_count", 0) + 1
#     return state


# def make_revision_node(agent_executor):
#     async def revision_node(state: AgentState) -> AgentState:
#         if agent_executor is None:
#             return state
#         feedback = state.get("reflection", {})
#         prev = state.get("response", "")
#         prompt = f"Revise the previous answer.\nPrevious:\n{prev}\nFeedback:\n{json.dumps(feedback, indent=2)}"
#         result = await agent_executor.ainvoke({"input": prompt})
#         revised = result.get("output", "")
#         state["response"] = revised
#         state["messages"] = list(state.get("messages", [])) + [AIMessage(content=revised)]
#         return state

#     return revision_node


# def should_continue_reflection(state: AgentState) -> str:
#     if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
#         return END
#     return "revise" if state.get("needs_revision") else END


# def load_memory_text(memory, user_input: str = "") -> str:
#     """Best-effort extraction of memory context as plain text."""
#     if memory is None:
#         return ""
#     try:
#         payload = {"input": user_input or ""}
#         variables = memory.load_memory_variables(payload) or {}
#     except Exception as e:
#         logger.debug("[helpers] load_memory_variables failed: %s", e)
#         return ""

#     chunks: List[str] = []
#     for key in ("chat_history", "history", "long_term_memory"):
#         value = variables.get(key)
#         if not value:
#             continue
#         if isinstance(value, str):
#             chunks.append(value)
#             continue
#         if isinstance(value, list):
#             for item in value:
#                 content = getattr(item, "content", None)
#                 if content:
#                     chunks.append(str(content))
#                 elif item is not None:
#                     chunks.append(str(item))
#             continue
#         chunks.append(str(value))

#     return "\n".join(s for s in chunks if s).strip()


# def save_memory_turn(memory, user_input: str, output_text: str) -> None:
#     """Best-effort persistence of the latest conversational turn."""
#     if memory is None:
#         return
#     try:
#         memory.save_context({"input": user_input or ""}, {"output": output_text or ""})
#     except Exception as e:
#         logger.debug("[helpers] save_context failed: %s", e)
























import json
from typing import Any, Dict, List, Optional

from langchain_core.messages import AIMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langgraph.graph import END

from config import logger
from models import AgentConfig, AgentState, ResponseLength, responsebehaviour


def extract_structured(tool_result: Any) -> Optional[Dict]:
    try:
        observation = tool_result[1] if isinstance(tool_result, tuple) and len(tool_result) == 2 else tool_result
        if isinstance(observation, dict):
            return observation.get("structuredContent") or observation.get("result")
    except Exception as e:
        logger.debug("[helpers] extract_structured failed: %s", e)
    return None


def safe_parameters(params, max_chars: int = 1500) -> str:
    if not params:
        return "{}"
    raw = json.dumps(params, ensure_ascii=False)
    if len(raw) <= max_chars:
        return raw
    return json.dumps({k: "[omitted]" for k in list(params.keys())[:10]})


def guardrail_system_block(config: AgentConfig) -> str:
    g = getattr(config, "guardrails", None)
    if g is None:
        return ""
    lines: List[str] = []
    restrictions = []
    if g.no_financial_advice:
        restrictions.append("Do NOT provide financial advice.")
    if g.no_medical_advice:
        restrictions.append("Do NOT provide medical advice.")
    if g.no_legal_advice:
        restrictions.append("Do NOT provide legal advice.")
    if g.no_competitor_mentions:
        restrictions.append("Do NOT mention or compare competitors.")
    if g.no_personal_data:
        restrictions.append("Do NOT collect or repeat personal data.")
    if g.no_price_negotiations:
        restrictions.append("Do NOT negotiate prices.")
    if restrictions:
        lines.append("Restrictions:\n" + "\n".join(f"- {r}" for r in restrictions))

    uncertainty_map = {
        responsebehaviour.ASK_FOR_CLARIFICATION: "If uncertain, ask the user for clarification before proceeding.",
        responsebehaviour.ESCALATE_TO_HUMAN: "If uncertain, escalate to a human agent immediately.",
        responsebehaviour.GIVE_BEST_GUESS: "If uncertain, give your best guess and flag it as uncertain.",
        responsebehaviour.DECLINE_TO_ANSWER: "If uncertain, decline to answer and explain why.",
    }
    lines.append(uncertainty_map.get(g.response_behaviour, ""))

    length_map = {
        ResponseLength.CONCISE: "Keep responses concise and to the point.",
        ResponseLength.MODERATE: "Keep responses at a moderate length.",
        ResponseLength.DETAILED: "Provide detailed, thorough responses.",
    }
    lines.append(length_map.get(g.response_length, ""))
    return "\n".join(filter(None, lines))


def make_logger_callback(run_id=None, node_id=None, agent_id=None, bot_id=None, diagram_id=None, loop=None):
    try:
        from helpers.agent_logger_service import AgentStepLogger

        return AgentStepLogger(
            metadata={
                "run_id": run_id,
                "node_id": node_id,
                "agent_id": agent_id,
                "bot_id": bot_id,
                "diagram_id": diagram_id,
            },
            loop=loop,
        )
    except Exception:
        return None


def inject_kb(state: AgentState, llm, config: AgentConfig, task: str) -> AgentState:
    from agents import kb_router_node, kb_query_planner_node, rag_node, llm_extraction_node

    knowledge_bases = getattr(config, "knowledge_bases", []) or []
    if not knowledge_bases:
        return state
    state = {**state, **kb_router_node(state, llm, knowledge_bases)}
    state = {**state, **kb_query_planner_node(state, llm, config, task)}
    state = {**state, **rag_node(state, agent_config=config)}
    state = {**state, **llm_extraction_node(state, llm, config, task)}
    return state


def build_reflection_prompt() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [
            ("system", "Evaluate assistant response and return JSON quality assessment."),
            ("human", "User interaction:\n{messages}\n\nAdditional input/context:\n{parameters}\n\nFinal response:\n{response}"),
        ]
    )


def reflect_node(state: AgentState, llm, config) -> AgentState:
    if not getattr(config, "think_back", False):
        return state
    messages = state.get("messages", [])
    final_response = state.get("response") or (messages and messages[-1].content) or ""
    if not final_response:
        return state
    if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
        state["needs_revision"] = False
        return state
    chain = build_reflection_prompt() | llm | StrOutputParser()
    try:
        raw = chain.invoke(
            {
                "messages": "\n".join(getattr(m, "content", "") for m in messages[-4:]),
                "parameters": safe_parameters(state.get("parameters")),
                "response": final_response,
            }
        )
        reflection = json.loads(raw)
    except Exception:
        reflection = {"quality": "unknown", "issues": [], "improvements": [], "follow_up_needed": False, "confidence": 0.0}
    state["reflection"] = reflection
    state["needs_revision"] = reflection.get("quality") in ["poor", "needs_improvement"] or reflection.get("follow_up_needed", False)
    state["reflection_count"] = state.get("reflection_count", 0) + 1
    return state


def make_revision_node(agent_executor):
    async def revision_node(state: AgentState) -> AgentState:
        if agent_executor is None:
            return state
        feedback = state.get("reflection", {})
        prev = state.get("response", "")
        prompt = f"Revise the previous answer.\nPrevious:\n{prev}\nFeedback:\n{json.dumps(feedback, indent=2)}"
        result = await agent_executor.ainvoke({"input": prompt})
        revised = result.get("output", "")
        state["response"] = revised
        state["messages"] = list(state.get("messages", [])) + [AIMessage(content=revised)]
        return state

    return revision_node


def should_continue_reflection(state: AgentState) -> str:
    if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
        return END
    return "revise" if state.get("needs_revision") else END


def load_memory_text(memory, user_input: str = "") -> str:
    """Best-effort extraction of memory context as plain text."""
    if memory is None:
        return ""
    try:
        payload = {"input": user_input or ""}
        variables = memory.load_memory_variables(payload) or {}
    except Exception as e:
        logger.debug("[helpers] load_memory_variables failed: %s", e)
        return ""

    chunks: List[str] = []
    for key in ("chat_history", "history", "long_term_memory"):
        value = variables.get(key)
        if not value:
            continue
        if isinstance(value, str):
            chunks.append(value)
            continue
        if isinstance(value, list):
            for item in value:
                content = getattr(item, "content", None)
                if content:
                    chunks.append(str(content))
                elif item is not None:
                    chunks.append(str(item))
            continue
        chunks.append(str(value))

    return "\n".join(s for s in chunks if s).strip()


def save_memory_turn(memory, user_input: str, output_text: str) -> None:
    """Best-effort persistence of the latest conversational turn."""
    if memory is None:
        return
    try:
        memory.save_context({"input": user_input or ""}, {"output": output_text or ""})
    except Exception as e:
        logger.debug("[helpers] save_context failed: %s", e)

