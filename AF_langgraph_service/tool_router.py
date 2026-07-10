import json
from typing import List, Dict, Any
from langchain_core.prompts import PromptTemplate
from langchain_core.output_parsers import StrOutputParser
from logging_config import setup_logging


logger = setup_logging("tool_router", level="INFO")


class ToolRouter:
    """
    Intelligently selects relevant tools based on user query.
    Reduces context usage by 70-90% while maintaining full capability.
    """
    
    def __init__(self, llm):
        self.llm = llm
        self.cache = {}  # Cache routing decisions for similar queries
    
    def route_tools(
        self,
        user_query: str,
        tools_config: Dict[str, List[Dict]],
        max_tools: int = 15,
        fallback_threshold: float = 0.3
    ) -> Dict[str, List[Dict]]:
        """
        Select most relevant tools for the given query.
        
        Args:
            user_query: User's natural language query
            tools_config: Full tool configuration
            max_tools: Maximum tools to return (default: 15)
            fallback_threshold: If confidence < threshold, return all tools
            
        Returns:
            Filtered tools_config with only relevant tools
        """
        
        # Count total tools
        total_tools = sum(len(tools) for tools in tools_config.values())
        
        # If tools <= max_tools, no routing needed
        if total_tools <= max_tools:
            logger.info(f"📍 Tool count ({total_tools}) <= max ({max_tools}), skipping routing")
            return tools_config
        
        logger.info(f"🧭 Routing query to select relevant tools from {total_tools} available")
        
        # Check cache
        cache_key = self._get_cache_key(user_query)
        if cache_key in self.cache:
            logger.info("✅ Using cached routing decision")
            return self.cache[cache_key]
        
        # Build tool summary for LLM
        tool_summary = self._build_tool_summary(tools_config)
        
        # Route using LLM
        routing_decision = self._llm_route(user_query, tool_summary, max_tools)
        
        # Parse routing decision
        selected_tools = self._parse_routing_decision(
            routing_decision, 
            tools_config, 
            fallback_threshold
        )
        
        # Cache decision
        self.cache[cache_key] = selected_tools
        
        selected_count = sum(len(tools) for tools in selected_tools.values())
        logger.info(f"✅ Selected {selected_count}/{total_tools} tools for this query")
        
        return selected_tools

    def _build_tool_summary(self, tools_config: Dict[str, List[Any]]) -> str:
        summary_lines = []

        for category, tools in tools_config.items():
            tool_names = [f"{category}.{t.action}" for t in tools]
            descriptions = [(t.description or "")[:50] for t in tools]

            summary_lines.append(f"\n**{category}** ({len(tools)} tools):")
            for name, desc in zip(tool_names, descriptions):
                summary_lines.append(f"  - {name}: {desc}...")

        return "\n".join(summary_lines)

    def _llm_route(self, query: str, tool_summary: str, max_tools: int) -> Dict:
        """Use LLM to select relevant tools."""
        
        routing_prompt = PromptTemplate.from_template("""
You are a tool routing expert. Given a user query and available tools, select the MOST RELEVANT tools needed to complete the task.

USER QUERY:
{query}

AVAILABLE TOOLS:
{tool_summary}

**INSTRUCTIONS:**
1. Analyze what the query is asking for
2. Select ONLY tools directly needed (aim for 5-15 tools, max {max_tools})
3. Include tools for:
   - Primary action (e.g., "find hospitals" → Gmaps tools)
   - Potential follow-up actions (e.g., "email results" → Gmail tools)
   - Data extraction/processing if needed (e.g., LLM.extract_fields)
4. DO NOT include tools unrelated to the query
5. When uncertain, prefer INCLUDING a tool over excluding it

Return your response as JSON with this structure:
{{
  "selected_categories": ["category1", "category2"],
  "selected_tools": ["Category.action1", "Category.action2"],
  "confidence": 0.85,
  "reasoning": "brief explanation"
}}

**CRITICAL:** Return ONLY valid JSON, no markdown, no explanations outside JSON.
""")
        
        chain = routing_prompt | self.llm | StrOutputParser()
        
        try:
            result = chain.invoke({
                "query": query,
                "tool_summary": tool_summary,
                "max_tools": max_tools
            })
            
            # Clean response (remove markdown if present)
            cleaned = result.strip().removeprefix("```json").removesuffix("```").strip()
            routing_decision = json.loads(cleaned)
            
            logger.info(f"🎯 Routing decision: {routing_decision.get('reasoning', 'N/A')}")
            logger.info(f"🎯 Confidence: {routing_decision.get('confidence', 0.0)}")
            
            return routing_decision
            
        except Exception as e:
            logger.error(f"❌ Tool routing failed: {e}. Falling back to all tools.")
            return {"confidence": 0.0, "selected_categories": [], "selected_tools": []}
    
    def _parse_routing_decision(
        self, 
        decision: Dict, 
        tools_config: Dict[str, List[Dict]],
        fallback_threshold: float
    ) -> Dict[str, List[Dict]]:
        """Parse routing decision and filter tools."""
        
        confidence = decision.get("confidence", 0.0)
        
        # Low confidence → return all tools
        if confidence < fallback_threshold:
            logger.warning(f"⚠️ Low confidence ({confidence}), returning ALL tools as fallback")
            return tools_config
        
        selected_categories = set(decision.get("selected_categories", []))
        selected_tool_names = set(decision.get("selected_tools", []))
        
        filtered_config = {}
        
        for category, tools in tools_config.items():
            # Include entire category if selected
            if category in selected_categories:
                filtered_config[category] = tools
                continue
            
            # Or include specific tools
            filtered_tools = []
            for tool in tools:
                full_name = f"{category}.{tool.action}"
                if full_name in selected_tool_names:
                    filtered_tools.append(tool)
            
            if filtered_tools:
                filtered_config[category] = filtered_tools
        
        # Safety: Always include helper tools
        for category in ["LLM", "system"]:
            if category in tools_config and category not in filtered_config:
                filtered_config[category] = tools_config[category]
                logger.info(f"➕ Auto-included {category} category (always useful)")

        return filtered_config
    
    def _get_cache_key(self, query: str) -> str:
        """Generate cache key from query."""
        # Simple hash-based key (you can improve this with embeddings)
        return query.lower().strip()[:100]
    


# @app.post("/call_tool")
# async def call_mcp_tool(tool_name: str, arguments: dict):
#     global mcp_client
#     if not mcp_client or not mcp_client.session:
#         raise HTTPException(status_code=400, detail="MCP Client not connected. Call /connect first.")
    
#     # This uses your existing MCPClient logic to talk to the server
#     result = await mcp_client.session.call_tool(tool_name, arguments)
#     return result

