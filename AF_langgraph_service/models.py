# """Standalone models for multiagents modules (no app import to avoid circular deps)."""

# import operator
# from enum import Enum
# from typing import Annotated, Any, Dict, List, Optional, Tuple, Union
# from typing_extensions import TypedDict

# from langchain_core.messages import BaseMessage
# from pydantic import BaseModel, Field


# class LLMS(str, Enum):
#     OPENAI = "openai"
#     ANTHROPIC = "anthropic"


# class AgentType(str, Enum):
#     NONE = "none"
#     REACT = "react"
#     PLANNER = "planner"
#     REFLEX = "reflex"
#     DECISION = "decision"


# class responsebehaviour(str, Enum):
#     ASK_FOR_CLARIFICATION = "ask_for_clarification"
#     ESCALATE_TO_HUMAN = "escalate_to_human"
#     GIVE_BEST_GUESS = "give_best_guess"
#     DECLINE_TO_ANSWER = "decline_to_answer"


# class ResponseLength(str, Enum):
#     CONCISE = "concise"
#     MODERATE = "moderate"
#     DETAILED = "detailed"


# class GuardrailsConfig(BaseModel):
#     no_financial_advice: bool = False
#     no_medical_advice: bool = False
#     no_legal_advice: bool = False
#     no_competitor_mentions: bool = False
#     no_personal_data: bool = False
#     no_price_negotiations: bool = False
#     response_behaviour: responsebehaviour = responsebehaviour.ASK_FOR_CLARIFICATION
#     response_length: ResponseLength = ResponseLength.MODERATE


# class ToolDefinition(BaseModel):
#     category: str
#     action: str
#     description: str
#     endpoint: str
#     parameters: List[Dict[str, Any]] = Field(default_factory=list)
#     mcp_server_params: Optional[Dict[str, Any]] = Field(default=None)


# class KBMeta(BaseModel):
#     kb_id: int
#     collection_name: str
#     summary: Optional[str] = ""


# class AgentConfig(BaseModel):
#     name: str
#     description: str
#     llm_provider: LLMS
#     llm_model: str
#     llm_api_key: Optional[str] = None
#     tools_config: Dict[str, List[ToolDefinition]] = Field(default_factory=dict)
#     examples: Optional[List[Dict[str, str]]] = Field(default_factory=list)
#     knowledge_bases: Optional[List[KBMeta]] = None
#     default_kb_id: Optional[int] = None
#     think_back: bool = False
#     max_reflections: int = 2
#     max_workers: int = 3
#     max_replans: int = 5
#     worker_can_communicate: bool = True
#     guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)
#     memory_mode: Optional[str] = "structured"


# class WorkerSpec(BaseModel):
#     worker_id: str
#     subtask: str
#     required_tools: List[str] = Field(default_factory=list)
#     depends_on: List[str] = Field(default_factory=list)
#     priority: int = 1


# class WorkerResult(BaseModel):
#     worker_id: str
#     subtask: str
#     output: str
#     tool_outputs: List[Dict[str, Any]] = Field(default_factory=list)
#     success: bool = True
#     error: Optional[str] = None


# class SupervisorPlan(BaseModel):
#     workers: List[WorkerSpec] = Field(default_factory=list)
#     communication_required: bool = False
#     final_aggregation_prompt: Optional[str] = None


# class PlanStep(BaseModel):
#     step_id: str
#     tool: str
#     input: dict = {}
#     description: Optional[str] = None


# class Plan(BaseModel):
#     steps: List[PlanStep]


# class Response(BaseModel):
#     response: str


# class Act(BaseModel):
#     action: Union[Response, Plan]


# class DecisionAgentInput(BaseModel):
#     llm_provider: str
#     llm_model: str
#     llm_api_key: Optional[str] = None
#     prompt: str
#     parameters: Optional[Dict[str, Any]] = None


# class DecisionOutput(BaseModel):
#     decision: str
#     reasoning: str
#     decision_data: Optional[Dict[str, Any]] = None


# class KBRouteDecision(BaseModel):
#     selected_kb_ids: List[int] = Field(default_factory=list)
#     fallback_to_default: bool = False
#     reason: str = ""


# class ExtractedQuery(BaseModel):
#     search_text: str
#     reasoning: Optional[str] = None


# class KBQueryOutput(BaseModel):
#     queries: List[ExtractedQuery] = Field(default_factory=list)
#     overall_reasoning: Optional[str] = None


# class DiscoveredParameter(BaseModel):
#     name: str
#     type: str
#     source: str
#     description: str


# class TaskParameterAnalysis(BaseModel):
#     required_parameters: List[DiscoveredParameter] = Field(default_factory=list)
#     optional_parameters: List[DiscoveredParameter] = Field(default_factory=list)


# class ReflectionTestRequest(BaseModel):
#     user_message: str
#     assistant_message: str


# class ReflectionTestResponse(BaseModel):
#     reflection: Optional[Dict[str, Any]]


# class AgentState(TypedDict, total=False):
#     messages: List[BaseMessage]
#     memory: Optional[str]
#     plan: Optional[List[Any]]
#     past_steps: Annotated[List[Tuple[str, str]], operator.add]
#     response: Optional[str]
#     topic: Optional[str]
#     reflection: Optional[Dict[str, Any]]
#     history: Optional[List[BaseMessage]]
#     agent_scratchpad: Optional[List[BaseMessage]]
#     parameters: Optional[Dict[str, Any]]
#     tool_outputs: Annotated[List[Dict[str, Any]], operator.add]
#     execution_trace: Annotated[List[Dict[str, Any]], operator.add]
#     replan_count: int
#     max_replans: int
#     kb_queries: Optional[List]
#     kb_query_reasoning: Optional[str]
#     kb_results: Optional[Dict[str, List]]
#     kb_found: Optional[bool]
#     llm_extraction_results: Optional[Dict[str, Any]]
#     selected_kb_ids: Optional[List[int]]
#     collections: Optional[List[str]]
#     reflection_count: int
#     max_reflections: int
#     needs_revision: bool
#     decision: Optional[Dict[str, Any]]
#     workers: Optional[List[Dict[str, Any]]]
#     worker_results: Optional[List[Dict[str, Any]]]
#     supervisor_plan: Optional[Dict[str, Any]]
#     context_data: Optional[Any]
#     candidates: Optional[Any]
#     evaluations: Optional[Any]
"""Standalone models for multiagents modules (no app import to avoid circular deps)."""

import operator
from enum import Enum
from typing import Annotated, Any, Dict, List, Optional, Tuple, Union
from typing_extensions import TypedDict

from langchain_core.messages import BaseMessage
from pydantic import BaseModel, Field


class LLMS(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class AgentType(str, Enum):
    NONE = "none"
    REACT = "react"
    PLANNER = "planner"
    REFLEX = "reflex"
    DECISION = "decision"


class responsebehaviour(str, Enum):
    ASK_FOR_CLARIFICATION = "ask_for_clarification"
    ESCALATE_TO_HUMAN = "escalate_to_human"
    GIVE_BEST_GUESS = "give_best_guess"
    DECLINE_TO_ANSWER = "decline_to_answer"


class ResponseLength(str, Enum):
    CONCISE = "concise"
    MODERATE = "moderate"
    DETAILED = "detailed"


class GuardrailsConfig(BaseModel):
    no_financial_advice: bool = False
    no_medical_advice: bool = False
    no_legal_advice: bool = False
    no_competitor_mentions: bool = False
    no_personal_data: bool = False
    no_price_negotiations: bool = False
    response_behaviour: responsebehaviour = responsebehaviour.ASK_FOR_CLARIFICATION
    response_length: ResponseLength = ResponseLength.MODERATE


class ToolDefinition(BaseModel):
    category: str
    action: str
    description: str
    endpoint: str
    parameters: List[Dict[str, Any]] = Field(default_factory=list)
    mcp_server_params: Optional[Dict[str, Any]] = Field(default=None)


class KBMeta(BaseModel):
    kb_id: int
    collection_name: str
    summary: Optional[str] = ""


class AgentConfig(BaseModel):
    name: str
    description: str
    llm_provider: LLMS
    llm_model: str
    llm_api_key: Optional[str] = None
    tools_config: Dict[str, List[ToolDefinition]] = Field(default_factory=dict)
    examples: Optional[List[Dict[str, str]]] = Field(default_factory=list)
    knowledge_bases: Optional[List[KBMeta]] = None
    default_kb_id: Optional[int] = None
    think_back: bool = False
    max_reflections: int = 2
    max_workers: int = 3
    max_replans: int = 5
    worker_can_communicate: bool = True
    guardrails: GuardrailsConfig = Field(default_factory=GuardrailsConfig)
    memory_mode: Optional[str] = "structured"


class WorkerSpec(BaseModel):
    worker_id: str
    subtask: str
    required_tools: List[str] = Field(default_factory=list)
    depends_on: List[str] = Field(default_factory=list)
    priority: int = 1


class WorkerResult(BaseModel):
    worker_id: str
    subtask: str
    output: str
    tool_outputs: List[Dict[str, Any]] = Field(default_factory=list)
    success: bool = True
    error: Optional[str] = None


class SupervisorPlan(BaseModel):
    workers: List[WorkerSpec] = Field(default_factory=list)
    communication_required: bool = False
    final_aggregation_prompt: Optional[str] = None


class PlanStep(BaseModel):
    step_id: str
    tool: str
    input: dict = {}
    description: Optional[str] = None


class Plan(BaseModel):
    steps: List[PlanStep]


class Response(BaseModel):
    response: str


class Act(BaseModel):
    action: Union[Response, Plan]


class DecisionAgentInput(BaseModel):
    llm_provider: str
    llm_model: str
    llm_api_key: Optional[str] = None
    prompt: str
    parameters: Optional[Dict[str, Any]] = None


class DecisionOutput(BaseModel):
    decision: str
    reasoning: str
    decision_data: Optional[Dict[str, Any]] = None

class AgentResponse(BaseModel):
    response: str
    tool_outputs: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    execution_trace: Optional[List[Dict[str, Any]]] = Field(default_factory=list)
    error: Optional[str] = None

class KBRouteDecision(BaseModel):
    selected_kb_ids: List[int] = Field(default_factory=list)
    fallback_to_default: bool = False
    reason: str = ""


class ExtractedQuery(BaseModel):
    search_text: str
    reasoning: Optional[str] = None


class KBQueryOutput(BaseModel):
    queries: List[ExtractedQuery] = Field(default_factory=list)
    overall_reasoning: Optional[str] = None


class DiscoveredParameter(BaseModel):
    name: str
    type: str
    source: str
    description: str


class TaskParameterAnalysis(BaseModel):
    required_parameters: List[DiscoveredParameter] = Field(default_factory=list)
    optional_parameters: List[DiscoveredParameter] = Field(default_factory=list)


class ReflectionTestRequest(BaseModel):
    user_message: str
    assistant_message: str


class ReflectionTestResponse(BaseModel):
    reflection: Optional[Dict[str, Any]]


class AgentState(TypedDict, total=False):
    task: Optional[str]
    messages: List[BaseMessage]
    memory: Optional[str]
    plan: Optional[List[Any]]
    past_steps: Annotated[List[Tuple[str, str]], operator.add]
    response: Optional[str]
    topic: Optional[str]
    reflection: Optional[Dict[str, Any]]
    history: Optional[List[BaseMessage]]
    agent_scratchpad: Optional[List[BaseMessage]]
    parameters: Optional[Dict[str, Any]]
    tool_outputs: Annotated[List[Dict[str, Any]], operator.add]
    execution_trace: Annotated[List[Dict[str, Any]], operator.add]
    replan_count: int
    max_replans: int
    kb_queries: Optional[List]
    kb_query_reasoning: Optional[str]
    kb_results: Optional[Dict[str, List]]
    kb_found: Optional[bool]
    llm_extraction_results: Optional[Dict[str, Any]]
    selected_kb_ids: Optional[List[int]]
    collections: Optional[List[str]]
    reflection_count: int
    max_reflections: int
    needs_revision: bool
    decision: Optional[Dict[str, Any]]
    workers: Optional[List[Dict[str, Any]]]
    worker_results: Optional[List[Dict[str, Any]]]
    supervisor_plan: Optional[Dict[str, Any]]
    context_data: Optional[Any]
    candidates: Optional[Any]
    evaluations: Optional[Any]

    # ── Decision agent intermediate state ────────────────────────────────────
    context_summary: Optional[str]      # context_node  → analyst_node
    analysis: Optional[str]             # analyst_node  → evaluator_node
    evaluation: Optional[str]           # evaluator_node → decider_node
    parameters_text: Optional[str]      # context_node  → all downstream nodes
                                        # (also used by Planner — was already
                                        #  written but not declared)
    status: Optional[str]               # "pending" | "error" | "success"
                                        # (also used by Planner/Reflex — was
                                        #  already written but not declared)
    result: Optional[str]               # final LLM answer from last node
                                        # (also used by Planner/Reflex)
    error: Optional[str]                # error message when status == "error"
    session_id: Optional[str]           # propagated through all nodes
    agent_name: Optional[str]           # "decision_agent" | "planner_agent" etc.
    steps_taken: Optional[List[Dict[str, Any]]]   # ReAct-style trace
    tool_calls: Optional[List[Dict[str, Any]]]    # all tool invocations + results
    
    # ── Additional decision agent fields ──────────────────────────────────────
    updated_context: Optional[Dict[str, Any]]     # context enrichment from KB/tools
    accumulated_context: Optional[str]            # carried through pipeline unchanged
    route: Optional[str]                          # "direct" | "analysis_only" | "full_pipeline" | "clarify"
    route_reasoning: Optional[str]                # explanation for routing decision
    missing_params: Optional[List[str]]           # parameters missing for clarification

