"""
react/graph.py
───────────────
ReactGraphBuilder — wires the ReAct agent StateGraph.

Graph topologies:

  Without KB, no reflection:
      agent → END

  With KB:
      kb_router → [kb_query_planner → rag → llm_extraction] → agent → END
      kb_router → agent → END   (when router decides no KB needed)

  With reflection (think_back=True):
      … → agent → reflect → (revise → reflect)* → END

  With guardrail only (stay_on_topic=True, think_back=False):
      … → agent → guardrail → END
"""
from __future__ import annotations

import asyncio
import json
import os
from functools import partial
from typing import Any

import networkx as nx
from langchain.agents import AgentExecutor, create_react_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain.prompts.chat import ChatPromptTemplate
from langchain_core.prompts import MessagesPlaceholder
from langgraph.graph import END, StateGraph
from models import AgentState
from multiagents.base.agent_graph import BaseAgentGraph
from multiagents.core.logger import get_logger

from multiagents.models import Act, Plan, PlanStep, Response
from multiagents.shared.helpers import _escape_prompt_braces
from tool_router import ToolRouter
from tools import create_tools
from multiagents.react.prompts import (
    build_executor_prompt,
    build_planner_prompt,
    build_replanner_prompt,
    build_react_prompt,
)
from multiagents.react.nodes import (
    kb_router_node,
    react_node,
    reflect_node,
    should_continue_reflection,
    make_revision_node,
)
from agents import (
    guardrail_node,
    kb_query_planner_node,
    llm_extraction_node,
    rag_node,
)
from helpers.agent_logger_service import AgentStepLogger
from networkx.readwrite import json_graph

logger = get_logger("react.graph")

_AGENT_NODE = "agent"


class ReactGraphBuilder(BaseAgentGraph):

    def build_graph(self, task, tool_tokens=None, tenant_id=None):
        """
        Build execution graph with compact tool descriptions.
        ALL tools are available, but descriptions are compressed to save context.
        """
        self.prepare_tools_for_multiagent(
            task=task,
            tool_tokens=tool_tokens,
            tenant_id=tenant_id,
        )
            

        agent_type = self._classify_agent_type(task)
        # ReAct requires tool-call style formatting; with zero tools it can loop on
        # parser errors ("Missing Action after Thought"). Force direct mode instead.
        if agent_type == "react" and len(self.tools) == 0:
            logger.warning(
                "Classified as react but no tools are available; switching agent type to reflex."
            )
            agent_type = "reflex"
        logger.info(f"Classified agent type: {agent_type}")
        
        main_loop = asyncio.get_running_loop()
        logger_callback = AgentStepLogger(metadata={
            "run_id": self.run_id,
            "node_id": self.node_id,
            "agent_id": self.agent_id,
            "bot_id": self.bot_id,
            "diagram_id": self.diagram_id,
            },
            loop=main_loop
        )
        self.logger_callback = logger_callback

        graph = StateGraph(AgentState)

        if agent_type == "react":
            # Create ReAct prompt and agent
            prompt = build_react_prompt(self.config, task, self.tools)
            # logger.info(f"tools for react agent: {[tool.name, tool.tools for tool in self.tools]}")
            llm_with_callbacks = self.llm.with_config({
                "callbacks": [logger_callback]
            })

            # Reasoning models (o1/o3/o4) reject the 'stop' param that
            # create_react_agent injects by default via llm.bind(stop=...).
            # stop_sequence=False: newer models (gpt-5.x, o3, o4, etc.) reject
            # the 'stop' parameter. Disabling it works correctly for all models.
            react_agent = create_react_agent(
                llm_with_callbacks,
                self.tools,
                prompt,
                stop_sequence=False,
            )
            # global agent_executor  # Define globally for react_node
            
            # Allow enough tool cycles for multi-step tasks; keep configurable via env.
            MAX_REACT_ITERATIONS = int(os.getenv("MAX_REACT_ITERATIONS", "5"))
            REACT_TIMEOUT_SECONDS = int(os.getenv("REACT_TIMEOUT_SECONDS", "600"))
            
            logger.info(f"ReAct agent retry config: max_iterations={MAX_REACT_ITERATIONS}, timeout={REACT_TIMEOUT_SECONDS}s")
            
            
            agent_executor = AgentExecutor(
                agent=react_agent,
                tools=self.tools,
                memory=self.memory,
                verbose=True,
                return_intermediate_steps=True,
                
                # Fail fast on parser errors; react_node handles a single graceful
                # non-ReAct fallback instead of looping internally.
                # Provide a concrete correction so the model can self-repair
                # instead of repeatedly emitting plain prose.
                handle_parsing_errors=(
                    "Output parsing failed. Re-try using STRICT ReAct format:\n"
                    "Thought: <short reasoning>\n"
                    "Action: <one tool name>\n"
                    "Action Input: <valid JSON>\n"
                    "OR if no tool is needed:\n"
                    "Thought: <short reasoning>\n"
                    "Final Answer: <answer>\n"
                    "Do NOT output any other text."
                ),
                max_iterations=MAX_REACT_ITERATIONS,  # ← Limit total loops
                max_execution_time=REACT_TIMEOUT_SECONDS,  # ← Limit total time
                callbacks=[logger_callback],
            )

            if self.knowledge_bases:

                logger.info("Adding KB pipeline with router → planner → rag → agent")

                # 1️⃣ KB ROUTER NODE (NEW)
                graph.add_node(
                    "kb_router",
                    partial(
                        kb_router_node,
                        llm=self.llm,
                        knowledge_bases=self.knowledge_bases,
                        default_kb_id=self.default_kb_id
                    )
                )

                # 2️⃣ EXISTING QUERY PLANNER (UNCHANGED)
                graph.add_node(
                    "kb_query_planner",
                    partial(
                        kb_query_planner_node,
                        llm=self.llm,
                        config=self.config,
                        task=task
                    )
                )

                # 3️⃣ RAG NODE (MINIMAL CHANGE – collections now come from state)
                graph.add_node(
                    "rag",
                    partial(
                        rag_node,
                        agent_config=self.config
                    )
                )

                # 4️⃣ LLM EXTRACTION (UNCHANGED)
                graph.add_node(
                    "llm_extraction",
                    partial(
                        llm_extraction_node,
                        llm_client=self.llm,
                        config=self.config,
                        task=task
                    )
                )

                # 5️⃣ AGENT (UNCHANGED)
                graph.add_node(
                    "agent",
                    lambda s: react_node(s, agent_executor,logger_callback)
                )

                # --------- FLOW ----------
                def _route_after_kb_router(state: dict) -> str:
                    """Skip the full KB pipeline when the router decided no KB is needed."""
                    if state.get("collections") or state.get("selected_kb_ids"):
                        return "kb_query_planner"
                    logger.info("[KB ROUTER] No collections selected — routing directly to agent")
                    return "agent"

                graph.set_entry_point("kb_router")
                graph.add_conditional_edges(
                    "kb_router",
                    _route_after_kb_router,
                    {"kb_query_planner": "kb_query_planner", "agent": "agent"},
                )
                graph.add_edge("kb_query_planner", "rag")
                graph.add_edge("rag", "llm_extraction")
                graph.add_edge("llm_extraction", "agent")

            else:
                logger.info("No knowledge bases provided, skipping KB pipeline")
                graph.add_node("agent", lambda state: react_node(state, agent_executor,logger_callback))
                graph.set_entry_point("agent")

         

        elif agent_type == "plan_execute":
            # ===============================
            # Build prompts
            # ===============================
            planner_prompt = build_planner_prompt(self.config, task)
            replanner_prompt = build_replanner_prompt(self.config, task)
            executor_prompt = build_executor_prompt(self.config, task, self.tools)

            # ===============================
            # Define LLM chains
            # ===============================
            planner = planner_prompt | self.llm.with_structured_output(
                Plan, method="function_calling"
            )
            replanner = replanner_prompt | self.llm.with_structured_output(
                Act, method="function_calling"
            )

            executor_agent = create_react_agent(self.llm, self.tools, executor_prompt, stop_sequence=False)
            executor = AgentExecutor(
                agent=executor_agent,
                tools=self.tools,
                memory=self.memory,
                verbose=True,
                handle_parsing_errors=True,
                return_intermediate_steps=True,
                callbacks=[logger_callback],
            )

            # ===============================
            # Planner node
            # ===============================
            async def plan_step(state: AgentState):
                messages = state.get("messages", [])

                plan_input = {
                    "messages": messages + [HumanMessage(content=state.get("input", task))]
                }

                logger.info("🧭 GENERATING PLAN")
                plan: Plan = await planner.ainvoke(plan_input)

                logger.info(f"🧭 PLAN GENERATED: {plan.steps}")

                return {
                    "plan": plan.steps,  # ← now structured PlanStep[]
                    "messages": messages + [
                        AIMessage(content="Plan generated successfully")
                    ],
                    "execution_trace": state.get("execution_trace", []) + [{
                        "type": "plan",
                        "steps": [step.dict() for step in plan.steps]
                    }]
                }
                
            
            async def execute_tool_with_logging(tool, tool_input):
                # Log start
                await logger_callback._handle_tool_start(
                    {"name": tool.name},
                    tool_input
                )

                try:
                    result = await tool.ainvoke(tool_input)

                    # Log success
                    await logger_callback._handle_tool_end(result)

                    return result

                except Exception as e:
                    await logger_callback._handle_tool_error(e)
                    raise


            # ===============================
            # Execute step node
            # ===============================
            async def execute_step(state: AgentState):
                messages = state.get("messages", [])
                max_retries = 2

                if not state.get("plan"):
                    logger.info("No remaining steps. Moving to replanning.")
                    return state

                current_step: PlanStep = state["plan"][0]
                logger.info(f"🚀 EXECUTING STEP: {current_step.step_id}")

                # Prevent duplicate execution
                for prev_step, _ in state.get("past_steps", []):
                    if prev_step == current_step.step_id:
                        logger.info("Step already executed. Skipping.")
                        return {
                            "plan": state["plan"][1:],
                            "past_steps": state["past_steps"],
                            "messages": messages + [
                                AIMessage(content=f"Skipped duplicate step: {current_step.step_id}")
                            ],
                        }

                for attempt in range(max_retries + 1):
                    try:
                        # Find tool by name from self.tools list
                        tool = next((t for t in self.tools if getattr(t, 'name', None) == current_step.tool), None)
                        if not tool:
                            raise ValueError(f"Tool '{current_step.tool}' not found in available tools")
                        tool_input = current_step.input.copy()

                        # 🔒 GENERIC MCP NORMALIZATION (INFRASTRUCTURE)
                        if isinstance(tool_input, dict) and "payload" in tool_input:
                            tool_input["payload"].setdefault(
                                "tool_name", current_step.tool
                            )
                        
                        

                        observation = await execute_tool_with_logging(tool, tool_input)


                        return {
                            "past_steps": state.get("past_steps", []) + [
                                (current_step.step_id, str(observation))
                            ],
                            "plan": state["plan"][1:],
                            "messages": messages[-8:] + [
                                AIMessage(
                                    content=f"✓ Executed: {current_step.step_id}"
                                )
                            ],
                            "tool_outputs": state.get("tool_outputs", []) + [{
                                "tool": current_step.tool,
                                "input": tool_input,
                                "structuredContent": observation,
                            }],
                            "execution_trace": state.get("execution_trace", []) + [{
                                "type": "execute",
                                "step": current_step.step_id,
                                "tool": current_step.tool,
                                "attempt": attempt + 1,
                            }]
                        }

                    except Exception as e:
                        logger.error(
                            f"Error executing step '{current_step.step_id}' "
                            f"(attempt {attempt + 1}): {str(e)}"
                        )

                        if attempt == max_retries:
                            return {
                                "messages": messages + [
                                    AIMessage(
                                        content=f"❌ Failed after {max_retries + 1} attempts: {str(e)}"
                                    )
                                ],
                                "execution_trace": state.get("execution_trace", []) + [{
                                    "type": "error",
                                    "step": current_step.step_id,
                                    "error": str(e),
                                    "attempts": max_retries + 1,
                                }]
                            }

            # ===============================
            # Replanner node
            # ===============================
            async def replan_step(state: AgentState):
                max_replans = state.get("max_replans", 2)
                new_replan_count = state.get("replan_count", 0) + 1

                if new_replan_count > max_replans:
                    logger.error(f"❌ Max replans exceeded ({max_replans})")
                    
                    # Create summary of what was accomplished
                    past_steps_summary = "\n".join(
                        [f"- {step}: {result[:100]}" for step, result in state.get("past_steps", [])]
                    )
                    
                    fallback_response = f"""Task execution stopped after {max_replans} replan attempts.

            Completed steps:
            {past_steps_summary}

            The task could not be fully completed. Please check:
            1. Tool availability and configuration
            2. Input parameters validity
            3. External service status"""
                    
                    return {
                        "replan_count": new_replan_count,
                        "response": fallback_response,
                        "messages": state["messages"] + [
                            AIMessage(content=fallback_response)
                        ],
                        "execution_trace": state.get("execution_trace", []) + [{
                            "type": "abort",
                            "reason": "max_replans_exceeded",
                            "max_replans": max_replans,
                        }]
                    }

                # ✅ THIS CODE SHOULD BE AT THE SAME LEVEL AS THE IF BLOCK ABOVE
                replan_input = {
                    "input": task,
                    "plan": "\n".join(
    [step.description or step.step_id for step in state.get("plan", [])]    
    ),
                    "past_steps": "\n".join(
                        [f"{s}: {r[:200]}" for s, r in state.get("past_steps", [])]
                    ),
                }

                output = await replanner.ainvoke(replan_input)

                if isinstance(output.action, Response):
                    logger.info("🎯 FINAL RESPONSE GENERATED")
                    return {
                        "response": output.action.response,
                        "replan_count": new_replan_count,
                        "messages": state["messages"] + [
                            AIMessage(content=output.action.response)
                        ],
                        "execution_trace": state.get("execution_trace", []) + [{
                            "type": "final_response",
                            "response": output.action.response,
                            "total_replans": new_replan_count,
                        }]
                    }

                logger.info(f"🔁 REPLANNED (attempt {new_replan_count}/{max_replans}): {len(output.action.steps)} steps")

                return {
                    "plan": output.action.steps,
                    "replan_count": new_replan_count,
                    "messages": state["messages"] + [
                        AIMessage(content=f"Updated Plan (replan {new_replan_count}): {output.action.steps}")
                    ],
                    "execution_trace": state.get("execution_trace", []) + [{
                        "type": "replan",
                        "attempt": new_replan_count,
                        "new_steps": output.action.steps
                    }]
                }
            # ===============================
            # Routing logic
            # ===============================
            def should_end(state: AgentState):
                if state.get("response"):
                    return "guardrail" if self.config.stay_on_topic else END
                return "execute_step" if state.get("plan") else "replan_step"


            # ===============================
            # Graph wiring
            # ===============================
            graph.add_node("planner", plan_step)
            graph.add_node("execute_step", execute_step)
            graph.add_node("replan_step", replan_step)

            graph.set_entry_point("planner")
            graph.add_edge("planner", "execute_step")
            graph.add_edge("execute_step", "replan_step")

            graph.add_conditional_edges(
                "replan_step",
                should_end,
                {
                    "execute_step": "execute_step",
                    "replan_step": "replan_step",
                    "guardrail": "guardrail",
                    END: END,
                },
            )

        elif agent_type == "reflex":
            # Reflex mode should use a plain chat system prompt (no ReAct template vars/tools).
            safe_task = _escape_prompt_braces(task)
            system_prompt = (
                f"You are {self.config.name}, a {self.config.description} agent.\n"
                f"Your task is to: {safe_task}.\n"
                "Respond directly and concisely."
            )
            if self.config.sound_natural:
                system_prompt += "\nRespond in a natural, conversational tone."
            if self.config.stay_on_topic:
                system_prompt += "\nStay strictly on topic. Redirect if off-track."
            if self.config.explain_clearly:
                system_prompt += "\nExplain your reasoning and steps clearly."

            prompt = ChatPromptTemplate.from_messages(
                [
                    ("system", system_prompt),
                    MessagesPlaceholder(variable_name="messages"),
                ]
            )
            chain = prompt | self.llm | StrOutputParser()

            async def reflex_node(state: AgentState):
                try:
                    await logger_callback.on_llm_start({}, [])

                    result = await chain.ainvoke({"messages": state["messages"]})

                    await logger_callback.on_llm_end(result)

                    state["messages"].append(AIMessage(content=result))
                    return state

                except Exception as e:
                    await logger_callback.on_chain_error(e)
                    raise


            if self.retriever:
                graph.add_node("rag", lambda state: rag_node(state, self.retriever))
                graph.add_node("agent", reflex_node)
                graph.add_edge("rag", "agent")
                graph.set_entry_point("rag")
            else:
                graph.add_node("agent", reflex_node)
                graph.set_entry_point("agent")
        
        if self.config.think_back:
            graph.add_node(
                "reflect", lambda state: reflect_node(state, self.llm, self.config)
            )

            # ✅ CONNECT LAST EXECUTION NODE → REFLECT
            if agent_type == "react":
                graph.add_edge("agent", "reflect")

            graph.add_node("revise", make_revision_node(agent_executor))

            graph.add_conditional_edges(
                "reflect",
                should_continue_reflection,
                {
                    "revise": "revise",
                    END: END,
                },
            )

            graph.add_edge("revise", "reflect")



        if self.config.stay_on_topic:
            graph.add_node("guardrail", lambda state: guardrail_node(state, self.config))
            graph.add_edge("guardrail", END)

        return graph

    def prepare_tools_for_multiagent(self, task, tool_tokens=None, tenant_id=None):
        """Create tools with same routing/compaction/token behavior as legacy build_graph."""
        total_tools = sum(len(v) for v in self.original_tools_config.values())
        tools_config = self.original_tools_config

        if total_tools > TOOL_COMPACT_THRESHOLD:
            tools_config = self.tool_router.route_tools(
                user_query=task,
                tools_config=tools_config,
                max_tools=10,
            )
            use_compact = True
        else:
            use_compact = True  # Enable compact mode to auto-generate better tool descriptions

        self.tools = create_tools(
            tools_config,
            tenant_id or self.tenant_id,
            tool_tokens=tool_tokens,
            use_compact=use_compact,
        )
        logger.info(
            "[prepare_tools_for_multiagent] tool_tokens keys: %s",
            list((tool_tokens or {}).keys()),
        )
        logger.info(
            "✅ Prepared %s tools for agent execution",
            len(self.tools or []),
        )

    def export_graph_for_react_flow(self, graph: StateGraph) -> Dict:
        # [Unchanged, included for completeness]
        G = nx.DiGraph()
        for node_name in graph.nodes:
            G.add_node(
                node_name, label=node_name.replace("_", " ").title(), type="node"
            )
        for source, target in graph.edges:
            G.add_edge(source, target)
        G.add_node("START", label="Start", type="start")
        G.add_node("END", label="End", type="end")
        if graph.set_entry_point:
            G.add_edge("START", graph.set_entry_point)
        for node in graph.nodes:
            if not any(source == node for source, _ in graph.edges):
                G.add_edge(node, "END")
        # graph_data = json_graph.node_link_data(G)
        graph_data = json_graph.node_link_data(G, edges="links")

        react_flow_nodes = [
            {
                "id": node["id"],
                "type": node.get("type", "default"),
                "data": {"label": node.get("label", node["id"])},
                "position": {"x": 100 * i, "y": 100},
            }
            for i, node in enumerate(graph_data["nodes"])
        ]
        react_flow_edges = [
            {
                "id": f"e{edge['source']}-{edge['target']}",
                "source": edge["source"],
                "target": edge["target"],
            }
            for edge in graph_data["links"]
        ]
        return {"nodes": react_flow_nodes, "edges": react_flow_edges}

    

