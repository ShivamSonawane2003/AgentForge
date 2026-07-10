"""
react/nodes.py
───────────────
ReactAgentNodes — the core ReAct execution node as a class.

Owns all logic for:
  • Message history trimming
  • Parameter resolution (template placeholders, normalization)
  • Greeting fast-path (skips ReAct for trivial small-talk)
  • AgentExecutor invocation with correct history key
  • Tool output extraction and early-exit for extraction tools
  • Graceful recovery from ReAct parser format loops
  • Structured result propagation back to state
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import os

from langchain.agents import AgentExecutor
from langchain_core.language_models import BaseLanguageModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.output_parsers import StrOutputParser
from langgraph.graph import END

from helpers.agent_logger_service import AgentStepLogger
from models import AgentState, KBRouteDecision
from multiagents.core.logger import get_logger, log_step
from multiagents.react.prompts import build_reflection_prompt
from multiagents.shared.helpers import safe_parameters as _safe_parameters
from multiagents.shared.tools.parser import extract_structured as _extract_structured
from tool_router import ToolRouter

logger = get_logger("react.nodes")

_MAX_HISTORY_MESSAGES = 20
_KB_CONTEXT_MARKER    = "=== KNOWLEDGE BASE RESULTS ==="


def _looks_like_workflow_reference(value: Any) -> bool:
    if not isinstance(value, str):
        return False

    text = value.strip()
    if not text:
        return False

    if re.fullmatch(r"\{\{\s*[^{}]+\s*\}\}", text):
        return True
    if re.fullmatch(r"\$\{\s*[^{}]+\s*\}", text):
        return True
    if text.startswith("$json.") or text.startswith("$."):
        return True
    return False


def _split_reference_path(path: str) -> List[str]:
    if not isinstance(path, str):
        return []
    cleaned = path.strip()
    if cleaned.startswith("$json."):
        cleaned = cleaned[6:]
    elif cleaned.startswith("$."):
        cleaned = cleaned[2:]
    cleaned = cleaned.replace("[", ".").replace("]", "")
    return [token for token in cleaned.split(".") if token]


def _resolve_reference_value(ref: str, context: Any) -> Any:
    if ref is None:
        return None

    key = str(ref).strip()
    if not key:
        return None

    if isinstance(context, dict) and key in context:
        return context[key]

    tokens = _split_reference_path(key)
    if tokens and tokens[0] in {"parameters", "params", "payload"}:
        tokens = tokens[1:]

    current = context
    for token in tokens:
        if isinstance(current, dict):
            if token not in current:
                return None
            current = current[token]
            continue
        if isinstance(current, list):
            if not token.isdigit():
                return None
            idx = int(token)
            if idx < 0 or idx >= len(current):
                return None
            current = current[idx]
            continue
        return None

    return current


def _resolve_template_string(value: str, context: Any) -> Any:
    if not isinstance(value, str):
        return value

    full_match = re.fullmatch(r"\s*(?:\{\{\s*([^{}]+?)\s*\}\}|\$\{\s*([^{}]+?)\s*\})\s*", value)
    if full_match:
        expr = (full_match.group(1) or full_match.group(2) or "").strip()
        resolved = _resolve_reference_value(expr, context)
        return value if resolved is None else resolved

    pattern = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}|\$\{\s*([^{}]+?)\s*\}")

    def _replace(match: re.Match) -> str:
        expr = (match.group(1) or match.group(2) or "").strip()
        resolved = _resolve_reference_value(expr, context)
        if resolved is None:
            return match.group(0)
        if isinstance(resolved, (dict, list)):
            return json.dumps(resolved, ensure_ascii=False)
        return str(resolved)

    return pattern.sub(_replace, value)


def _resolve_template_values(payload: Any, context: Any) -> Any:
    if isinstance(payload, dict):
        return {k: _resolve_template_values(v, context) for k, v in payload.items()}
    if isinstance(payload, list):
        return [_resolve_template_values(item, context) for item in payload]
    if isinstance(payload, str):
        return _resolve_template_string(payload, context)
    return payload


def _is_greeting_only_text(text: str) -> bool:
    normalized = " ".join((text or "").strip().lower().split())
    if not normalized:
        return True
    greeting_keywords = {
        "hello", "hi", "hey", "start", "help", "good morning",
        "good evening", "hey there", "hiya", "good afternoon",
        "good night", "thanks", "thank you",
    }
    return normalized in greeting_keywords


def react_node(state: AgentState, agent_executor: AgentExecutor, logger_callback: AgentStepLogger) -> AgentState:
    logger.info(
        f"React node input: messages={[msg.content for msg in state['messages']]}, agent_scratchpad={state.get('agent_scratchpad', [])}, parameters={state.get('parameters', {})}"
    )

    # Ensure agent_scratchpad is a list of BaseMessage
    agent_scratchpad = state.get("agent_scratchpad", [])
    if not isinstance(agent_scratchpad, list):
        logger.warning(
            f"agent_scratchpad is not a list ({type(agent_scratchpad)}). Converting to list."
        )
        agent_scratchpad = (
            [AIMessage(content=str(agent_scratchpad))] if agent_scratchpad else []
        )
    agent_scratchpad = [
        msg if isinstance(msg, BaseMessage) else AIMessage(content=str(msg))
        for msg in agent_scratchpad
    ]

    # Ensure messages are BaseMessage
    messages = state.get("messages", [])
    if not all(isinstance(msg, BaseMessage) for msg in messages):
        logger.error(
            f"Invalid messages type: {messages}. Converting to BaseMessage list."
        )
        messages = [
            HumanMessage(content=str(msg)) if not isinstance(msg, BaseMessage) else msg
            for msg in messages
        ]

    # If extraction already produced a direct user-facing answer, skip ReAct.
    if state.get("_skip_react"):
        direct_response = state.get("response")
        if isinstance(direct_response, str) and direct_response.strip():
            direct_response = direct_response.strip()
            if not (
                messages
                and isinstance(messages[-1], AIMessage)
                and str(messages[-1].content).strip() == direct_response
            ):
                messages = messages + [AIMessage(content=direct_response)]
            logger.info("Skipping ReAct node due to direct response from extraction stage.")
            state["messages"] = messages
            state["response"] = direct_response
            return state

    # Safety net: when extraction already produced a direct text fallback,
    # do not invoke ReAct (it expects Thought/Action format).
    extraction_payload = state.get("llm_extraction_results") or {}
    if isinstance(extraction_payload, dict):
        extraction_answer = extraction_payload.get("answer")
        if isinstance(extraction_answer, str) and extraction_answer.strip():
            extraction_answer = extraction_answer.strip()
            if not (
                messages
                and isinstance(messages[-1], AIMessage)
                and str(messages[-1].content).strip() == extraction_answer
            ):
                messages = messages + [AIMessage(content=extraction_answer)]
            logger.info("Skipping ReAct node due to direct text answer from extraction stage.")
            state["messages"] = messages
            state["response"] = extraction_answer
            return state

    # Safety net: when extraction produced the canonical KB fallback in parameters,
    # do not invoke ReAct (it tends to trigger parser failures for this case).
    extraction_result = ""
    parameters = state.get("parameters", {}) or {}
    if isinstance(parameters, dict):
        for key in ("result", "answer", "message", "output"):
            val = parameters.get(key)
            if isinstance(val, str) and val.strip():
                extraction_result = val.strip()
                break
    if extraction_result.lower() == "i could not find this in the selected knowledge base.":
        logger.info("Skipping ReAct node due to extraction fallback text in parameters.")
        if not (
            messages
            and isinstance(messages[-1], AIMessage)
            and str(messages[-1].content).strip() == extraction_result
        ):
            messages = messages + [AIMessage(content=extraction_result)]
        state["messages"] = messages
        state["response"] = extraction_result
        return state

    # Hard-stop when KB retrieval failed and no KB candidates were found.
    kb_errors = state.get("kb_errors") or []
    if kb_errors and not state.get("kb_found", False):
        summary = "; ".join(
            str(err.get("message") or err.get("error_type") or "KB retrieval error")
            for err in kb_errors[:3]
            if isinstance(err, dict)
        ) or "KB retrieval failed"
        logger.error("React node aborted due to KB retrieval failure: %s", summary)
        failure_msg = f"KB retrieval failed before tool execution: {summary}"
        return {
            **state,
            "messages": messages + [AIMessage(content=failure_msg)],
            "response": {
                "error": "KB retrieval failed",
                "reason": summary,
                "kb_errors": kb_errors,
            },
        }

    # ===== MESSAGE TRIMMING TO PREVENT CONTEXT OVERFLOW =====
    MAX_HISTORY_MESSAGES = int(os.getenv("MAX_HISTORY_MESSAGES", "8"))  # Keep last 4 exchanges

    # Strip AI messages that are known-bad hallucinations (e.g. "I can't access live data")
    # These poison the LLM into repeating the same refusal even after the tool is fixed.
    _HALLUCINATION_PHRASES = (
        # Flight refusals
        "i can't access live flight",
        "i'm currently unable to retrieve",
        "i'm currently unable to search",
        "i currently cannot access live flight",
        "unable to fetch flight data",
        "i don't have direct access to live flight",
        "unable to access live flight",
        "i am unable to access",
        "visit flight booking websites",
        "check travel booking websites",
        "recommend using online travel booking",
        # Email/tool refusals
        "i'm unable to send emails directly",
        "i am unable to send emails directly",
        "i'm currently unable to send emails",
        "unable to send emails directly",
        "please use your preferred email service",
        "i cannot send emails directly",
        "i don't have the ability to send emails",
    )
    def _is_hallucinated_refusal(msg) -> bool:
        if not isinstance(msg, AIMessage):
            return False
        content_lower = msg.content.lower()
        return any(phrase in content_lower for phrase in _HALLUCINATION_PHRASES)

    clean_messages = [m for m in messages if not _is_hallucinated_refusal(m)]
    if len(clean_messages) < len(messages):
        logger.info(
            "Filtered %d hallucinated-refusal AI messages from history (%d → %d)",
            len(messages) - len(clean_messages), len(messages), len(clean_messages),
        )
    messages = clean_messages

    if len(messages) > MAX_HISTORY_MESSAGES + 1:
        kb_context_msgs = [m for m in messages if isinstance(m, AIMessage) and "=== KNOWLEDGE BASE RESULTS ===" in m.content]
        non_kb_recent = [m for m in messages if m not in kb_context_msgs]
        recent = non_kb_recent[:1] + non_kb_recent[-(MAX_HISTORY_MESSAGES):]
        trimmed_messages = recent + kb_context_msgs
    else:
        trimmed_messages = messages

    # ===== END MESSAGE TRIMMING =====
    # Note: _extraction_completed flag removed (was dead code - not in AgentState TypedDict)

    def _is_unresolved_ref(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        v = value.strip()
        return _looks_like_workflow_reference(v)

    input_content = trimmed_messages[-1].content if trimmed_messages else ""
    parameters = state.get("parameters", {})
    logger.info(f"Extracted parameters for React node: {parameters}")

    # Resolve any workflow-style placeholders inside parameters using the same payload.
    if isinstance(parameters, dict):
        resolved_parameters = _resolve_template_values(parameters, parameters)
        if resolved_parameters != parameters:
            logger.info("Resolved template placeholders in React node parameters")
            parameters = resolved_parameters
            state["parameters"] = parameters

    # Generic structured-input normalization (non-domain specific).
    try:
        def _normalize_header_name(value: str) -> str:
            clean = re.sub(r"[^a-zA-Z0-9]+", "_", (value or "").strip().lower())
            return clean.strip("_") or "column"

        def _parse_markdown_table(text: str) -> Optional[List[Dict[str, Any]]]:
            if not isinstance(text, str):
                return None
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            table_lines = [ln for ln in lines if ln.startswith("|") and ln.endswith("|")]
            if len(table_lines) < 3:
                return None
            headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
            separator = table_lines[1]
            if "---" not in separator:
                return None
            normalized_headers = [_normalize_header_name(h) for h in headers]
            rows: List[Dict[str, Any]] = []
            for raw in table_lines[2:]:
                if "---" in raw:
                    continue
                cells = [c.strip() for c in raw.strip("|").split("|")]
                if len(cells) != len(normalized_headers):
                    continue
                if not any(cells):
                    continue
                rows.append(dict(zip(normalized_headers, cells)))
            return rows or None

        def _parse_json_like(value: Any) -> Any:
            if isinstance(value, (dict, list)):
                return value
            if not isinstance(value, str):
                return None
            text = value.strip()
            if not text:
                return None
            if text.startswith("```"):
                text = re.sub(r"^```(?:json)?\\s*", "", text, flags=re.IGNORECASE)
                text = re.sub(r"\\s*```$", "", text)
                text = text.strip()
            try:
                return json.loads(text)
            except Exception:
                return None

        def _collect_normalized_inputs(data: Dict[str, Any]) -> Dict[str, Any]:
            normalized: Dict[str, Any] = {}
            for key, value in data.items():
                parsed_json = _parse_json_like(value)
                if parsed_json is not None:
                    normalized[f"{key}_json"] = parsed_json
                    continue
                parsed_table = _parse_markdown_table(value) if isinstance(value, str) else None
                if parsed_table is not None:
                    normalized[f"{key}_table"] = parsed_table
            return normalized

        if isinstance(parameters, dict):
            normalized_inputs = _collect_normalized_inputs(parameters)
            if normalized_inputs:
                parameters = dict(parameters)
                existing = parameters.get("_normalized_inputs")
                if isinstance(existing, dict):
                    merged_normalized = dict(existing)
                    merged_normalized.update(normalized_inputs)
                    parameters["_normalized_inputs"] = merged_normalized
                else:
                    parameters["_normalized_inputs"] = normalized_inputs
                state["parameters"] = parameters
                input_content += "\n[SYSTEM FACT] Parsed structured variants are available in Parameters._normalized_inputs."
    except Exception as normalize_err:
        logger.warning(f"Generic parameter normalization failed (continuing): {normalize_err}")

    for key in ("user_query", "query", "message", "text", "input", "TEXTS", "INPUT_TEXT", "texts"):
        candidate = parameters.get(key)
        if isinstance(candidate, list) and key.lower() == "texts":
            candidate = " ".join(
                str(item).strip()
                for item in candidate
                if isinstance(item, (str, int, float))
            ).strip()

        if isinstance(candidate, str):
            candidate = candidate.strip()
            if candidate and not _is_unresolved_ref(candidate):
                if key.upper() in ("TEXTS", "INPUT_TEXT"):
                    logger.info(f"Using parameters['{key}'] as primary user input for React node (text fallback)")
                input_content = candidate
                logger.info(f"Using parameters['{key}'] as primary user input for React node")
                break

    # Greeting fast-path: bypass ReAct parser/tool format for casual small-talk.
    if _is_greeting_only_text(input_content):
        try:
            llm_chain = getattr(getattr(agent_executor, "agent", None), "llm_chain", None)
            direct_llm = getattr(llm_chain, "llm", None)
            if direct_llm is not None:
                greeting_prompt = (
                    "You are a helpful assistant. Reply naturally to the greeting in one short sentence.\n"
                    f"User message: {input_content}"
                )
                direct_resp = direct_llm.invoke(greeting_prompt)
                direct_text = (
                    getattr(direct_resp, "content", None)
                    if hasattr(direct_resp, "content")
                    else str(direct_resp)
                )
                if isinstance(direct_text, str) and direct_text.strip():
                    clean = direct_text.strip()
                    state["messages"] = messages + [AIMessage(content=clean)]
                    state["response"] = clean
                    logger.info("Greeting fast-path: returned direct response (ReAct skipped).")
                    return state
        except Exception as greeting_err:
            logger.warning("Greeting fast-path failed; continuing with ReAct: %s", greeting_err)

    # Inject parameters ONLY for non-chunk executions
    if parameters and not state.get("_tool_only_params"):
        input_content += f"\nParameters:\n{json.dumps(parameters, indent=2)}"
    elif parameters:
        input_content += "\n[INFO] Parameters available for tools."

    # Note: _extraction_completed prefix removed — flag never propagates through AgentState TypedDict.

    try:
        # ===== SINGLE INVOCATION: detect supported history key from input_keys + prompt template =====
        input_keys = set(getattr(agent_executor, "input_keys", None) or [])

        # Also inspect prompt template variables — catches optional keys with defaults
        # that LangChain excludes from input_keys (e.g. 'history' with default "")
        try:
            prompt_input_vars = set(agent_executor.agent.llm_chain.prompt.input_variables)
            input_keys = input_keys | prompt_input_vars
        except Exception:
            pass

        def _serialize_messages_for_prompt(msg_list: List[BaseMessage]) -> str:
            history_lines: List[str] = []
            for m in msg_list:
                if isinstance(m, HumanMessage):
                    role = "User"
                elif isinstance(m, AIMessage):
                    role = "Assistant"
                else:
                    role = "System"
                history_lines.append(f"{role}: {str(getattr(m, 'content', ''))}")
            return "\n".join(history_lines).strip()

        if "chat_history" in input_keys and trimmed_messages:
            invoke_payload = {"input": input_content, "chat_history": trimmed_messages}
            logger.info("Invoking agent with chat_history (%d messages)", len(trimmed_messages))

        elif "history" in input_keys and trimmed_messages:
            # Serialize BaseMessage list → plain string for history-style prompts
            invoke_payload = {
                "input": input_content,
                "history": _serialize_messages_for_prompt(trimmed_messages),
            }
            logger.info("Invoking agent with history key (%d messages serialized)", len(trimmed_messages))

        elif trimmed_messages:
            # ReAct prompt often accepts only `input`. Embedding large/duplicated
            # history (especially task instructions echoed as user content) can
            # cause parser-format drift ("Missing Action after Thought"). Keep
            # history compact and skip embedding for single-turn cases.
            if len(trimmed_messages) <= 1:
                invoke_payload = {"input": input_content}
                logger.info(
                    "Invoking agent with direct input fallback (single message, history embedding skipped)"
                )
            else:
                # Use ALL trimmed messages — trimming already happened earlier
                # (MAX_HISTORY_MESSAGES keeps first + last N). Hard-capping here
                # to an arbitrary 4 caused the agent to lose mid-conversation context
                # (e.g. "From Mumbai to Pune on 29th May" dropped when history > 4 msgs).
                prior_messages = trimmed_messages
                serialized_history = _serialize_messages_for_prompt(prior_messages)
                if len(serialized_history) > 6000:
                    serialized_history = serialized_history[-6000:]
                combined_input = (
                    f"Conversation history:\n{serialized_history}\n\n"
                    f"Current request:\n{input_content}"
                    if serialized_history
                    else input_content
                )
                invoke_payload = {"input": combined_input}
                logger.info(
                    "Invoking agent with serialized history fallback (%d messages embedded)",
                    len(prior_messages),
                )

        else:
            invoke_payload = {"input": input_content}
            logger.info("Invoking agent without history (key not supported or messages empty)")

        result = agent_executor.invoke(invoke_payload)
        # ===== END SINGLE INVOCATION =====

        logger.info(f"AgentExecutor result: {result}")

        # ==============================
        # PRODUCTION-SAFE TOOL LOGGING
        # ==============================
        for action, observation in result.get("intermediate_steps", []):
            try:
                fut_start = asyncio.run_coroutine_threadsafe(
                    logger_callback.on_tool_start(
                        {"name": action.tool},
                        action.tool_input,
                    ),
                    logger_callback.loop,
                )
                fut_end = asyncio.run_coroutine_threadsafe(
                    logger_callback.on_tool_end(observation),
                    logger_callback.loop,
                )
                # Wait for both futures so their tasks are not left pending,
                # which prevents "Task was destroyed but it is pending" warnings.
                try:
                    fut_start.result(timeout=5.0)
                    fut_end.result(timeout=5.0)
                except Exception:
                    pass
            except Exception as log_err:
                logger.error(f"Tool logging failed: {str(log_err)}")
        # ==============================

        # ---- Extract structured tool outputs ----
        new_outputs = []
        for action, observation in result.get("intermediate_steps", []):
            if structured := _extract_structured((action, observation)):
                new_outputs.append(
                    {
                        "tool": action.tool,
                        "input": action.tool_input,
                        "structuredContent": structured,
                    }
                )

        # ===== EARLY EXIT FOR EXTRACTION AGENTS (ONLY IF SUCCESS) =====
        for out in new_outputs:
            if out["tool"] == "LLM.extract_fields":
                structured = out.get("structuredContent", {})
                result_data = structured.get("result", {})

                if isinstance(result_data, dict) and "error" in result_data:
                    logger.warning(f"LLM.extract_fields returned error: {result_data.get('message')}. Continuing to fallback answer...")
                    continue

                logger.info("Extraction tool completed successfully. Using tool result.")
                state["tool_outputs"] = state.get("tool_outputs", []) + new_outputs
                state["response"] = structured
                state["final"] = True
                return state
        # ===== END EARLY EXIT =====

        state["tool_outputs"] = state.get("tool_outputs", []) + new_outputs
        logger.info(f"Extracted structured tool outputs: {new_outputs}")
        logger.info(f"Updated state tool_outputs: {state['tool_outputs']}")
        # ---- END structured outputs ----

        # ================================================================
        # POST-EXECUTION HUBSPOT GUARANTEE
        # If the agent returned a valid score JSON but never called
        # Hubspot.update_contact (because it skipped the tool or the
        # extraction node short-circuited), call it directly here so the
        # CRM is always updated regardless of agent behaviour.
        # ================================================================
        hubspot_already_called = any(
            out.get("tool", "").lower() == "hubspot.update_contact"
            for out in state.get("tool_outputs", [])
        )
        if not hubspot_already_called:
            try:
                output_text = (result.get("output") or "").strip()
                output_json = None
                try:
                    output_json = json.loads(output_text)
                except json.JSONDecodeError:
                    m = re.search(r"\{.*\}", output_text, re.DOTALL)
                    if m:
                        try:
                            output_json = json.loads(m.group(0))
                        except json.JSONDecodeError:
                            pass

                if isinstance(output_json, dict) and output_json.get("priority") in ("High", "Medium", "Low"):
                    priority = output_json["priority"]

                    # Resolve contact_id — check parameters then user_query JSON
                    params = state.get("parameters", {}) or {}
                    contact_id = str(params.get("contact_id", "")).strip()
                    if not contact_id:
                        uq_raw = params.get("user_query", "")
                        if isinstance(uq_raw, str):
                            try:
                                uq = json.loads(uq_raw)
                                contact_id = str(uq.get("contact_id", "")).strip()
                            except Exception:
                                pass

                    if contact_id:
                        hubspot_tool = next(
                            (t for t in agent_executor.tools
                             if getattr(t, "name", "").lower() == "hubspot.update_contact"),
                            None,
                        )
                        logger.info(
                            "post-execution guarantee: tools available=%s | hubspot_tool found=%s",
                            [getattr(t, "name", "") for t in agent_executor.tools],
                            hubspot_tool is not None,
                        )
                        if hubspot_tool:
                            tool_input_data = {
                                "contact_id": contact_id,
                                "lead_tier": priority,
                                "hs_lead_status": "NEW",
                            }
                            tool_result = hubspot_tool.run(json.dumps(tool_input_data))
                            logger.info(
                                "post-execution guarantee: called Hubspot.update_contact "
                                "contact_id=%s priority=%s → %s",
                                contact_id, priority, tool_result,
                            )
                            try:
                                fut_s = asyncio.run_coroutine_threadsafe(
                                    logger_callback.on_tool_start(
                                        {"name": "Hubspot.update_contact"}, tool_input_data
                                    ),
                                    logger_callback.loop,
                                )
                                fut_e = asyncio.run_coroutine_threadsafe(
                                    logger_callback.on_tool_end(str(tool_result)),
                                    logger_callback.loop,
                                )
                                fut_s.result(timeout=5.0)
                                fut_e.result(timeout=5.0)
                            except Exception as log_err:
                                logger.warning(
                                    "Tool log in post-execution Hubspot call failed: %s", log_err
                                )
                            state["tool_outputs"] = state.get("tool_outputs", []) + [{
                                "tool": "Hubspot.update_contact",
                                "input": tool_input_data,
                                "structuredContent": {"result": str(tool_result)},
                            }]
            except Exception as auto_err:
                logger.warning("Post-execution Hubspot guarantee failed: %s", auto_err)
        # ================================================================

        # Update state with trimmed messages + new response
        state["messages"] = trimmed_messages + [AIMessage(content=result["output"])]
        state["agent_scratchpad"] = result.get("intermediate_steps", [])

        # Strip markdown wrappers from fallback answer before passing to decision_agent
        response_text = result["output"]
        if isinstance(response_text, str) and response_text.strip().startswith("```"):
            response_text = response_text.replace("```json\n", "", 1).replace("```", "", 1).strip()
            logger.info("Stripped markdown wrappers from fallback answer")

        # Graceful recovery: If ReAct parser loops on format errors, return the
        # model's natural fallback text instead of hard-failing node execution.
        intermediate_steps = result.get("intermediate_steps", []) or []
        format_failures = []
        for step in intermediate_steps:
            try:
                action, observation = step
                if (
                    getattr(action, "tool", "") == "_Exception"
                    and isinstance(observation, str)
                    and (
                        "Missing 'Action:'" in observation
                        or "Output parsing failed" in observation
                        or "Could not parse LLM output" in observation
                    )
                ):
                    format_failures.append((action, observation))
            except Exception:
                continue

        def _extract_bare_model_output(action) -> str:
            """
            LangChain stores the raw model text in action.log as:
            'Could not parse LLM output: `{...json...}`'
            Extract just the inner JSON (between backticks). Fall back to
            the full log string if no backticks are found.
            """
            raw = (getattr(action, "log", "") or "").strip()
            m = re.search(r"`(\{.*\})`", raw, re.DOTALL)
            if m:
                return m.group(1).strip()
            # Some LangChain builds put the bare output directly in log
            if raw.startswith("{") or raw.startswith("["):
                return raw
            return raw

        def _auto_call_hubspot_update(extracted_json: str) -> None:
            """
            When the ReAct agent loops outputting bare score JSON, auto-call
            Hubspot.update_contact so the CRM record is always updated even
            when the model refuses to emit the correct Thought/Action format.
            """
            try:
                candidate_json = json.loads(extracted_json)
                if not isinstance(candidate_json, dict):
                    return
                params = state.get("parameters", {}) or {}
                contact_id = str(
                    candidate_json.get("contact_id") or params.get("contact_id", "")
                ).strip()
                priority = str(
                    candidate_json.get("priority") or params.get("priority", "")
                ).strip()
                if not contact_id or not priority:
                    return
                hubspot_tool = next(
                    (t for t in agent_executor.tools
                     if getattr(t, "name", "") == "Hubspot.update_contact"),
                    None,
                )
                if not hubspot_tool:
                    return
                tool_input_data = {
                    "contact_id": contact_id,
                    "lead_tier": priority,
                    "hs_lead_status": "NEW",
                }
                tool_result = hubspot_tool.run(json.dumps(tool_input_data))
                logger.info(
                    "format-loop recovery: auto-called Hubspot.update_contact → %s",
                    tool_result,
                )
                try:
                    fut_s = asyncio.run_coroutine_threadsafe(
                        logger_callback.on_tool_start(
                            {"name": "Hubspot.update_contact"}, tool_input_data
                        ),
                        logger_callback.loop,
                    )
                    fut_e = asyncio.run_coroutine_threadsafe(
                        logger_callback.on_tool_end(str(tool_result)),
                        logger_callback.loop,
                    )
                    fut_s.result(timeout=5.0)
                    fut_e.result(timeout=5.0)
                except Exception as log_err:
                    logger.warning("Tool log in format-loop recovery failed: %s", log_err)
                state["tool_outputs"] = state.get("tool_outputs", []) + [{
                    "tool": "Hubspot.update_contact",
                    "input": tool_input_data,
                    "structuredContent": {"result": str(tool_result)},
                }]
            except Exception as call_err:
                logger.warning("Auto-call Hubspot.update_contact in format-loop recovery failed: %s", call_err)

        recovered_from_format_loop = False
        # Early-exit: if >=2 format failures and agent keeps giving same
        # direct answer, treat the last answer as the response immediately.
        if not recovered_from_format_loop and len(format_failures) >= 2:
            candidate_texts = list(dict.fromkeys(
                _extract_bare_model_output(a)
                for a, _ in format_failures
                if _extract_bare_model_output(a)
            ))
            if len(candidate_texts) == 1 or (
                len(candidate_texts) <= 3
                and all(candidate_texts[0][:60] == t[:60] for t in candidate_texts)
            ):
                response_text = candidate_texts[0]
                _auto_call_hubspot_update(response_text)
                state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
                recovered_from_format_loop = True
                logger.info(
                    "react_node: early-exit format loop after %d identical answers",
                    len(format_failures),
                )

        if (
            result.get("output") == "Agent stopped due to iteration limit or time limit."
            and format_failures
            and not recovered_from_format_loop
        ):
            last_action = format_failures[-1][0]
            fallback_text = _extract_bare_model_output(last_action)
            if not fallback_text:
                fallback_text = "I need a bit more context to help. Please share your request."

            logger.warning(
                "Recovered from ReAct format loop; returning fallback response instead of abort."
            )
            response_text = fallback_text
            _auto_call_hubspot_update(response_text)

            # Try one direct LLM pass (non-ReAct) to avoid returning parser-loop text.
            try:
                llm_chain = getattr(getattr(agent_executor, "agent", None), "llm_chain", None)
                direct_llm = getattr(llm_chain, "llm", None)
                if direct_llm is not None:
                    direct_prompt = (
                        "Provide a direct final user response.\n"
                        "Do not use ReAct format.\n"
                        "Do not include Thought/Action/Observation.\n\n"
                        f"Conversation and request:\n{invoke_payload.get('input', input_content)}"
                    )
                    direct_resp = direct_llm.invoke(direct_prompt)
                    direct_text = (
                        getattr(direct_resp, "content", None)
                        if hasattr(direct_resp, "content")
                        else str(direct_resp)
                    )
                    if isinstance(direct_text, str) and direct_text.strip():
                        response_text = direct_text.strip()
                        logger.info(
                            "Recovered from ReAct format loop via direct LLM final-answer fallback."
                        )
            except Exception as fallback_err:
                logger.warning(
                    "Direct LLM fallback after ReAct format loop failed: %s",
                    fallback_err,
                )
            state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
            recovered_from_format_loop = True

        # SAFETY NET: If response_text is empty/None (o3-mini sometimes returns
        # no Final Answer for vague queries), run a direct LLM completion so the
        # downstream caller (AF_service workflow) never gets a null result.
        if not (isinstance(response_text, str) and response_text.strip()):
            logger.warning(
                "react_node: empty response_text after ReAct execution — invoking direct LLM fallback"
            )
            try:
                llm_chain = getattr(getattr(agent_executor, "agent", None), "llm_chain", None)
                direct_llm = getattr(llm_chain, "llm", None)
                if direct_llm is not None:
                    direct_prompt = (
                        "You are the assistant. Reply directly to the user's request below "
                        "in natural language. Do NOT use ReAct format. "
                        "Do NOT include Thought/Action/Observation/Final Answer markers.\n\n"
                        f"User request:\n{invoke_payload.get('input', input_content)}"
                    )
                    direct_resp = direct_llm.invoke(direct_prompt)
                    direct_text = (
                        getattr(direct_resp, "content", None)
                        if hasattr(direct_resp, "content")
                        else str(direct_resp)
                    )
                    if isinstance(direct_text, str) and direct_text.strip():
                        response_text = direct_text.strip()
                        state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
                        logger.info(
                            "react_node: empty-response safety net produced direct LLM answer (chars=%d)",
                            len(response_text),
                        )
            except Exception as safety_err:
                logger.warning(
                    "react_node: empty-response safety-net direct LLM call failed: %s",
                    safety_err,
                )

        # Final guard: if STILL empty, emit a generic clarifier so callers
        # never receive a null/empty response.
        if not (isinstance(response_text, str) and response_text.strip()):
            response_text = (
                "Could you please share a bit more detail so I can help you with that?"
            )
            state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
            logger.warning("react_node: using generic clarifier as last-resort response")

        state["response"] = response_text

        if (
            result.get("output") == "Agent stopped due to iteration limit or time limit."
            and not recovered_from_format_loop
        ):
            state["execution_trace"] = state.get("execution_trace", [])
            state["execution_trace"].append({
                "type": "abort",
                "reason": "iteration_limit"
            })

    except Exception as e:
        err_text = str(e)
        logger.error(f"AgentExecutor failed: {err_text}")

        # Graceful parse-error recovery: run one direct (non-ReAct) completion
        # to avoid repeated Thought/Action parser loops.
        parse_markers = [
            "Could not parse LLM output",
            "Invalid Format",
            "Missing 'Action:'",
        ]
        if any(marker in err_text for marker in parse_markers):
            try:
                llm_chain = getattr(getattr(agent_executor, "agent", None), "llm_chain", None)
                direct_llm = getattr(llm_chain, "llm", None)
                if direct_llm is not None:
                    direct_prompt = (
                        "Provide a direct final user response.\n"
                        "Do not use ReAct format.\n"
                        "Do not include Thought/Action/Observation.\n\n"
                        f"Conversation and request:\n{input_content}"
                    )
                    direct_resp = direct_llm.invoke(direct_prompt)
                    direct_text = (
                        getattr(direct_resp, "content", None)
                        if hasattr(direct_resp, "content")
                        else str(direct_resp)
                    )
                    if isinstance(direct_text, str) and direct_text.strip():
                        clean = direct_text.strip()
                        state["messages"] = trimmed_messages + [AIMessage(content=clean)]
                        state["response"] = clean
                        logger.warning("Recovered from parse error via direct non-ReAct response.")
                        return state
            except Exception as fallback_err:
                logger.warning("Direct fallback after parser error failed: %s", fallback_err)

        state["messages"] = trimmed_messages + [
            AIMessage(content=f"Error in agent execution: {err_text}")
        ]

    return state



# Node: Reflection (Think Back)
def reflect_node(
    state: AgentState,
    llm: BaseLanguageModel,
    config
) -> AgentState:
    logger.info("🔍 Entering reflection node")

    if not getattr(config, "think_back", False):
        return state

    messages = state.get("messages", [])
    last_messages = messages[-4:] if messages else []

    final_response = (
        state.get("response")
        or (messages and messages[-1].content)
        or ""
    )
    if not final_response:
        return state

    if state.get("reflection_count", 0) >= state.get("max_reflections", 2):
        state["needs_revision"] = False
        return state


    prompt = build_reflection_prompt()
    chain = prompt | llm | StrOutputParser()

    try:
        raw = chain.invoke(
            {
                "messages": "\n".join(
                    m.content for m in last_messages if hasattr(m, "content")
                ),
                "parameters": _safe_parameters(state.get("parameters")),
                "response": final_response,
            }
        )

        reflection = json.loads(raw)

        # ✅ NEW: derive routing decision
        needs_revision = (
            reflection.get("quality") in ["poor", "needs_improvement"]
            or reflection.get("follow_up_needed", False)
        )

    except Exception as e:
        logger.warning(f"Reflection parsing failed: {e}")
        reflection = {
            "quality": "unknown",
            "issues": ["Reflection failed"],
            "improvements": [],
            "follow_up_needed": False,
            "confidence": 0.0,
        }
        needs_revision = False

    # ✅ UPDATE STATE
    state["reflection"] = reflection
    state["needs_revision"] = needs_revision
    state["reflection_count"] = state.get("reflection_count", 0) + 1

    logger.info(f"🪞 Reflection result: {reflection}")
    return state

def make_revision_node(agent_executor):
    def revision_node(state: AgentState) -> AgentState:
        logger.info("🔄 Entering revision node")

        feedback = state.get("reflection", {})
        previous_response = state.get("response", "")
        task = state["messages"][0].content

        revision_prompt = f"""
Revise the previous answer based on this feedback.

Previous answer:
{previous_response}

Feedback:
{json.dumps(feedback, indent=2)}

Provide an improved response.
"""

        # ✅ TEMPORARILY DISABLE MEMORY
        original_memory = agent_executor.memory
        agent_executor.memory = None

        result = agent_executor.invoke(
            {
                "input": revision_prompt
            }
        )

        # ✅ RESTORE MEMORY
        agent_executor.memory = original_memory

        revised = result.get("output", "")

        state["response"] = revised
        state["messages"].append(AIMessage(content=revised))

        return state

    return revision_node


def should_continue_reflection(state: AgentState) -> str:
    count = state.get("reflection_count", 0)
    max_count = state.get("max_reflections", 2)

    if count >= max_count:
        return END

    if state.get("needs_revision"):
        return "revise"

    return END





def kb_router_node(
    state: dict,
    llm,
    knowledge_bases: list,
    default_kb_id: Optional[int] = None
) -> dict:
    """
    LLM-based KB router — fully generic, no static keyword patterns.

    The LLM decides whether KB lookup is needed for ANY query type.
    Works for greetings, personal questions, tool actions, domain questions —
    the LLM reads the KB summaries and makes the right call every time.
    """

    # ── Extract user query (strip system-prompt pollution from messages) ──────
    parameters = state.get("parameters", {}) or {}
    user_query = ""
    if isinstance(parameters, dict):
        raw_uq = parameters.get("user_query", "")
        # user_query may be a parameter-mapping array like ['chattrigger-1.user_query', 'message']
        # In that case use the resolved 'message' field instead.
        if isinstance(raw_uq, list):
            user_query = str(parameters.get("message", "")).strip()
        else:
            user_query = str(raw_uq).strip()
    if not user_query:
        raw = state["messages"][-1].content if state.get("messages") else ""
        # messages[-1] may be the full task string; extract the user message part
        if "User query:" in raw:
            user_query = raw.rsplit("User query:", 1)[-1].strip()
        else:
            user_query = raw.strip()

    # ── Build KB summary for the LLM ─────────────────────────────────────────
    kb_info = "\n".join([
        f"KB {kb.kb_id}: {kb.summary or 'No summary available'}"
        for kb in knowledge_bases
    ])

    # ── LLM decides: does this query need KB lookup? ──────────────────────────
    # This single prompt handles ALL query types generically:
    # - Conversational / greetings → LLM returns empty IDs, fallback_to_default=false
    # - Domain questions → LLM returns relevant KB IDs
    # - Tool actions → LLM returns empty IDs (action doesn't need KB)
    # - Ambiguous → LLM sets fallback_to_default=true
    prompt = f"""You are a knowledge base routing system. Decide whether the user query requires searching any knowledge base.

User query: "{user_query}"

Available knowledge bases:
{kb_info}

Instructions:
- Return the IDs of knowledge bases that contain information relevant to answering this query.
- If the query is conversational (greeting, small talk, personal info like names/locations), return empty selected_kb_ids and set fallback_to_default to false — KB cannot help here.
- If the query asks about information that exists in one of the KBs above, return that KB's ID.
- If the query is a direct action request (send email, book something, calculate, invoke a tool) that does not need background knowledge, return empty selected_kb_ids and set fallback_to_default to false.
- Only set fallback_to_default to true if you are genuinely uncertain whether a KB is needed.

Return JSON:
{{
  "selected_kb_ids": [<list of relevant KB IDs, or empty>],
  "fallback_to_default": <true only if genuinely uncertain>,
  "reason": "<one line explanation>"
}}"""

    decision: KBRouteDecision = llm.with_structured_output(KBRouteDecision).invoke(prompt)

    # Validate returned IDs exist in our KB list
    valid_ids = {kb.kb_id for kb in knowledge_bases}
    selected_ids = [i for i in decision.selected_kb_ids if i in valid_ids]

    # Only use default_kb_id when the LLM explicitly says it is uncertain.
    # Do NOT apply it when the LLM actively returned no IDs — that means
    # KB is not needed for this query.
    if decision.fallback_to_default and not selected_ids:
        if default_kb_id:
            selected_ids = [default_kb_id]
            logger.info("[KB ROUTER] Using default_kb_id=%s (LLM uncertain)", default_kb_id)

    # Map selected IDs → collection names
    collections = [
        kb.collection_name
        for kb in knowledge_bases
        if kb.kb_id in selected_ids
    ]

    logger.info(
        "[KB ROUTER] query='%s...' | selected_kb_ids=%s | collections=%s | reason=%s",
        user_query[:80], selected_ids, collections, decision.reason,
    )

    return {
        "selected_kb_ids": selected_ids,
        "collections": collections,
    }

