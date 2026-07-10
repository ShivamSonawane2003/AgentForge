
from typing import Dict, Any, List, Optional


class AgentResponseHandler:
    """Handles standardization and error detection for agent responses"""
    
    # Common failure indicators in agent messages
    FAILURE_INDICATORS = [
        "Max retries exceeded",
        "Connection refused", 
        "Max replans exceeded",
        "could not be fully completed",
        "Failed to establish a new connection",
        "Task execution stopped",
        "Max iterations reached",
        "execution timeout",
        "agent failed",
        "Agent stopped due to iteration limit",
        "Agent stopped due to time limit",
        "stopped due to iteration limit or time limit",
        "iteration limit or time limit",
        "reached maximum iteration",
        "reached maximum iterations",
        "max_iterations",
    ]
    
    ITERATION_LIMIT_INDICATORS = [
        "Agent stopped due to iteration limit",
        "Agent stopped due to time limit",
        "stopped due to iteration limit or time limit",
        "iteration limit or time limit",
        "reached maximum iteration",
        "reached maximum iterations",
        "max_iterations",
        "Max iterations reached",
    ]

    @staticmethod
    def _tool_call_succeeded(call: Dict[str, Any]) -> bool:
        observation = call.get("observation")
        if isinstance(observation, dict):
            if observation.get("isError") is False:
                return True
            structured = observation.get("structuredContent")
            if isinstance(structured, dict):
                result = structured.get("result")
                if isinstance(result, dict) and result.get("status") == "success":
                    return True
        return False

    @staticmethod
    def _has_success_evidence(final_state: Dict[str, Any]) -> bool:
        worker_results = final_state.get("worker_results", [])
        if isinstance(worker_results, list) and any(
            isinstance(r, dict) and r.get("success") is True for r in worker_results
        ):
            return True

        tool_calls = final_state.get("tool_calls", [])
        if isinstance(tool_calls, list) and any(
            isinstance(c, dict) and AgentResponseHandler._tool_call_succeeded(c)
            for c in tool_calls
        ):
            return True

        tool_outputs = final_state.get("tool_outputs", [])
        if isinstance(tool_outputs, list):
            for output in tool_outputs:
                structured = output.get("structuredContent", {}) if isinstance(output, dict) else {}
                if isinstance(structured, dict):
                    result = structured.get("result")
                    if isinstance(result, dict) and (
                        result.get("success") is True or result.get("status") == "success"
                    ):
                        return True

        result_text = final_state.get("result")
        if isinstance(result_text, str) and result_text.strip():
            return True

        # "response" is set by react_node to the agent's final answer.
        # Exclude iteration-limit boilerplate — that is not a valid response.
        response_text = final_state.get("response")
        if isinstance(response_text, str) and response_text.strip():
            response_lower = response_text.lower()
            if not any(
                ind.lower() in response_lower
                for ind in AgentResponseHandler.ITERATION_LIMIT_INDICATORS
            ):
                return True

        return False

    @staticmethod
    def _is_iteration_indicator(indicator: str) -> bool:
        needle = (indicator or "").lower()
        return any(needle == i.lower() for i in AgentResponseHandler.ITERATION_LIMIT_INDICATORS)
    
    @staticmethod
    def check_for_failures(final_state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Check if agent execution actually failed despite returning a result.
        
        Returns error details dict if failure detected, None otherwise.
        """
        execution_trace = final_state.get("execution_trace", [])
        messages = final_state.get("messages", [])
        response_text = final_state.get("response")
        has_success_evidence = AgentResponseHandler._has_success_evidence(final_state)
        kb_errors = final_state.get("kb_errors") or []

        if kb_errors and not final_state.get("kb_found", False):
            summary = "; ".join(
                str(err.get("message") or err.get("error_type") or "KB retrieval error")
                for err in kb_errors[:3]
                if isinstance(err, dict)
            ) or "KB retrieval failed"
            return {
                "error": "KB retrieval failed",
                "reason": summary,
                "details": kb_errors,
            }
        
        # Check 0: Look for known API key/authentication errors in messages
        for message in messages:
            content = _extract_message_content(message)
            if isinstance(content, str):
                content_lower = content.lower()
                
                # OpenAI API key errors
                if "error code: 401" in content or "incorrect api key" in content_lower:
                    return {
                        "error": "Authentication failed",
                        "reason": "Invalid or missing API key",
                        "message": content[:500]
                    }
                
                # Generic 401 errors
                if "401" in content and ("unauthorized" in content_lower or "api key" in content_lower):
                    return {
                        "error": "Authentication failed",
                        "reason": "API authentication error (401)",
                        "message": content[:500]
                    }
        
        # Check 1: Explicit abort in execution trace
        agent_aborted = any(
            trace.get("type") == "abort" 
            for trace in execution_trace
        )
        
        if agent_aborted:
            abort_trace = next(t for t in execution_trace if t.get("type") == "abort")
            return {
                "error": "Agent execution aborted",
                "reason": abort_trace.get("reason", "Unknown"),
                "details": abort_trace
            }
        
        # Check 2: Response text contains error object
        if response_text:
            # Check if response is an error dict/object
            if isinstance(response_text, dict) and "error" in response_text:
                return {
                    "error": "Agent returned error",
                    "reason": response_text.get("error"),
                    "message": response_text
                }
            
            # Check if response is JSON string with error
            if isinstance(response_text, str):
                if response_text.strip().startswith('{"error":'):
                    try:
                        import json
                        error_obj = json.loads(response_text)
                        return {
                            "error": "Agent returned error",
                            "reason": error_obj.get("error"),
                            "message": error_obj
                        }
                    except:
                        pass
        
        # Check 3: Failure indicators in last message
        if messages:
            last_message = messages[-1]
            last_content = _extract_message_content(messages[-1])
            
            # Check if message content is an error object
            if isinstance(last_content, str):
                # Try parsing as JSON error
                if last_content.strip().startswith('{"error":'):
                    try:
                        import json
                        error_obj = json.loads(last_content)
                        return {
                            "error": "Agent execution failed",
                            "reason": error_obj.get("error"),
                            "message": error_obj
                        }
                    except:
                        pass
                
                # Check for failure indicators in text
                for indicator in AgentResponseHandler.FAILURE_INDICATORS:
                    if indicator.lower() in last_content.lower():
                        if (
                            has_success_evidence
                            and AgentResponseHandler._is_iteration_indicator(indicator)
                        ):
                            # If the workflow already produced successful results/tool outputs,
                            # do not fail the whole request on generic iteration-limit text.
                            continue
                        return {
                            "error": "Agent execution failed",
                            "reason": indicator,
                            "message": last_content
                        }
        
        # Check 4: Tool outputs showing failures
        # Skip if the agent already produced a valid response — it handled the failure gracefully.
        tool_outputs = final_state.get("tool_outputs", [])
        for output in tool_outputs:
            structured = output.get("structuredContent", {})
            if isinstance(structured, dict):
                # Check nested result wrapper
                result = structured.get("result", {})
                if isinstance(result, dict) and result.get("success") is False:
                    if has_success_evidence:
                        continue
                    error_msg = result.get("error") or result.get("data") or "Unknown tool error"
                    return {
                        "error": "Tool execution failed",
                        "tool": output.get("tool"),
                        "reason": error_msg,
                        "details": result
                    }

                # Check direct success flag
                if structured.get("success") is False:
                    if has_success_evidence:
                        continue
                    return {
                        "error": "Tool execution failed",
                        "tool": output.get("tool"),
                        "details": structured.get("error") or structured.get("data")
                    }
        
        return None
    
    @staticmethod
    def extract_final_result(tool_outputs: List[Dict], response_text: Optional[str] = None) -> Any:
        """
        Extract the meaningful result from tool outputs or response text.
        
        Priority:
        1. Direct response text (for agents that produce final JSON/text output)
        2. Tool outputs with success wrappers
        3. Raw structured content from tools
        """
        
        # Priority 1: If response_text contains structured data, try to parse it
        if response_text:
            # Check if it's JSON
            if response_text.strip().startswith('{') or response_text.strip().startswith('['):
                try:
                    import json
                    return json.loads(response_text)
                except json.JSONDecodeError:
                    # Not valid JSON, return as-is
                    return response_text
            
            # Check if it's an error object string
            if response_text.strip().startswith('{"error":'):
                try:
                    import json
                    return json.loads(response_text)
                except:
                    pass
            
            # Plain text response
            return response_text
        
        # Priority 2: Extract from tool outputs
        if not tool_outputs:
            return None
        
        # Try to find the last successful output
        for output in reversed(tool_outputs):
            structured = output.get("structuredContent", {})
            
            if isinstance(structured, dict):
                # Unwrap nested result wrapper
                if "result" in structured:
                    result = structured["result"]
                    
                    # Check if it's a success/failure wrapper
                    if isinstance(result, dict):
                        if result.get("success") is True:
                            return result.get("data")
                        elif result.get("success") is False:
                            # This is an error, will be caught by check_for_failures
                            continue
                    
                    return result
                
                # Other common result keys
                for key in ["data", "output", "response"]:
                    if key in structured:
                        return structured[key]
            
            # Return raw structured content if no wrapper
            if structured:
                return structured
        
        return None
    
    @staticmethod
    def extract_combined_result(tool_outputs, response_text):
        llm_data = None
        tool_data = None

        # Parse LLM response if exists
        if response_text:
            if isinstance(response_text, str):
                stripped = response_text.strip()
                if stripped.startswith("{") or stripped.startswith("["):
                    try:
                        import json
                        llm_data = json.loads(stripped)
                    except:
                        llm_data = response_text
                else:
                    llm_data = response_text
            else:
                llm_data = response_text

        # Extract latest successful tool output
        for output in reversed(tool_outputs or []):
            structured = output.get("structuredContent", {})
            if isinstance(structured, dict):
                if "result" in structured:
                    tool_data = structured["result"]
                    break
                tool_data = structured
                break

        # Return BOTH
        return {
            "llm_response": llm_data,
            "tool_result": tool_data
        }

    @staticmethod
    def _extract_response_from_messages(messages: List[Any]) -> Optional[str]:
        """Fallback extractor when final_state.response is empty."""
        if not isinstance(messages, list):
            return None

        for message in reversed(messages):
            content = _extract_message_content(message)
            if isinstance(content, str) and content.strip():
                return content.strip()
        return None

    @staticmethod
    def build_success_response(
        agent_id: str,
        agent_type: str,
        final_state: Dict[str, Any],
        include_tool_outputs: bool = False,
        include_trace: bool = False
    ) -> Dict[str, Any]:
        """Build standardized success response"""
        
        tool_outputs = final_state.get("tool_outputs", [])
        response_text = final_state.get("response")
        if not response_text:
            response_text = AgentResponseHandler._extract_response_from_messages(
                final_state.get("messages", [])
            )
        
        # Extract the actual meaningful result
        # Priority: response_text > tool_outputs
        result_data = AgentResponseHandler.extract_combined_result(tool_outputs, response_text)
        
        response = {
            "success": True,
            "agent_id": agent_id,
            "agent_type": agent_type,
            "result": result_data,
            
            # Lightweight metadata
            "metadata": {
                "steps_completed": len(final_state.get("past_steps", [])),
                "tools_used": list(set(
                    t.get("tool") for t in tool_outputs if t.get("tool")
                )),
                "replan_count": final_state.get("replan_count", 0),
                "reflection_count": final_state.get("reflection_count", 0)
            }
        }
        
        # Always include tool_outputs so downstream nodes can resolve attachment paths etc.
        response["tool_outputs"] = tool_outputs

        # Optional detailed outputs for debugging (kept for backward compat)
        if include_tool_outputs:
            pass
        
        if include_trace:
            response["execution_trace"] = final_state.get("execution_trace", [])
        
        return response
    
    @staticmethod
    def build_error_response(
        error_details: Dict[str, Any],
        final_state: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Build standardized error response"""
        
        return {
            "success": False,
            "error": error_details.get("error", "Unknown error"),
            "reason": error_details.get("reason", ""),
            "message": error_details.get("message", ""),
            
            # Include partial results if any work was completed
            "partial_results": {
                "completed_steps": len(final_state.get("past_steps", [])),
                "tool_outputs": final_state.get("tool_outputs", []),
                "execution_trace": final_state.get("execution_trace", [])
            }
        }
        
        
def _extract_message_content(message) -> str:
    """Extract content from any message format"""
    # LangChain messages
    if hasattr(message, 'content'):
        return str(message.content)
    
    # Dict format
    if isinstance(message, dict):
        return str(message.get('content', ''))
    
    # String format
    if isinstance(message, str):
        return message
    
    return str(message)

