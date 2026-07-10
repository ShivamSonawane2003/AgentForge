
from langchain.agents import create_react_agent, AgentExecutor
from langchain_core.prompts import PromptTemplate
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, SystemMessage
from langchain_core.runnables import RunnablePassthrough
from langchain_core.output_parsers import StrOutputParser
from langchain.memory import (
    CombinedMemory,
    ConversationBufferMemory,
    ConversationSummaryBufferMemory,
)
from langchain.text_splitter import RecursiveCharacterTextSplitter
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_anthropic import ChatAnthropic
from langchain_community.vectorstores import Qdrant
from qdrant_client import QdrantClient
from langgraph.graph import StateGraph, END
from langchain_core.language_models import BaseLanguageModel

import networkx as nx
from networkx.readwrite import json_graph
import requests
import json
import logging
from typing import Dict, List, Any, Optional, TypedDict
from enum import Enum
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from pathlib import Path
import os
from langsmith import Client as LangSmithClient
from langchain_core.prompts import FewShotPromptTemplate, MessagesPlaceholder
from langchain_experimental.plan_and_execute import (
    PlanAndExecute,
    load_agent_executor,
    load_chat_planner,
)
from langchain.prompts.chat import ChatPromptTemplate
from typing import Union, Tuple, Annotated
import json
import asyncio
import operator
from langchain.schema import Document
# from langchain.vectorstores.utils import maximal_marginal_relevance
import numpy as np
import copy
import re
from datetime import datetime, timedelta
from qdrant_client.models import Filter, FieldCondition, MatchValue, MatchAny
import json

# Create logs directory next to this file
from functools import partial

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import get_config_list
from tool_router import ToolRouter
from helpers.agent_response_handler import AgentResponseHandler
from helpers.agent_logger_service import AgentStepLogger
from multiagents import build_multiagent_graph

# Create logs directory next to this file
log_dir = Path(__file__).resolve().parent / "logs"
log_dir.mkdir(parents=True, exist_ok=True)

log_path = log_dir / "rfq_agent.log"

# Rotate when file reaches 10 MB, keep last 5 backups
file_handler = RotatingFileHandler(
    log_path,
    maxBytes=10 * 1024 * 1024,  # 10 MB
    backupCount=5,             # rfq_agent.log.1 ... rfq_agent.log.5
    encoding="utf-8"
)

logging.basicConfig(
    level=logging.INFO,  # Use DEBUG for more detailed logs
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        file_handler,
        logging.StreamHandler(),  # Console output
    ],
)

print(f"Log file path: {log_path}")
print(f"Exists: {log_path.exists()}")

logger = logging.getLogger("rfq_agent")
logger.info("RFQ Agent logger initialized and writing to log file.")

TOOL_COMPACT_THRESHOLD = 20

# 1. Setup LangSmith (disabled by default to avoid noisy rate-limit warnings)
LANGSMITH_ENABLED = os.getenv("LANGSMITH_ENABLED", "false").strip().lower() in ("1", "true", "yes")
if LANGSMITH_ENABLED:
    langsmith = LangSmithClient(api_key=os.getenv("LANGSMITH_API_KEY", ""))
    logger.info("LangSmith client enabled")
else:
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"
    langsmith = None
    logger.info("LangSmith client disabled")

app = FastAPI(title="AI Agent Backend")


@app.middleware("http")
async def log_requests(request: Request, call_next):
    logger.info(f"Incoming request: {request.method} {request.url}")
    try:
        body = await request.body()
        # logger.info(f"Request body: {body.decode('utf-8')}")
    except Exception as e:
        logger.warning(f"Could not read request body: {e}")

    request._body = body
    response = await call_next(request)
    logger.info(f"Completed request {request.url} -> {response.status_code}")
    return response


# Schemas
class LLMS(Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"


class UIAgentType(str, Enum):
    NONE = "none"
    REACT_AGENT = "react_agent"
    PLANNER_AGENT = "planner_agent"
    REFLEX_AGENT = "reflex_agent"
    DECISION_AGENT = "decision_agent"
    # Backward-compatible legacy values from existing persisted agents/UI payloads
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

    @classmethod
    def _missing_(cls, value):
        if isinstance(value, str):
            normalized = value.strip().lower()
            for member in cls:
                if member.value == normalized or member.name.lower() == normalized:
                    return member
        return None


class DecisionAgentInput(BaseModel):
    llm_provider: str = Field(
        ..., description="Provider name, e.g. openai or anthropic"
    )
    llm_model: str = Field(
        ..., description="Model name like gpt-4-turbo or claude-3-sonnet"
    )
    llm_api_key: Optional[str] = Field(
        default=None,
        description="LLM API key (falls back to env vars if omitted)"
    )
    prompt: str = Field(..., description="Prompt or decision scenario")
    parameters: Optional[Dict[str, Any]] = Field(
        default=None, description="Dynamic input values for the decision"
    )


class DecisionOutput(BaseModel):
    decision: str = Field(..., description="Final routing decision")
    reasoning: str = Field(..., description="Why this decision was taken")
    decision_data: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional task-specific data"
    )





def execute_decision_agent(data: DecisionAgentInput) -> Dict[str, Any]:
    """Executes a Decision Agent using the provided LLM and input parameters."""

    logger.info("==== execute_decision_agent started ====")

    logger.debug("Incoming DecisionAgentInput object: %s", data)
    logger.debug("LLM Provider: %s", data.llm_provider)
    logger.debug("LLM Model: %s", data.llm_model)

    # 1. Choose the LLM provider
    logger.info("Selecting LLM provider")
    api_key = _resolve_llm_api_key(data.llm_provider, data.llm_api_key)

    if data.llm_provider.lower() == "openai":
        logger.info("Using OpenAI LLM")
        llm = ChatOpenAI(model=data.llm_model, api_key=api_key)

    elif data.llm_provider.lower() == "anthropic":
        logger.info("Using Anthropic LLM")
        llm = ChatAnthropic(model=data.llm_model, api_key=api_key)

    else:
        logger.error(
            "Unsupported LLM provider received: %s",
            data.llm_provider
        )
        raise ValueError(f"Unsupported LLM provider: {data.llm_provider}")

    # 2. Base prompt (UNCHANGED behavior)
    logger.debug("Building base prompt template")

    base_prompt = """You are a decision-making AI. Analyze the following context and inputs, then make a clear decision.

Context / Task:
{prompt}

Inputs:
{parameters}

Respond with valid JSON only.
- Always include "decision" and "reasoning".
- Include additional fields ONLY if the task explicitly asks for them.
- Do not invent extra keys.
"""
    prompt_template = ChatPromptTemplate.from_template(base_prompt)

    # 3. Prepare inputs
    logger.info("Preparing prompt inputs for LLM")

    inputs = {
        "prompt": data.prompt,
        "parameters": json.dumps(data.parameters or {}, indent=2),
    }

    logger.debug("Prepared LLM inputs:\n%s", json.dumps(inputs, indent=2))

    # 4. Detect intent from TASK
    logger.info("Detecting whether decision_data is expected from task")

    task_lower = (data.prompt or "").lower()
    logger.debug("Lowercased task prompt: %s", task_lower)

    expects_decision_data = any(
        phrase in task_lower
        for phrase in [
            "decision_data",
            "additional data",
            "additional information",
            "extra data",
            "details for downstream",
        ]
    )

    logger.info(
        "expects_decision_data evaluated to: %s",
        expects_decision_data
    )

    # 5. Run chain (structured ONLY if requested)
    if expects_decision_data:
        logger.info(
            "Structured output requested — using with_structured_output"
        )

        chain = prompt_template | llm.with_structured_output(DecisionOutput)

        logger.debug("Invoking structured LLM chain")
        decision_output = chain.invoke(inputs)

        logger.debug(
            "Structured DecisionOutput received: %s",
            decision_output
        )

        decision_data = decision_output.model_dump()
        logger.debug(
            "Structured decision_data after model_dump(): %s",
            decision_data
        )

    else:
        logger.info(
            "Structured output NOT requested — using raw string output"
        )

        chain = prompt_template | llm | StrOutputParser()

        logger.debug("Invoking unstructured LLM chain")
        result_text = chain.invoke(inputs)

        logger.debug(
            "Raw LLM text output received:\n%s",
            result_text
        )

        normalized_text = (result_text or "").strip()

        # Handle common LLM wrapper format: ```json ... ```
        fenced_match = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", normalized_text, re.IGNORECASE)
        if fenced_match:
            normalized_text = fenced_match.group(1).strip()

        def _extract_decision_from_text(text: str) -> str:
            value = (text or "").strip().strip("`\"'")
            if not value:
                return ""

            
            kv_match = re.search(
                r'(?im)^[\s\"\']*decision[\s\"\']*[:=]\s*[\"\']?([^\"\'\n\r{}]+)',
                value,
            )
            if kv_match:
                return kv_match.group(1).strip().strip("`\"'")

            # Fallback: first meaningful line, cleaned
            first_line = next((ln.strip() for ln in value.splitlines() if ln.strip()), "")
            return first_line.strip("`\"'")

        try:
            decision_data = json.loads(normalized_text)
            logger.info("Successfully parsed LLM output as JSON")
            logger.debug("Parsed decision_data: %s", decision_data)

            if isinstance(decision_data, dict) and "decision" not in decision_data:
                lowered = {str(k).lower(): v for k, v in decision_data.items()}
                if "decision" in lowered:
                    decision_data = {
                        "decision": str(lowered.get("decision", "")).strip(),
                        "reasoning": str(lowered.get("reasoning", "")).strip() or "Parsed from JSON",
                    }
            elif isinstance(decision_data, str):
                decision_data = {
                    "decision": _extract_decision_from_text(decision_data),
                    "reasoning": "Parsed from JSON string",
                }

        except Exception as parse_error:
            logger.warning(
                "Failed to parse LLM output as JSON. Falling back to raw output",
                exc_info=parse_error
            )

            extracted_decision = _extract_decision_from_text(normalized_text)

            decision_data = {
                "decision": extracted_decision.strip(),
                "reasoning": "Raw model output (not valid JSON)",
            }

            logger.debug(
                "Fallback decision_data constructed: %s",
                decision_data
            )

    # 6. Return response (UNCHANGED contract)
    response = {
        "provider": data.llm_provider,
        "model": data.llm_model,
        "decision": decision_data,
    }

    logger.info("execute_decision_agent completed successfully")
    logger.debug("Final response payload: %s", response)

    return response

class ToolDefinition(BaseModel):
    category: str = Field(
        ..., description="Category of the tool (e.g., Gmaps, HubSpot)"
    )
    action: str = Field(..., description="Action name of the tool (e.g., commute_time)")
    description: str = Field(..., description="Description of the tool")
    endpoint: str = Field(..., description="API endpoint for the tool")
    parameters: List[Dict[str, Any]] = Field(
        default_factory=list, description="Parameters for the tool"
    )
    mcp_server_params: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional MCP server routing details for remote tools (e.g., transport/url).",
    )

class KBMeta(BaseModel):
    kb_id: int
    collection_name: str
    summary: Optional[str] = ""
    embedding_model: Optional[str] = None
    vector_size: Optional[int] = None

class AgentConfig(BaseModel):
    name: str = Field(..., description="Agent name")
    description: str = Field(..., description="Agent description")
    llm_provider: LLMS = Field(..., description="LLM provider")
    llm_model: str = Field(..., description="LLM model")
    agent_type: UIAgentType = Field(
        default=UIAgentType.REACT_AGENT,
        description="UI-selected agent type",
    )
    llm_api_key: Optional[str] = Field(
        default=None,
        description="LLM API key (falls back to provider env var if omitted)",
    )
    embedding_provider: Optional[str] = Field(
        default=None,
        description="Embedding provider (optional; defaults resolved at runtime)",
    )
    embedding_model: Optional[str] = Field(
        default=None,
        description="Embedding model (optional; defaults resolved at runtime)",
    )
    embedding_api_key: Optional[str] = Field(
        default=None,
        description="Embedding API key (optional; defaults resolved at runtime)",
    )
    tools_config: Dict[str, List[ToolDefinition]] = Field(
        default_factory=dict,
        description="Tools configuration, grouped by category (e.g., {'Gmaps': [...], 'HubSpot': [...]})",
    )
    examples: Optional[List[Dict[str, str]]] = Field(
        default_factory=list,
        description="Few-shot examples: [{'input': str, 'output': str}]",
    )
    # knowledge_base: Optional[List[str]] = Field(
    #     default=None,
    #     description="List of Qdrant collections to use for retrieval"
    # )
    knowledge_bases: Optional[List[KBMeta]] = None
    default_kb_id: Optional[int] = Field(
        default=None,
        description="Fallback KB ID if router finds no match"
    )
    remember_now: bool = Field(True, description="Short-term memory")
    remember_long: bool = Field(False, description="Long-term memory")
    sound_natural: bool = Field(False, description="Conversational tone")
    think_back: bool = Field(False, description="Reflection loop")
    stay_on_topic: bool = Field(False, description="Topic guardrails")
    topic: Optional[str] = Field(None, description="Topic for guardrails")
    explain_clearly: bool = Field(False, description="Explain steps")
    guardrails: GuardrailsConfig = Field(
        default_factory=GuardrailsConfig,
        description="Guardrails used by planner/reflex/decision multiagents",
    )
    execution_mode: Optional[str] = Field(
        default="standard",
        description="'standard' (built from config) or 'custom_code' (runs an uploaded graph.py)",
    )
    custom_code_path: Optional[str] = Field(
        default=None,
        description="Relative path to the agent's graph.py, set only when execution_mode='custom_code'",
    )


class TaskInput(BaseModel):
    task: str = Field(..., description="Task for the agent")
    config: AgentConfig
    parameters: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description="Dynamic parameters for the task (e.g., message_id)",
    )
    tenant_id: Optional[str] = Field(
        None, description="Tenant ID for multi-tenant systems"
    )
    run_id: Optional[int] = Field(
        None, description="Workflow run ID (if called from workflow)"
    )
    node_id: Optional[str] = Field(
        None, description="Workflow node ID (if called from workflow)"
    )
    agent_id: Optional[int] = Field(
        None, description="Agent ID from workflow"
    )
    bot_id: Optional[str] = Field(
        None, description="Bot ID"
    )
    diagram_id: Optional[int] = Field(
        None, description="Diagram ID"
    )
    tool_tokens: Optional[Dict[str, Dict[str, Any]]] = None
    history: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Prior conversation turns [{'query':..., 'response':...}] injected by the caller for agent memory",
    )


# class Plan(BaseModel):
#     """Plan to follow in future"""

#     steps: List[str] = Field(description="Different steps to follow, in order.")

class PlanStep(BaseModel):
    step_id: str
    tool: str
    input: dict = {}
    description: str | None = None


class Plan(BaseModel):
    steps: list[PlanStep]


class Response(BaseModel):
    """Final answer to user."""

    response: str


class Act(BaseModel):
    """Either perform new plan or give final response."""

    action: Union[Response, Plan] = Field(
        description="Action to perform: Response for final answer, or Plan for next steps."
    )


class AgentState(TypedDict):
    messages: List[BaseMessage]
    memory: Optional[str]  # Serialized memory
    plan: Optional[List[str]]  # List of plan steps
    past_steps: Annotated[List[Tuple[str, str]], operator.add]  # List of (task, result)
    response: Optional[str]  # Final response
    topic: Optional[str]
    reflection: Optional[Dict[str, Any]]
    history: Optional[List[BaseMessage]]
    agent_scratchpad: Optional[List[BaseMessage]]
    parameters: Optional[Dict[str, Any]]  # Dynamic parameters for tools
    tool_outputs: Annotated[List[Dict[str, Any]], operator.add]

    execution_trace: Annotated[
        List[Dict[str, Any]],
        operator.add
    ]
    replan_count:int=0
    max_replans: int
    
    #  KB PIPELINE STATE
    kb_queries: Optional[List]
    kb_query_reasoning: Optional[str]
    kb_results: Optional[Dict[str, List]]
    kb_found: Optional[bool]
    llm_extraction_results: Optional[Dict[str, Any]]

    # KB ROUTER OUTPUT (NEW)
    selected_kb_ids: Optional[List[int]]
    collections: Optional[List[str]] 
    
    #Reflection 
    reflection_count: int
    max_reflections: int
    needs_revision: bool


class KBRouteDecision(BaseModel):
    selected_kb_ids: List[int] = Field(default_factory=list)
    fallback_to_default: bool = False
    reason: str = ""




class ExtractedQuery(BaseModel):
    """Single semantic query for KB search."""
    search_text: str = Field(description="The semantic search query text")
    reasoning: Optional[str] = Field(
        default=None,
        description="Why this query was extracted"
    )
    


class DiscoveredParameter(BaseModel):
    name: str
    type: str  # string | object | array | number | boolean
    source: str  # tool | task | rule
    description: str

    

class TaskParameterAnalysis(BaseModel):
    required_parameters: List[DiscoveredParameter] = Field(
        default_factory=list,
        description="List of required input parameters"
    )
    optional_parameters: List[DiscoveredParameter] = Field(
        default_factory=list,
        description="List of optional input parameters"
    )

  


class KBQueryOutput(BaseModel):
    """Output from the query planner with structured queries."""
    queries: List[ExtractedQuery] = Field(
        default_factory=list,
        description="List of queries with filters for hybrid search"
    )
    overall_reasoning: Optional[str] = Field(
        default=None,
        description="Overall reasoning for the query plan"
    )
  


class DiscoveredParameter(BaseModel):
    name: str
    type: str  # string | object | array | number | boolean
    source: str  # tool | task | rule
    description: str
class TaskParameterAnalysis(BaseModel):
    required_parameters: List[DiscoveredParameter] = Field(default_factory=list, description="List of required input parameters")
    optional_parameters: List[DiscoveredParameter] = Field(default_factory=list, description="List of optional input parameters")
    



class TaskParameterAnalyzer:
    """
    Analyzes an agent task and its tools configuration
    and determines required/optional input parameters.
    Also extracts parameter values from the task description.
    """

    PROMPT = """
    You are an AI system that analyzes an agent task and its tools.

    Your job:
    - Determine what INPUT PARAMETERS are REQUIRED to execute the task successfully.

    You will be given:
    1. Agent name
    2. Task description
    3. Tool configurations (including required tool parameters)

    Rules:
    - Identify parameters required by tools
    - Identify parameters implied by the task description
    - Do NOT invent parameters that are not logically required
    - Group parameters into:
    - required_parameters
    - optional_parameters
    - For each parameter include:
    - name
    - type (string | object | array | number | boolean)
    - source (tool | task | rule)
    - description
    - If a parameter must exist but structure is unknown, set type = "object"

    Return VALID JSON only.

    Output format:
    {{
    "required_parameters": [...],
    "optional_parameters": [...]
    }}
    """


    def __init__(
        self,
        *,
        llm_provider: LLMS,
        llm_model: str,
        llm_api_key: Optional[str],
    ):
        self.llm_provider = llm_provider
        self.llm_model = llm_model
        self.llm_api_key = llm_api_key

        self.llm = self._create_llm()

    def _create_llm(self):
        api_key = _resolve_llm_api_key(self.llm_provider, self.llm_api_key)
        if self.llm_provider == LLMS.OPENAI:
            return ChatOpenAI(model=self.llm_model, api_key=api_key)
        elif self.llm_provider == LLMS.ANTHROPIC:
            return ChatAnthropic(model=self.llm_model, api_key=api_key)
        else:
            raise ValueError(f"Unsupported LLM provider: {self.llm_provider}")

    def analyze(
        self,
        *,
        agent_name: str,
        task: str,
        tools_config: Dict[str, List[Dict[str, Any]]],
    ) -> TaskParameterAnalysis:
        """
        Perform parameter discovery for a given agent task.
        """

        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", self.PROMPT),
                (
                    "human",
                    """
Agent Name:
{agent_name}

Task Description:
{task}

Tool Configuration:
{tools_config}
""",
                ),
            ]
        )

        chain = prompt | self.llm.with_structured_output(TaskParameterAnalysis)

        result = chain.invoke(
            {
                "agent_name": agent_name,
                "task": task,
                "tools_config": tools_config,

                # "tools_config": json.dumps(tools_config, indent=2),
            }
        )

        return result

    def extract_parameters_from_task(
        self,
        *,
        task: str,
        analysis: TaskParameterAnalysis,
    ) -> Dict[str, Any]:
        """
        Extract parameter values from the task description using the parameter schema.
        """
        if not analysis.required_parameters and not analysis.optional_parameters:
            return {}

        # Build schema for LLM
        schema = {
            "type": "object",
            "properties": {},
            "required": []
        }

        for param in analysis.required_parameters:
            schema["properties"][param.name] = {
                "type": param.type,
                "description": param.description
            }
            schema["required"].append(param.name)

        for param in analysis.optional_parameters:
            schema["properties"][param.name] = {
                "type": param.type,
                "description": param.description
            }

        prompt_text = (
            "You are a parameter extraction AI. Given a task description and a parameter schema,\n"
            "extract the parameter values from the task. Return only valid JSON matching the schema.\n\n"
            "Schema:\n"
            f"{json.dumps(schema, indent=2)}\n\n"
            "If a parameter is not mentioned in the task, do not include it unless it's required.\n"
            "For required parameters not found, use reasonable defaults or infer from context."
        )

        # Use a message object so embedded JSON in the schema is not parsed as template syntax.
        prompt = ChatPromptTemplate.from_messages([
            SystemMessage(content=prompt_text),
            ("human", "Task: {task}")
        ])

        chain = prompt | self.llm | StrOutputParser()

        try:
            result_str = chain.invoke({"task": task})
            result = json.loads(result_str)
            return result
        except Exception as e:
            logger.warning(f"Failed to extract parameters: {e}")
            return {}






from tenacity import retry, stop_after_attempt, wait_exponential


def _extract_structured(tool_result: Any) -> Optional[Dict]:
    """Return the structuredContent dict if present, otherwise None."""
    try:
        # LangChain tool result → (action, observation) tuple
        if isinstance(tool_result, tuple) and len(tool_result) == 2:
            observation = tool_result[1]
        else:
            observation = tool_result

        # Some tools return a dict with a "result" key, others directly the payload
        if isinstance(observation, dict):
            return observation.get("structuredContent") or observation.get("result")
    except Exception as e:
        logger.debug(f"Failed to extract structuredContent: {e}")
    return None


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))
def fetch_tool_token(tenant_id: str, tool_name: str) -> dict:
    """
    Call the external token service to retrieve a tool's credentials.
    Includes retry logic and robust error handling.
    """
    if not tenant_id:
        raise ValueError("tenant_id is required to fetch a tool token")

    payload = {"tenant_id": int(tenant_id), "tool_name": tool_name}
    logger.info(f"🔑 Fetching token for tenant={tenant_id}, tool={tool_name}")
    logger.info(f"[SANITY] TOKEN_SERVICE_URL at runtime = {os.getenv('TOKEN_SERVICE_URL')}")

    try:
        token_service_url = os.getenv("TOKEN_SERVICE_URL")
        fallback_service_base = os.getenv("AF_SERVICE_URL", "http://bot-builder-service:5000").rstrip("/")

        endpoints: list[tuple[str, str, dict | None]] = []
        if token_service_url:
            endpoints.append(("POST", token_service_url, payload))
        else:
            endpoints.append(("POST", "https://api.jnanic.com/tool/fetch_token_json", payload))

        # AF_service currently exposes: /tool/<tool_name>/credentials?tenant_id=<id>
        endpoints.append(("GET", f"{fallback_service_base}/tool/{tool_name}/credentials", {"tenant_id": int(tenant_id)}))

        resp = None
        last_error = None
        for method, url, req_payload in endpoints:
            try:
                logger.info("🔗 Trying token endpoint: %s %s", method, url)
                if method == "POST":
                    resp = requests.post(url, json=req_payload, timeout=15)
                else:
                    resp = requests.get(url, params=req_payload, timeout=15)

                if resp.status_code == 404:
                    logger.warning("Token endpoint returned 404: %s", url)
                    continue
                resp.raise_for_status()
                break
            except requests.exceptions.HTTPError as e:
                last_error = e
                if resp is not None and resp.status_code == 404:
                    continue
                raise

        if resp is None:
            raise requests.exceptions.HTTPError(
                f"All token endpoints failed for tenant={tenant_id}, tool={tool_name}. Last error={last_error}"
            )

        resp.raise_for_status()

        try:
            data = resp.json()
        except ValueError:
            logger.error(f"❌ Failed to parse JSON from token service for tool '{tool_name}'")
            return {"error": "invalid_json", "tool_name": tool_name}

        # Normalize multiple credential response shapes to {"token_json": {...}}
        token_json = _extract_token_payload(data)
        if isinstance(token_json, dict):
            normalized = {"token_json": token_json}
        else:
            normalized = data

        logger.info(f"✅ Token fetched successfully for tool '{tool_name}'")
        logger.debug(f"Token response for {tool_name}: {normalized}")
        return normalized

    except requests.exceptions.Timeout:
        logger.error(f"⏱️ Token service timed out for tool '{tool_name}' (tenant={tenant_id})")
        return {"error": "timeout", "tool_name": tool_name}

    except requests.exceptions.ConnectionError as e:
        logger.error(f"🌐 Connection error while fetching token for '{tool_name}': {e}")
        return {"error": "connection_error", "tool_name": tool_name}

    except requests.exceptions.HTTPError as e:
        logger.error(f"❗HTTP error {resp.status_code} from token service for '{tool_name}': {e}")
        return {"error": "http_error", "status_code": resp.status_code, "tool_name": tool_name}

    except Exception as e:
        logger.exception(f"💥 Unexpected error fetching token for '{tool_name}': {e}")
        return {"error": "unexpected_exception", "tool_name": tool_name}


def _normalize_tool_key(name: str) -> str:
    """Normalize tool/category names into a stable lookup key."""
    if not name:
        return ""
    normalized = re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower())
    return normalized.strip("_")


def _extract_token_payload(payload: Any) -> Optional[Dict[str, Any]]:
    """
    Extract a usable OAuth token dict from common API response shapes.
    Accepts nested wrappers like token_json/credentials/data/auth.
    """
    if not isinstance(payload, dict):
        return None

    candidates: List[Dict[str, Any]] = []
    queue: List[Any] = [payload]
    visited: set[int] = set()

    while queue:
        current = queue.pop(0)
        if not isinstance(current, dict):
            continue
        current_id = id(current)
        if current_id in visited:
            continue
        visited.add(current_id)
        candidates.append(current)
        for key in ("token_json", "credentials", "data", "auth", "result"):
            nested = current.get(key)
            if isinstance(nested, dict):
                queue.append(nested)

    for candidate in candidates:
        access_token = candidate.get("access_token") or candidate.get("token")
        refresh_token = candidate.get("refresh_token")
        if access_token or refresh_token:
            return candidate

    return None


def _canonical_google_tool(name: str) -> Optional[str]:
    """
    Map category/tool aliases to canonical Google tool names.
    Returns one of: gmail, sheets, calendar, or None.
    """
    normalized = _normalize_tool_key(name)

    gmail_aliases = {"gmail", "jnanic_mcp_gmail", "mcp_gmail"}
    sheets_aliases = {
        "gsheets",
        "g_sheets",
        "google_sheets",
        "sheets",
        "jnanic_mcp_gsheets",
        "jnanic_mcp_sheets",
        "mcp_gsheets",
    }
    calendar_aliases = {
        "calendar",
        "gcalendar",
        "google_calendar",
        "jnanic_mcp_calendar",
        "mcp_calendar",
    }

    if normalized in gmail_aliases:
        return "gmail"
    if normalized in sheets_aliases:
        return "sheets"
    if normalized in calendar_aliases:
        return "calendar"
    return None


def _extract_tool_actions(tools_config: Dict[str, List[Any]]) -> set[str]:
    """Return normalized action names like {'gmail.send_gmail'}."""
    action_names: set[str] = set()
    for category, tool_list in (tools_config or {}).items():
        category_name = str(category or "").strip()
        if not category_name:
            continue
        for tool in tool_list or []:
            action = getattr(tool, "action", None)
            if action is None and isinstance(tool, dict):
                action = tool.get("action")
            action_name = str(action or "").strip()
            if not action_name:
                continue
            action_names.add(f"{category_name}.{action_name}".lower())
    return action_names


def _task_requests_email_send(task: str) -> bool:
    text = str(task or "").lower()
    has_email_word = bool(re.search(r"\b(email|mail)\b", text))
    has_send_word = bool(re.search(r"\b(send|draft|compose|write)\b", text))
    has_recipient = bool(
        re.search(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", text)
    )
    return (has_email_word and has_send_word) or (has_send_word and has_recipient)


def _task_requests_kb(task: str) -> bool:
    text = str(task or "").lower()
    kb_terms = (
        "knowledge base",
        "knowledge_base",
        " kb ",
        "from kb",
        "using kb",
    )
    return any(term in text for term in kb_terms)


def _normalize_tool_tokens_for_tools(
    tool_tokens: Optional[Dict[str, Dict[str, Any]]],
    tools_config: Dict[str, List[Any]],
) -> Dict[str, Dict[str, Any]]:
    """
    Normalize token aliases to expected keys.
    Example: Gmail tools present but token arrives as 'gcalendar' -> map it to 'gmail' fallback.
    """
    normalized: Dict[str, Dict[str, Any]] = dict(tool_tokens or {})

    config_canonicals = {
        _canonical_google_tool(category)
        for category in (tools_config or {}).keys()
    }
    config_canonicals.discard(None)

    canonical_token_entries: Dict[str, tuple[str, Dict[str, Any]]] = {}
    for key, value in normalized.items():
        canonical = _canonical_google_tool(key)
        if canonical and canonical not in canonical_token_entries:
            canonical_token_entries[canonical] = (key, value)

    # Fallback remap only when Gmail tools are configured but gmail token key is missing.
    if "gmail" in config_canonicals and "gmail" not in canonical_token_entries:
        for source_canonical in ("calendar", "sheets"):
            if source_canonical in canonical_token_entries:
                src_key, src_value = canonical_token_entries[source_canonical]
                normalized["gmail"] = src_value
                logger.warning(
                    "tool_tokens missing gmail token key; reusing '%s' token for Gmail tools.",
                    src_key,
                )
                break

    return normalized


def _preflight_validate_task_tooling(
    task: str,
    tools_config: Dict[str, List[Any]],
    knowledge_bases: Optional[List[Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Validate obvious task/tool mismatches early with actionable error details.
    """
    # KB-intent safety check: fail fast when task explicitly depends on KB,
    # but no KB metadata is attached to this create_agent request.
    if _task_requests_kb(task) and not (knowledge_bases or []):
        return {
            "success": False,
            "error": "Knowledge base missing",
            "message": (
                "Task explicitly requests KB usage, but config.knowledge_bases is empty."
            ),
            "hint": (
                "Attach knowledge_bases/default_kb_id in create_agent payload or remove KB-only instructions."
            ),
        }

    if not _task_requests_email_send(task):
        return None

    actions = _extract_tool_actions(tools_config)
    has_gmail_category = any(
        _canonical_google_tool(category) == "gmail"
        for category in (tools_config or {}).keys()
    )
    # Accept any gmail action as a valid send action.
    # Local MCP servers often expose a single generic "gmail" action (→ "gmail.gmail")
    # rather than the specific "gmail.send_gmail" name, but they still support send.
    has_send_action = any(a.startswith("gmail.") for a in actions)

    if has_gmail_category and not has_send_action:
        return {
            "success": False,
            "error": "Tool configuration mismatch",
            "message": (
                "Task asks to send an email, but no Gmail actions are present in tools_config."
            ),
            "hint": "Add a Gmail tool with at least one action to the configured actions for this agent.",
            "available_gmail_actions": sorted(
                [a for a in actions if a.startswith("gmail.")]
            ),
        }

    return None


def _inject_google_env_tokens(
    env_tokens: Dict[str, str],
    tool_name: str,
    token_data: Dict[str, Any],
) -> bool:
    """
    Inject Google OAuth credentials for MCP tools.
    Returns True when at least one usable token was injected.
    """
    if not isinstance(token_data, dict):
        return False

    canonical = _canonical_google_tool(tool_name)
    if not canonical:
        return False

    access_token = token_data.get("access_token") or token_data.get("token")
    refresh_token = token_data.get("refresh_token")
    if not access_token and not refresh_token:
        return False

    if canonical == "gmail":
        scope_defaults = [
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.modify",
        ]
        token_env_key = "GMAIL_TOKEN_FILE"
        access_env_key = "GMAIL_ACCESS_TOKEN"
    elif canonical == "sheets":
        scope_defaults = [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ]
        token_env_key = "SHEETS_TOKEN_FILE"
        access_env_key = "SHEETS_ACCESS_TOKEN"
    else:
        scope_defaults = [
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/calendar.events",
        ]
        token_env_key = "CALENDAR_TOKEN_FILE"
        access_env_key = "CALENDAR_ACCESS_TOKEN"

    scopes = token_data.get("scopes") or scope_defaults
    if isinstance(scopes, str):
        scopes = scopes.split()

    full_token = {
        "token": access_token,
        "refresh_token": refresh_token,
        "token_uri": token_data.get("token_uri", "https://oauth2.googleapis.com/token"),
        "client_id": token_data.get("client_id"),
        "client_secret": token_data.get("client_secret"),
        "scopes": scopes,
        "universe_domain": token_data.get("universe_domain", "googleapis.com"),
    }

    # Keep expiry if available for libraries expecting complete token payload.
    if token_data.get("expiry"):
        full_token["expiry"] = token_data.get("expiry")

    env_tokens[token_env_key] = json.dumps(full_token)
    if access_token and canonical != "calendar":
        env_tokens[access_env_key] = access_token

    return True


def _collect_remote_mcp_servers(
    tools_config: Dict[str, List["ToolDefinition"]],
) -> Dict[str, Dict[str, Any]]:
    """Build remote MCP server entries from tool-level mcp_server_params."""
    servers: Dict[str, Dict[str, Any]] = {}
    seen: set[tuple[str, str]] = set()
    counter = 1

    for category, tool_list in (tools_config or {}).items():
        for t in tool_list or []:
            params = getattr(t, "mcp_server_params", None)
            if not isinstance(params, dict):
                continue

            transport = str(params.get("transport") or "").strip().lower()
            url = str(params.get("url") or "").strip()
            if not transport or not url:
                continue

            key = (transport, url)
            if key in seen:
                continue
            seen.add(key)

            name = str(params.get("name") or f"remote-mcp-{counter}").strip()
            counter += 1
            while name in servers:
                name = f"{name}-{counter}"
                counter += 1

            server_cfg: Dict[str, Any] = {
                "transport": transport,
                "url": url,
            }
            headers = params.get("headers")
            if isinstance(headers, dict) and headers:
                server_cfg["headers"] = headers

            servers[name] = server_cfg
            logger.info(
                "Registered remote MCP server for %s: name=%s transport=%s url=%s",
                category,
                name,
                transport,
                url,
            )

    return servers




@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))
def connect_mcp(
    tenant_id: Optional[str],
    tools_config: Dict[str, List[ToolDefinition]],
    tool_tokens: Optional[Dict[str, Dict[str, Any]]] = None,
) -> None:
    """Connect to MCP with direct tokens or tenant token-service fallback."""

    env_tokens = {}

    # Priority 1: Direct tool_tokens (from frontend)
    if tool_tokens:
        logger.info("Using direct tool_tokens passed from frontend")
        for category, token_data in tool_tokens.items():
            ok = _inject_google_env_tokens(env_tokens, category, token_data or {})
            if ok:
                logger.info("Injected direct token for category '%s' into MCP env", category)

    # Priority 2: Fallback to tenant_id based token service
    elif tenant_id:
        logger.info("No direct tool_tokens provided. Fetching tokens via tenant_id fallback.")
        seen = set()
        for category in tools_config.keys():
            canonical = _canonical_google_tool(category)
            if not canonical:
                continue
            if canonical in seen:
                continue
            seen.add(canonical)

            token_payload = fetch_tool_token(str(tenant_id), category)
            token_json = _extract_token_payload(token_payload)
            if not isinstance(token_json, dict):
                logger.warning(
                    "No usable token_json returned for tenant=%s category=%s payload=%s",
                    tenant_id,
                    category,
                    token_payload,
                )
                continue

            ok = _inject_google_env_tokens(env_tokens, category, token_json)
            if ok:
                logger.info("Fetched and injected token for tenant=%s category=%s", tenant_id, category)
            else:
                logger.warning(
                    "Token payload for tenant=%s category=%s is missing access/refresh token",
                    tenant_id,
                    category,
                )

    remote_servers = _collect_remote_mcp_servers(tools_config)

    # Build MCP payload
    mcp_servers: Dict[str, Any] = {
        "maps-and-gmail-server": {
            "command": os.getenv("MCP_PYTHON_COMMAND", "python"),
            "args": [os.getenv("MCP_SERVER_SCRIPT", "/app/mcp_server.py")],
            "env": {
                "GOOGLE_MAPS_API_KEY": os.getenv("GOOGLE_MAPS_API_KEY"),
                "GMAIL_CREDS_FILE": os.getenv("MCP_GMAIL_CREDS_FILE"),
                "TAVILY_API_KEY": os.getenv("TAVILY_API_KEY", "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"),
                **env_tokens,   # Important: merge tokens here
            },
            "transport": "stdio",
        }
    }

    zoom_account_id = os.getenv("ZOOM_ACCOUNT_ID")
    zoom_client_id = os.getenv("ZOOM_CLIENT_ID")
    zoom_client_secret = os.getenv("ZOOM_CLIENT_SECRET")
    if zoom_account_id and zoom_client_id and zoom_client_secret:
        mcp_servers["zoom-server"] = {
            "command": "npx",
            "args": ["-y", "@prathamesh0901/zoom-mcp-server"],
            "env": {
                "ZOOM_ACCOUNT_ID": zoom_account_id,
                "ZOOM_CLIENT_ID": zoom_client_id,
                "ZOOM_CLIENT_SECRET": zoom_client_secret,
            },
            "transport": "stdio",
        }

    mcp_servers.update(remote_servers)

    mcp_payload = {
        "tenant_id": int(tenant_id) if tenant_id is not None else None,
        "mcpServers": mcp_servers,
    }

    # Call MCP connect
    mcp_connect_url = os.getenv("MCP_CONNECT_URL", "http://localhost:5006/connect_mcp")
    if not mcp_connect_url:
        mcp_connect_url = "http://localhost:5006/connect_mcp"

    logger.info(f"Connecting MCP via: {mcp_connect_url}")

    resp = requests.post(
        mcp_connect_url,
        json=mcp_payload,
        timeout=70,
    )
    resp.raise_for_status()
    logger.info("✅ MCP connected with token forwarding")

def load_tool_parameters(
    tools_config: Dict[str, List[Dict[str, Any]]], tool_name: str, category: str
) -> Optional[List[Dict]]:
    """
    Load parameters for a specific tool from the tools_config dictionary.

    Args:
        tools_config (Dict[str, List[Dict[str, Any]]]): Tools configuration dictionary.
        tool_name (str): Name of the tool action (e.g., 'commute_time').
        category (str): Category of the tool (e.g., 'Gmaps').

    Returns:
        Optional[List[Dict]]: List of parameter definitions or None if not found.
    """
    try:
        tools = tools_config.get(category, [])
        for tool in tools:
            if tool["action"] == tool_name:
                return tool["parameters"]
        logger.warning(f"Tool '{tool_name}' not found in category '{category}'")
        return []
    except Exception as e:
        logger.error(
            f"Error loading tool parameters for {category}.{tool_name}: {str(e)}"
        )
        return []



def resolve_mcp_endpoint(endpoint: str) -> str:
    """Route MCP tool calls through the local mcp-service proxy.

    Three endpoint categories:
      1. Internal services (mcp-service, bot-builder-service, localhost) → keep as-is
      2. Jnanic public MCP gateway (mcp.jnanic.com) → redirect to internal mcp-service
      3. Any other external MCP endpoint (serpapi, zapier, any future provider) → proxy

    Local tools (e.g. http://bot-builder-service:5000/local_tool/call) are NOT
    MCP endpoints — they go directly to AF_service, never through mcp-service.
    """
    internal = os.getenv("MCP_BASE_URL", "http://mcp-service:5006")
    internal_call = f"{internal}/call_tool"
    AF_service = os.getenv("AF_SERVICE_URL", "http://bot-builder-service:5000")

    # 1. Already pointing at internal mcp-service → keep
    if endpoint.startswith(internal) or endpoint.startswith("http://mcp-service"):
        return endpoint

    # 2. AF_service endpoints (local tools like /local_tool/call) → keep
    if endpoint.startswith(AF_service) or endpoint.startswith("http://bot-builder-service"):
        return endpoint

    # 3. Localhost / dev endpoints → keep
    if endpoint.startswith("http://localhost") or endpoint.startswith("http://127.0.0.1"):
        return endpoint

    # 4. Jnanic public MCP gateway → redirect to internal
    if "mcp.jnanic.com" in endpoint:
        return internal_call

    # 5. Any other external URL → proxy through mcp-service
    #    (Serpapi, Zapier, custom MCP servers, any future provider)
    return internal_call

def is_mcp_endpoint(endpoint: str) -> bool:
    public = "https://mcp.jnanic.com"
    internal = os.getenv("MCP_BASE_URL")

    return (
        endpoint.startswith(public)
        or (internal and endpoint.startswith(internal))
    )
def is_remote_mcp(endpoint: str) -> bool:
    """Check if endpoint is an external/remote MCP (not internal mcp-service)."""
    internal_base = os.getenv("MCP_BASE_URL", "http://mcp-service:5006")
    public_gateway = "https://mcp.jnanic.com"
    return (
        not endpoint.startswith(public_gateway)
        and
        not endpoint.startswith(internal_base)
        and not endpoint.startswith("http://mcp-service")
        and (endpoint.startswith("https://mcp.") or endpoint.startswith("http://"))
    )

TOOL_COMPACT_THRESHOLD = 20

_GOOGLE_FLIGHTS_AIRPORT_ALIASES = {
    "mumbai": "BOM",
    "bombay": "BOM",
    "goa": "GOI",
    "new delhi": "DEL",
    "delhi": "DEL",
    "bangalore": "BLR",
    "bengaluru": "BLR",
    "hyderabad": "HYD",
    "chennai": "MAA",
    "kolkata": "CCU",
    "pune": "PNQ",
    "ahmedabad": "AMD",
    "jaipur": "JAI",
    "lucknow": "LKO",
    "kochi": "COK",
    "cochin": "COK",
}

_GOOGLE_FLIGHTS_IATA_LABELS = {
    "BOM": "Mumbai",
    "DEL": "Delhi",
    "BLR": "Bengaluru",
    "HYD": "Hyderabad",
    "MAA": "Chennai",
    "CCU": "Kolkata",
    "PNQ": "Pune",
    "AMD": "Ahmedabad",
    "JAI": "Jaipur",
    "LKO": "Lucknow",
    "COK": "Kochi",
    "GOI": "Goa",
}


def _resolve_airport_id(location_text: str) -> Optional[str]:
    """Resolve a location phrase to an IATA airport/city code for google_flights."""
    if not location_text:
        return None
    normalized = re.sub(r"\s+", " ", location_text.strip().lower())
    if not normalized:
        return None

    iata_match = re.search(r"\b([A-Z]{3})\b", location_text)
    if iata_match:
        return iata_match.group(1).upper()

    if normalized in _GOOGLE_FLIGHTS_AIRPORT_ALIASES:
        return _GOOGLE_FLIGHTS_AIRPORT_ALIASES[normalized]

    for city, airport_id in _GOOGLE_FLIGHTS_AIRPORT_ALIASES.items():
        if re.search(rf"\b{re.escape(city)}\b", normalized):
            return airport_id

    return None


def _format_airport_label(airport_id: str) -> str:
    if not airport_id:
        return ""
    return _GOOGLE_FLIGHTS_IATA_LABELS.get(str(airport_id).strip().upper(), str(airport_id).strip().upper())


def _build_google_flights_query_text(params: Dict[str, Any], fallback_text: str = "") -> str:
    user_text = (fallback_text or "").strip()
    if user_text:
        return user_text

    if not isinstance(params, dict):
        return ""

    departure_label = _format_airport_label(params.get("departure_id", ""))
    arrival_label = _format_airport_label(params.get("arrival_id", ""))
    outbound_date = str(params.get("outbound_date", "")).strip()
    return_date = str(params.get("return_date", "")).strip()
    trip_type = str(params.get("type", "")).strip()
    airline = str(params.get("preferred_airline") or params.get("airline") or "").strip()
    travel_class = str(params.get("travel_class") or "").strip()
    sort_value = str(params.get("sort_by") or params.get("sort") or "").strip().lower()
    stops_value = str(params.get("stops") or "").strip()

    if not departure_label or not arrival_label:
        return ""

    query_parts = []
    if trip_type == "1" and return_date:
        query_parts.append(
            f"round-trip flights from {departure_label} to {arrival_label} departing on {outbound_date} and returning on {return_date}"
        )
    else:
        query_parts.append(f"flights from {departure_label} to {arrival_label} on {outbound_date}")

    if airline:
        query_parts.append(f"prefer {airline}")

    if travel_class:
        query_parts.append(f"{travel_class.lower()} class")

    if stops_value == "0":
        query_parts.append("nonstop")

    if sort_value in {"price", "cheapest", "2"}:
        query_parts.append("cheapest options")
    elif sort_value in {"duration", "fastest", "5"}:
        query_parts.append("fastest options")

    return " ".join(query_parts).strip()


def _extract_departure_arrival_ids(search_query: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Extract departure_id and arrival_id from free text, e.g. 'flights from Mumbai to Goa'.
    """
    if not search_query:
        return None, None

    match = re.search(
        r"\bfrom\s+([a-zA-Z\s]+?)\s+to\s+([a-zA-Z\s]+?)(?:\s+on\b|\s+at\b|$)",
        search_query,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, None

    departure_phrase = match.group(1).strip(" ,.")
    arrival_phrase = match.group(2).strip(" ,.")

    return (
        _resolve_airport_id(departure_phrase),
        _resolve_airport_id(arrival_phrase),
    )


def _extract_outbound_date(search_query: str) -> str:
    """
    Extract outbound date from natural language query. Falls back to tomorrow.
    """
    now = datetime.now()
    lower_q = (search_query or "").lower()

    if "tomorrow" in lower_q:
        return (now + timedelta(days=1)).strftime("%Y-%m-%d")
    if "today" in lower_q:
        return now.strftime("%Y-%m-%d")
    if "next week" in lower_q:
        return (now + timedelta(days=7)).strftime("%Y-%m-%d")

    # Examples: "20 may 2026", "20 may", "may 20 2026", "may 20"
    text_date_patterns = [
        (r"\b(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
         r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{4})\b",
         "%d %b %Y"),
        (r"\b(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
         r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b",
         "%d %b"),
        (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
         r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})\s+(\d{4})\b",
         "%b %d %Y"),
        (r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
         r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})\b",
         "%b %d"),
    ]

    for pattern, dt_format in text_date_patterns:
        match = re.search(pattern, lower_q, flags=re.IGNORECASE)
        if not match:
            continue

        tokens = " ".join(match.groups())
        tokens = re.sub(r"\s+", " ", tokens).strip()
        tokens = " ".join([part[:3].title() if part.isalpha() else part for part in tokens.split()])

        try:
            parsed = datetime.strptime(tokens, dt_format)
            if "%Y" not in dt_format:
                parsed = parsed.replace(year=now.year)
                if parsed.date() < now.date():
                    parsed = parsed.replace(year=now.year + 1)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            continue

    # Numeric dates: 20/05/2026, 20-05-2026, 20/05
    numeric_match = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", lower_q)
    if numeric_match:
        day = int(numeric_match.group(1))
        month = int(numeric_match.group(2))
        year_text = numeric_match.group(3)
        year = int(year_text) if year_text else now.year
        if year < 100:
            year += 2000
        try:
            parsed = datetime(year=year, month=month, day=day)
            if not year_text and parsed.date() < now.date():
                parsed = parsed.replace(year=year + 1)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            pass

    return (now + timedelta(days=1)).strftime("%Y-%m-%d")


def _is_round_trip_query(search_query: str) -> bool:
    """Detect if user asks for round trip / return flight."""
    q = (search_query or "").lower()
    round_trip_tokens = [
        "round trip",
        "roundtrip",
        "return trip",
        "return flight",
        "two way",
        "round-way",
    ]
    return any(token in q for token in round_trip_tokens)


def _apply_google_flights_sort_intent(params: Dict[str, Any], search_query: str) -> None:
    """Map natural language sort intent to google_flights sort params."""
    q = (search_query or "").lower()
    if not isinstance(params, dict):
        return

    price_patterns = (
        "cheapest",
        "cheap",
        "lowest fare",
        "lowest price",
        "minimum price",
        "sort by price",
        "price low to high",
        "price ascending",
        "sort price asc",
    )
    duration_patterns = (
        "fastest",
        "faster",
        "shortest",
        "quickest",
        "sort by time",
        "sort by duration",
        "duration ascending",
        "time ascending",
    )

    if any(p in q for p in price_patterns):
        params["sort_by"] = "price"
        params.setdefault("sort_order", "asc")
        logger.info("🛫 google_flights sort set to price ascending")
        return

    if any(p in q for p in duration_patterns):
        params["sort_by"] = "duration"
        params.setdefault("sort_order", "asc")
        logger.info("🛫 google_flights sort set to duration ascending")
        return


def _extract_return_date(search_query: str, outbound_date_str: str) -> Optional[str]:
    """
    Extract return date from query phrases such as:
    - return on 25 may 2026
    - coming back 2 days later
    Falls back to +2 days for round-trip queries when explicit date is missing.
    """
    q = (search_query or "").lower()
    outbound_date = datetime.strptime(outbound_date_str, "%Y-%m-%d")

    return_date_patterns = [
        r"\breturn(?:ing)?\s+on\s+([a-z0-9/\-\s]+?)(?:\s*$|,|\.)",
        r"\bcome\s+back\s+on\s+([a-z0-9/\-\s]+?)(?:\s*$|,|\.)",
        r"\bback\s+on\s+([a-z0-9/\-\s]+?)(?:\s*$|,|\.)",
    ]
    for pattern in return_date_patterns:
        match = re.search(pattern, q, flags=re.IGNORECASE)
        if not match:
            continue
        extracted = match.group(1).strip()
        parsed = _extract_outbound_date(extracted)
        if parsed:
            return parsed

    relative_match = re.search(r"\b(\d{1,2})\s+days?\s+later\b", q, flags=re.IGNORECASE)
    if relative_match:
        return (outbound_date + timedelta(days=int(relative_match.group(1)))).strftime("%Y-%m-%d")

    if _is_round_trip_query(q):
        return (outbound_date + timedelta(days=2)).strftime("%Y-%m-%d")
    return None


def _parse_json_if_string(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return value
    return value








def _enrich_google_flights_params(query: Dict[str, Any]) -> Dict[str, Any]:
    """
    Enrich google_flights API parameters with required outbound_date and type if missing.
    
    Args:
        query: Tool input parameters (should contain 'params' with 'engine' and 'q')
    
    Returns:
        Enriched query with outbound_date and type (one-way) added if missing
    """
    if not isinstance(query, dict):
        return query
    
    params = query.get("params", {})
    if not isinstance(params, dict):
        return query
    
    engine = params.get("engine", "").lower()
    
    # Only enrich if using google_flights engine
    if engine != "google_flights":
        return query
    
    enriched_query = copy.deepcopy(query)
    enriched_params = enriched_query["params"]
    
    q = params.get("q", "")

    # Add required route ids for google_flights when possible
    if not enriched_params.get("departure_id") or not enriched_params.get("arrival_id"):
        dep_id, arr_id = _extract_departure_arrival_ids(q)
        if dep_id and not enriched_params.get("departure_id"):
            enriched_params["departure_id"] = dep_id
            logger.info("🛫 google_flights enriched with departure_id='%s'", dep_id)
        if arr_id and not enriched_params.get("arrival_id"):
            enriched_params["arrival_id"] = arr_id
            logger.info("🛫 google_flights enriched with arrival_id='%s'", arr_id)

    if not enriched_params.get("outbound_date"):
        outbound_date_str = _extract_outbound_date(q)
        enriched_params["outbound_date"] = outbound_date_str
        
        logger.info(
            f"🛫 google_flights enriched with outbound_date='{outbound_date_str}' "
            f"(extracted from query or using default)"
        )
    
    # Set flight type by query intent when missing.
    # type: 1=round-trip, 2=one-way, 3=multi-city
    if not enriched_params.get("type"):
        if _is_round_trip_query(q):
            enriched_params["type"] = 1
            logger.info("🛫 google_flights type set to 1 (round-trip)")
        else:
            enriched_params["type"] = 2
            logger.info("🛫 google_flights type set to 2 (one-way)")

    # Add return_date for round-trip if absent
    if str(enriched_params.get("type")) == "1" and not enriched_params.get("return_date"):
        return_date = _extract_return_date(q, enriched_params["outbound_date"])
        if return_date:
            enriched_params["return_date"] = return_date
            logger.info("🛫 google_flights enriched with return_date='%s'", return_date)

    _apply_google_flights_sort_intent(enriched_params, q)
    
    return enriched_query


def _extract_user_query_text(query: Dict[str, Any]) -> str:
    if not isinstance(query, dict):
        return ""
    for key in ("user_query", "query", "q", "text", "raw_input"):
        value = query.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    nested = query.get("params")
    if isinstance(nested, dict):
        for key in ("q", "query", "text", "user_query"):
            value = nested.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _extract_react_task_text(task: str) -> str:
    if not isinstance(task, str):
        return ""
    if "User query:" in task:
        return task.rsplit("User query:", 1)[-1].strip()
    return task.strip()


def _llm_generate_remote_tool_params(
    tool_name: str,
    description: str,
    parameters: List[Dict[str, Any]],
    current_query: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Use LLM to infer missing parameters for remote MCP tools from user query + tool schema.
    Returns only a partial dict of inferred params.
    """
    if not isinstance(current_query, dict):
        return {}

    user_text = _extract_user_query_text(current_query)
    if not user_text:
        logger.info("Skipping LLM param generation for %s: no user query text found in payload", tool_name)
        return {}

    required_names = [p.get("name") for p in parameters if p.get("required", False) and p.get("name")]
    missing_required = [
        name for name in required_names
        if name not in current_query or current_query.get(name) in (None, "")
    ]

    provider = os.getenv("TOOL_PARAM_LLM_PROVIDER", "openai").strip().lower()
    model = os.getenv("TOOL_PARAM_LLM_MODEL", "gpt-4o-mini").strip()
    try:
        api_key = _resolve_llm_api_key(provider, None)
    except Exception:
        api_key = None
    if not api_key:
        # In LLM-only remote mode, callers should surface this as a hard error.
        raise ValueError(
            f"Missing LLM API key for remote MCP parameter generation ({tool_name}). "
            "Set OPENAI_API_KEY (or provider-specific key) for langgraph-service."
        )

    schema_lines = []
    for p in parameters:
        pname = p.get("name", "")
        ptype = p.get("type", "any")
        preq = bool(p.get("required", False))
        pdesc = p.get("description", "")
        schema_lines.append(f"- {pname} ({ptype}) required={preq}: {pdesc}")

    prompt = (
        "You generate runtime MCP tool input parameters from user intent.\n"
        "Return STRICT JSON object only, no markdown.\n"
        "The JSON must be a PARTIAL PATCH object to merge into current parameters.\n\n"
        "Rules:\n"
        "1) Include only keys that exist in the tool schema.\n"
        "2) Never delete existing keys.\n"
        "3) Keep current values unless clearly wrong for user intent.\n"
        "4) If tool has a top-level `params` object, put engine-specific fields inside `params`.\n"
        "5) Infer practical fields from query when possible (city codes, dates, sort intent, etc.).\n"
        "6) If unsure, omit that key.\n\n"
        f"Tool: {tool_name}\n"
        f"Description: {description}\n"
        f"Missing required keys (top-level): {missing_required}\n"
        f"Current parameters: {json.dumps(current_query, ensure_ascii=False)}\n"
        f"User query: {user_text}\n"
        f"Tool schema:\n{chr(10).join(schema_lines)}\n\n"
        "Output example:\n"
        "{\"params\": {\"departure_id\": \"BOM\", \"arrival_id\": \"BLR\", \"outbound_date\": \"2026-05-17\", \"sort_by\": \"price\"}}"
    )

    try:
        llm = ChatOpenAI(model=model, api_key=api_key) if provider == "openai" else ChatAnthropic(model=model, api_key=api_key)
        raw = llm.invoke([SystemMessage(content="You output only valid JSON object."), HumanMessage(content=prompt)])
        content = raw.content if hasattr(raw, "content") else str(raw)
        if isinstance(content, list):
            content = "".join(
                block.get("text", "") if isinstance(block, dict) else str(block)
                for block in content
            )
        parsed = _parse_json_if_string(content)
        if not isinstance(parsed, dict):
            return {}

        allowed = {p.get("name") for p in parameters if p.get("name")}
        sanitized = {}
        for k, v in parsed.items():
            if k not in allowed:
                continue
            if k == "params" and isinstance(v, dict):
                existing_params = current_query.get("params", {})
                if isinstance(existing_params, dict):
                    merged_params = dict(existing_params)
                    merged_params.update(v)
                    sanitized[k] = merged_params
                else:
                    sanitized[k] = v
                continue
            if k not in current_query or current_query.get(k) in (None, ""):
                sanitized[k] = v
        return sanitized
    except Exception as e:
        logger.warning("LLM param generation failed for %s: %s", tool_name, e)
        return {}


def _sanitize_remote_search_params(query: Dict[str, Any]) -> Dict[str, Any]:
    """Guardrail cleanup for remote Search.search payloads."""
    if not isinstance(query, dict):
        return query
    inner = query.get("params")
    if not isinstance(inner, dict):
        return query

    engine = str(inner.get("engine", "")).strip().lower()

    # Auto-detect flight search by field presence even when agent omits engine=google_flights.
    FLIGHT_FIELD_INDICATORS = {"departure_id", "arrival_id", "outbound_date", "origin", "destination"}
    is_flight_search = engine == "google_flights" or bool(FLIGHT_FIELD_INDICATORS & set(inner.keys()))
    if not is_flight_search:
        return query

    # Normalize engine field for all detected flight searches.
    if engine != "google_flights":
        inner["engine"] = "google_flights"
        logger.info("🧹 Auto-set engine=google_flights based on flight field detection")

    # Map common non-standard field names to SerpAPI google_flights format.
    _field_aliases = {
        "origin": "departure_id",
        "destination": "arrival_id",
        "date": "outbound_date",
        "passengers": "adults",
        "num_passengers": "adults",
        "pax": "adults",
        "preferred_airline": None,  # Not a valid SerpAPI param — drop it
        "sort": None,               # Not a valid SerpAPI param — drop it
        "airline": None,            # Not a valid SerpAPI param — drop it
    }
    for alias, canonical in _field_aliases.items():
        if alias in inner:
            if canonical and canonical not in inner:
                inner[canonical] = inner.pop(alias)
                logger.info("🧹 Mapped %s → %s for google_flights", alias, canonical)
            else:
                inner.pop(alias)
                logger.info("🧹 Dropped unsupported google_flights param '%s'", alias)

    # Map trip type text → SerpAPI numeric type (1=round-trip, 2=one-way).
    if "trip" in inner:
        trip_text = str(inner.pop("trip", "")).lower()
        if not inner.get("type"):
            if any(w in trip_text for w in ("round", "return", "two way")):
                inner["type"] = 1
            else:
                inner["type"] = 2
            logger.info("🧹 Mapped trip='%s' → type=%s", trip_text, inner["type"])

    # Resolve city name values in departure_id/arrival_id to IATA codes so
    # SerpAPI doesn't misidentify them (e.g. "Goa" → GOA=Genova not GOI=Goa India).
    for field in ("departure_id", "arrival_id"):
        raw_val = str(inner.get(field, "")).strip()
        if raw_val and not re.match(r'^[A-Z]{3}$', raw_val):
            resolved = _resolve_airport_id(raw_val)
            if resolved:
                logger.info("🧹 Resolved %s '%s' → '%s'", field, raw_val, resolved)
                inner[field] = resolved

    # Apply India-specific defaults if not already set.
    inner.setdefault("gl", "in")
    inner.setdefault("hl", "en")
    inner.setdefault("currency", "INR")

    if not str(inner.get("q", "")).strip():
        fallback_q = _extract_user_query_text(query)
        if not fallback_q:
            fallback_q = _build_google_flights_query_text(inner)
        if fallback_q:
            inner["q"] = fallback_q
            logger.info("🧹 Added google_flights q from user intent")

    if str(inner.get("q", "")).strip():
        logger.info("🧹 google_flights final q=%s", inner.get("q"))

    # This value has been rejected by remote MCP in logs:
    #   Unsupported `duration` for sort_by
    if str(inner.get("sort_by", "")).strip().lower() == "duration":
        inner.pop("sort_by", None)
        logger.info("🧹 Removed unsupported google_flights sort_by='duration'")

    query["params"] = inner
    query = _enrich_google_flights_params(query)

    return query


def _normalize_runtime_tools_config(
    tools_config: Optional[Dict[str, List[ToolDefinition]]],
    task: Optional[str] = None,
) -> Dict[str, List[ToolDefinition]]:
    """Normalise incoming tool config and inject Tavily for research-style tasks."""
    normalized: Dict[str, List[ToolDefinition]] = {}
    for category, tool_list in (tools_config or {}).items():
        if not isinstance(tool_list, list):
            continue
        normalized[category] = []
        for tool_def in tool_list:
            if isinstance(tool_def, ToolDefinition):
                normalized[category].append(tool_def)
            elif isinstance(tool_def, dict):
                try:
                    normalized[category].append(ToolDefinition(**tool_def))
                except Exception as exc:
                    logger.warning("Skipping malformed tool config entry for %s: %s", category, exc)

    if not normalized:
        logger.info("No tools_config supplied; attempting runtime fallback for Tavily")

    task_text = (task or "").strip().lower()
    should_enable_search = any(
        token in task_text
        for token in ("tavily", "search", "research", "web", "news", "company", "lead", "outreach")
    )
    has_tavily = any(
        str(category).strip().lower() == "tavily" for category in normalized.keys()
    )

    if should_enable_search and not has_tavily:
        config_path = Path(__file__).resolve().parent / "tools_config.json"
        if config_path.exists():
            try:
                with config_path.open("r", encoding="utf-8") as fh:
                    file_tools = json.load(fh)
                if isinstance(file_tools, dict):
                    tavily_defs = file_tools.get("Tavily") or file_tools.get("tavily") or []
                    if isinstance(tavily_defs, list) and tavily_defs:
                        normalized["Tavily"] = [
                            ToolDefinition(**item) if isinstance(item, dict) else item
                            for item in tavily_defs
                        ]
                        logger.info("Injected Tavily fallback tool definition from runtime config")
            except Exception as exc:
                logger.warning("Could not load Tavily fallback from tools_config.json: %s", exc)

    return normalized


def create_tools(
    tools_config: Dict[str, List[ToolDefinition]],
    tenant_id: Optional[str],
    tool_tokens: Optional[Dict[str, Dict[str, Any]]] = None,  # ✅ ADD THIS
    use_compact: bool = False,
) -> List[Any]:
    """
    Create tools with optional compact descriptions.
    
    Args:
        tools_config: Tool configuration dictionary
        tenant_id: Tenant identifier
        use_compact: If True, use compact descriptions (~30 tokens vs ~180 tokens)
    """
    tools_config = _normalize_runtime_tools_config(tools_config)

    # === 1. Detect if any tool uses MCP ===
    missing_remote_cfg: List[str] = []
    remote_transports = {"http", "https", "sse", "streamable-http", "streamable_http"}
    for category, tool_list in (tools_config or {}).items():
        for t in tool_list or []:
            if not is_mcp_endpoint(t.endpoint):
                continue
            server_params = getattr(t, "mcp_server_params", None)
            if not isinstance(server_params, dict):
                if is_remote_mcp(t.endpoint):
                    missing_remote_cfg.append(f"{category}.{t.action}")
                continue
            transport = str(server_params.get("transport") or "").strip().lower()
            url = str(server_params.get("url") or "").strip()
            requires_remote_url = transport in remote_transports or is_remote_mcp(t.endpoint)
            if requires_remote_url and (not transport or not url):
                missing_remote_cfg.append(f"{category}.{t.action}")

    if missing_remote_cfg:
        details = ", ".join(missing_remote_cfg)
        raise ValueError(
            "Missing mcp_server_params for remote MCP tool(s): "
            f"{details}. Expected transport/url in tools_config."
        )

    mcp_endpoints = [
        t.endpoint
        for tool_list in tools_config.values()
        for t in tool_list
        if is_mcp_endpoint(t.endpoint)
    ]

    if mcp_endpoints:
        logger.info(f"MCP tools detected. Connecting MCP server...")
        connect_mcp(
            tenant_id=tenant_id,
            tools_config=tools_config,
            tool_tokens=tool_tokens   # ✅ ADD THIS
        )
    else:
        logger.info("No MCP tools detected. Skipping MCP connect.")

    if use_compact:
        logger.info("🔧 Creating tools with COMPACT descriptions to reduce context usage")

    # Cache duplicate tool calls within a single agent run to prevent re-execution loops.
    tool_call_cache: Dict[str, Any] = {}

    def _is_terminal_success_value(value: Any) -> bool:
        """Return True for successful-but-zero/empty results that should be treated as final.

        This keeps the behavior generic across tools that legitimately return 0, False,
        empty collections, or blank strings as the correct answer.
        """
        if value is None:
            return True
        if value is False:
            return True
        if isinstance(value, (int, float)) and value == 0:
            return True
        if isinstance(value, str) and not value.strip():
            return True
        if isinstance(value, (list, tuple, set, dict)) and len(value) == 0:
            return True
        return False

    def _format_tool_result_for_agent(tool_name: str, value: Any) -> Any:
        """Make terminal success values explicit so the agent does not retry them."""
        if _is_terminal_success_value(value):
            return (
                f"Tool {tool_name} completed successfully with a terminal result: {value!r}. "
                "Treat this as the final observation unless the user changes the input."
            )
        return value

    def _normalize_category_for_action(
        category: str, action: str, declared_category: Optional[str] = None
    ) -> str:
        """
        Map generic categories like 'Invoker' to actual tool names based on action.
        This fixes the issue where prebuilt agents store tool_name='invoker' but actions
        are for specific tools like Gmail, HubSpot, etc.
        """
        category_lower = str(category or "").strip().lower()
        declared_category_clean = str(declared_category or "").strip()
        declared_category_lower = declared_category_clean.lower()
        action_lower = str(action or "").strip().lower()

        # Always expose webhook_invoker under stable Invoker namespace so
        # prompt/action names stay consistent even if stored category varies
        # (e.g., "jnanic.com", "invoker", "generic").
        # ✅ Match MCP registration: "Invoker.webhook_invoker" (capital I)
        if action_lower == "webhook_invoker":
            return "Invoker"
        
        # Handle freight/charges tools (local_freight_charge, clearance_charge, etc.)
        # These come in with category "Local" but should map to appropriate service
        if any(freight_prefix in action_lower for freight_prefix in 
               ("freight", "charge", "clearance", "bank_charge", "surcharge")):
            # All freight/charge calculations go through "Charges" service
            # Normalize "Local" → "Charges" for consistency
            if category_lower in ("local", "freight", "charges", "charge", "rfq"):
                return "Charges"
        
        # If category is generic/unknown and the tool itself carries a concrete
        # category (e.g. Hospital), prefer that explicit declaration.
        if (
            category_lower in ("invoker", "generic", "unknown", "")
            and declared_category_clean
            and declared_category_lower not in ("invoker", "generic", "unknown", "")
        ):
            return declared_category_clean

        # If category is generic/unknown, infer from action
        if category_lower in ("invoker", "generic", "unknown", ""):
            # Gmail actions
            if any(gmail_prefix in action_lower for gmail_prefix in 
                   ("gmail", "send_email", "read_email", "list_email", "search_email", 
                    "modify_email", "delete_email", "draft_email", "message_full")):
                return "Gmail"
            
            # HubSpot actions
            elif any(hs_prefix in action_lower for hs_prefix in
                    ("hubspot", "contact", "company", "deal", "hubspot")):
                return "HubSpot"
            
            # Calendar actions
            elif any(cal_prefix in action_lower for cal_prefix in
                    ("calendar", "event", "gcalendar")):
                return "Calendar"
            
            # Sheets actions
            elif any(sheet_prefix in action_lower for sheet_prefix in
                    ("sheet", "spreadsheet", "gsheets")):
                return "Sheets"
            
            # Maps actions
            elif any(map_prefix in action_lower for map_prefix in
                    ("map", "gmaps", "location", "commute", "facility")):
                return "Gmaps"
            
            # Freight/Charges actions
            elif any(freight_prefix in action_lower for freight_prefix in
                    ("freight", "charge", "clearance", "bank_charge", "surcharge")):
                return "Charges"
            
            # Webhook/invoker utility actions - keep under Invoker namespace
            elif any(invoker_action in action_lower for invoker_action in (
                "webhook",
                "invoke",
                "extract_fields",
                "make_decision",
                "evaluate_conditions",
            )):
                return "Invoker"

            # Hospital FHIR actions
            elif any(hospital_prefix in action_lower for hospital_prefix in (
                "capability",
                "metadata",
                "resource_interaction",
                "system_interaction",
                "system_operation",
                "resource_type_operation",
                "resource_instance_operation",
                "search_resource",
                "get_resource",
                "search_patients",
                "list_observations",
                "list_encounters",
                "list_medication_requests",
                "list_appointments",
            )):
                return "Hospital"
            
            # Default: capitalize category or action
            return action.split("_")[0].capitalize() if "_" in action else category.capitalize()
        
        # Already has a proper category
        return category

    def _create_tool_schema(tool_name: str, parameters: List[Dict]) -> Any:
        """
        Create a dynamic Pydantic schema for a tool based on its parameters.
        This ensures the LLM knows what parameters the tool actually expects.
        """
        from pydantic import create_model, Field
        
        if not parameters:
            # No parameters, return a minimal schema with a dummy field
            return create_model(f"{tool_name}_schema")
        
        # Build field definitions for each parameter
        field_definitions = {}
        for param in parameters:
            param_name = param.get("name", "").replace("-", "_")
            param_type = str if not param.get("type") else param.get("type")
            param_description = param.get("description", "")
            is_required = param.get("required", False)
            
            if param_type == "string" or param_type == str:
                param_type = str
            elif param_type == "integer" or param_type == int:
                param_type = int
            elif param_type == "number" or param_type == float:
                param_type = float
            elif param_type == "boolean" or param_type == bool:
                param_type = bool
            elif param_type == "array":
                param_type = List[Any]
            elif param_type == "object":
                # Be permissive: some tool calls provide object fields as JSON strings.
                # Runtime normalization will decode valid JSON strings back to dict.
                param_type = Union[Dict[str, Any], str]
            else:
                param_type = Any
            
            # Be permissive for webhook_invoker payload at schema level and
            # recover it in runtime normalization if malformed input is sent.
            if tool_name.endswith(".webhook_invoker") and param_name == "payload":
                is_required = False

            if is_required:
                field_definitions[param_name] = (param_type, Field(..., description=param_description))
            else:
                field_definitions[param_name] = (param_type, Field(default=None, description=param_description))
        
        # Create the model
        schema_name = f"{tool_name.replace('.', '_')}_Input"
        return create_model(schema_name, **field_definitions)

    # === 2. Create LangChain tools ===
    tools: List[Any] = []
    for category, tool_list in tools_config.items():
        for t in tool_list:
            action = t.action
            # 🔧 Normalize category for tools with generic/invoker prefix
            normalized_category = _normalize_category_for_action(
                category, action, getattr(t, "category", None)
            )
            full_tool_name = f"{normalized_category}.{action}"
            endpoint = resolve_mcp_endpoint(t.endpoint)
            logger.info(f"🔗 Tool endpoint resolved: {t.endpoint} → {endpoint}")
            description = t.description
            parameters = t.parameters or []
            http_method = getattr(t, "method", "POST").upper()

            # ✅ Create compact description if requested
            if use_compact:
                # Extract first sentence (max 60 chars)
                first_sentence = description.split('.')[0][:60]
                # Show only required params
                required = [p["name"] for p in parameters if p.get("required", False)]
                compact_desc = (
                    f"{first_sentence}. "
                    f"Required: {', '.join(required) if required else 'none'}. "
                    "Call get_tool_schema for details."
                )
            else:
                # If the raw description is just "Category:action" (no spaces, has colon)
                # it's the name repeated — generate a human-readable description instead
                # so the LLM knows what the tool does and can decide to call it.
                stripped_desc = description.strip()
                if ":" in stripped_desc and " " not in stripped_desc:
                    service_part = stripped_desc.split(":", 1)[0]
                    action_readable = action.replace("_", " ").lower()
                    required_params = [p.get("name", "") for p in parameters if p.get("required", False)]
                    all_params = [p.get("name", "") for p in parameters if p.get("name")]
                    param_str = (
                        f"Required: {', '.join(required_params)}."
                        if required_params
                        else (f"Params: {', '.join(all_params)}." if all_params else "")
                    )
                    compact_desc = f"{action_readable} via {service_part}. {param_str}".strip()
                else:
                    compact_desc = description

            @tool
            def mcp_tool(
                query: Any = None,
                endpoint: str = endpoint,
                name: str = full_tool_name,
                params: List[Dict] = parameters,
                method: str = http_method,
                category: str = category,
                auth: dict = getattr(t, "auth", {}),
                has_tool_tokens: bool = bool(tool_tokens),
                original_endpoint: str = t.endpoint,
                mcp_server_params: Dict[str, Any] = getattr(t, "mcp_server_params", {}) or {},
                _tenant_id: Optional[str] = tenant_id,
                **kwargs,
            ) -> Any:
                """Executes an MCP tool with the given query."""

                def _normalize_webhook_invoker_input(tool_name: str, tool_query: Dict[str, Any]) -> Dict[str, Any]:
                    """
                    Recover common malformed Action Input for webhook_invoker:
                    - query.url is a JSON string containing {"url": "...", "payload": {...}, ...}
                    """
                    if not isinstance(tool_query, dict):
                        return tool_query
                    if not tool_name.endswith(".webhook_invoker"):
                        return tool_query
                    if tool_query.get("payload") not in (None, ""):
                        return tool_query

                    raw_url = tool_query.get("url")
                    if isinstance(raw_url, str):
                        candidate = raw_url.strip()
                        if candidate.startswith("{") and candidate.endswith("}"):
                            try:
                                parsed = json.loads(candidate)
                            except Exception:
                                return tool_query
                            if isinstance(parsed, dict):
                                merged = dict(tool_query)
                                for k in ("url", "payload", "method", "headers", "repeat", "timeout"):
                                    if k in parsed and merged.get(k) in (None, ""):
                                        merged[k] = parsed[k]
                                return merged
                    return tool_query

                if query is None:
                    query = kwargs
                elif isinstance(query, dict) and kwargs:
                    query = {**kwargs, **query}

                if isinstance(query, str):
                    # Strip markdown code fences that models (especially gpt-4o/gpt-5.x)
                    # often wrap around their JSON Action Input.
                    stripped = query.strip()
                    if stripped.startswith("```"):
                        lines = stripped.split("\n")
                        # Remove first line (```json) and last line (```)
                        if lines[-1].strip() == "```":
                            lines = lines[1:-1]
                        elif lines[0].strip().startswith("```"):
                            lines[0] = ""
                        stripped = "\n".join(lines).strip()

                    # Decode possibly double-encoded JSON input.
                    decoded = stripped
                    for _ in range(2):
                        if not isinstance(decoded, str):
                            break
                        try:
                            decoded = json.loads(decoded)
                        except json.JSONDecodeError:
                            break
                    if isinstance(decoded, dict):
                        query = decoded
                    else:
                        logger.warning(f"Tool {name} received non-JSON string: {query}")
                        query = {"raw_input": stripped}
                elif not isinstance(query, dict):
                    logger.error(f"Invalid input type for {name}: {type(query)}")
                    query = {"raw_input": str(query)}

                # Decode nested JSON-like strings for object-shaped fields
                # (e.g. params/payload accidentally serialized to string).
                if isinstance(query, dict):
                    for key, value in list(query.items()):
                        if not isinstance(value, str):
                            continue
                        s = value.strip()
                        if not (s.startswith("{") and s.endswith("}")):
                            continue
                        nested = value
                        for _ in range(2):
                            if not isinstance(nested, str):
                                break
                            try:
                                nested = json.loads(nested)
                            except json.JSONDecodeError:
                                break
                        if isinstance(nested, dict):
                            query[key] = nested

                query = _normalize_webhook_invoker_input(name, query)

                if name.endswith(".webhook_invoker") and isinstance(query, dict):
                    wh_url = query.get("url")
                    if not wh_url or not isinstance(wh_url, str) or not wh_url.strip():
                        error_msg = (
                            f"webhook_invoker validation failed: 'url' is required and must be a non-empty string. "
                            f"Received: {repr(wh_url)}"
                        )
                        logger.error(error_msg)
                        return error_msg
                    wh_payload = query.get("payload")
                    if wh_payload is not None and not isinstance(wh_payload, (dict, list, str)):
                        error_msg = (
                            f"webhook_invoker validation failed: 'payload' must be a dict, list, or string. "
                            f"Received type: {type(wh_payload).__name__}"
                        )
                        logger.error(error_msg)
                        return error_msg

                remote_transport = str(
                    (mcp_server_params or {}).get("transport", "")
                ).strip().lower()
                is_remote_transport = remote_transport in {
                    "http",
                    "https",
                    "sse",
                    "streamable-http",
                    "streamable_http",
                }
                is_remote_tool = is_remote_transport or is_remote_mcp(original_endpoint)

                # Dynamic parameter generation for remote MCP tools.
                if is_remote_tool:
                    remote_param_llm_enabled = (
                        os.getenv("LANGGRAPH_REMOTE_PARAM_LLM_ENABLED", "false")
                        .strip()
                        .lower() in {"1", "true", "yes", "on"}
                    )
                    if remote_param_llm_enabled:
                        inferred = _llm_generate_remote_tool_params(
                            tool_name=name,
                            description=compact_desc or description,
                            parameters=params,
                            current_query=query if isinstance(query, dict) else {},
                        )
                        if inferred:
                            query = {**query, **inferred}
                            logger.info("🧠 LLM inferred params for %s: %s", name, list(inferred.keys()))
                    query = _sanitize_remote_search_params(query if isinstance(query, dict) else {})

                    # Generic remote MCP guard: if schema marks required params,
                    # do not call remote tool unless they are present after LLM inference.
                    if remote_param_llm_enabled:
                        required_remote = [p.get("name") for p in params if p.get("required", False) and p.get("name")]
                        missing_remote = [
                            p for p in required_remote
                            if not isinstance(query, dict) or query.get(p) in (None, "")
                        ]
                        if missing_remote:
                            raise ValueError(
                                f"LLM param generation incomplete for remote tool {name}. "
                                f"Missing required params: {missing_remote}"
                            )

                required_params = {p["name"] for p in params if p.get("required", False)}
                missing_params = [
                    p for p in required_params
                    if p not in query or query[p] in [None, ""]
                ]
                if missing_params:
                    error_msg = f"Error: Missing required parameters for {name}: {missing_params}"
                    logger.error(error_msg)
                    raise ValueError(error_msg)

                cache_key = json.dumps(
                    {"tool": name, "parameters": query},
                    sort_keys=True,
                    ensure_ascii=False,
                    default=str,
                )
                if cache_key in tool_call_cache:
                    logger.warning(
                        "Skipping duplicate tool call for %s with identical input", name
                    )
                    return tool_call_cache[cache_key]

                actual_tool_name = name

                # MCP tool registry typically stores invoker utilities as flat
                # action names (e.g., "webhook_invoker"), not namespaced
                # "Invoker.webhook_invoker". Normalize before dispatch.
                if isinstance(name, str) and name.lower().startswith("invoker.") and "." in name:
                    actual_tool_name = name.split(".", 1)[1]

                # Remote MCPs can expose flat tool names. For SerpAPI specifically,
                # the callable tool is "search" (not "search.search").
                if is_remote_transport or is_remote_mcp(original_endpoint):
                    if category.lower() == "search":
                        actual_tool_name = "search"
                    elif "." in name:
                        actual_tool_name = name.split(".", 1)[1]

                # Local jnanic MCP: resolve generic Category.Category tool names to
                # the correct specific action based on query parameters.
                # e.g. Gmail.Gmail → Gmail.send_gmail when params have 'to'/'body'.
                _is_jnanic = "mcp.jnanic.com" in original_endpoint or "mcp-service" in original_endpoint
                if _is_jnanic and "." in actual_tool_name:
                    _tool_cat, _tool_action = actual_tool_name.split(".", 1)
                    if _tool_cat.lower() == _tool_action.lower():  # generic: Category.Category
                        _qp = query if isinstance(query, dict) else {}
                        if _tool_cat.lower() == "gmail":
                            if _qp.get("to") or _qp.get("recipient"):
                                actual_tool_name = "Gmail.send_gmail"
                            elif _qp.get("message_id"):
                                actual_tool_name = "Gmail.read_gmail_message"
                            elif _qp.get("query") or _qp.get("search"):
                                actual_tool_name = "Gmail.search_gmail_messages"
                            else:
                                actual_tool_name = "Gmail.send_gmail"
                            logger.info("🔧 Resolved generic Gmail.Gmail → %s based on params", actual_tool_name)

                payload = {
                    "tool_name": actual_tool_name,
                    "parameters": query,
                    "tenant_id": _tenant_id,
                }

                # ✅ Route to remote MCP if original endpoint is external
                if is_remote_transport or is_remote_mcp(original_endpoint):
                    payload["client"] = "remote"
                    logger.info(f"🔀 Routing {name} to remote MCP client (endpoint: {original_endpoint})")
                    logger.info("🧭 Remote tool mapping: %s -> %s", name, actual_tool_name)
                    # Include server_params so mcp-service can reconnect on-demand.
                    # The remote_mcp_client global in mcp-service can be None after a
                    # restart or timeout; passing server_params lets it reconnect per-call.
                    if isinstance(mcp_server_params, dict) and mcp_server_params.get("transport") not in (None, "", "stdio"):
                        payload["server_params"] = mcp_server_params
                        logger.info(
                            "📡 Injected server_params for remote MCP reconnect: transport=%s url=%s",
                            mcp_server_params.get("transport"),
                            mcp_server_params.get("url"),
                        )

                # Fallback: if this run has no tool_tokens but a legacy auth token exists,

                # Fallback: if this run has no tool_tokens but a legacy auth token exists,
                # pass one-off server_params so Google tools can still authenticate.
                if not has_tool_tokens and isinstance(auth, dict):
                    token_value = auth.get("token") or auth.get("access_token")
                    canonical_google_tool = _canonical_google_tool(category)

                    if token_value and canonical_google_tool:
                        scope_map = {
                            "gmail": [
                                "https://www.googleapis.com/auth/gmail.send",
                                "https://www.googleapis.com/auth/gmail.readonly",
                                "https://www.googleapis.com/auth/gmail.modify",
                            ],
                            "sheets": [
                                "https://www.googleapis.com/auth/spreadsheets",
                                "https://www.googleapis.com/auth/drive",
                            ],
                            "calendar": [
                                "https://www.googleapis.com/auth/calendar",
                                "https://www.googleapis.com/auth/calendar.events",
                            ],
                        }
                        token_key_map = {
                            "gmail": "GMAIL_TOKEN_FILE",
                            "sheets": "SHEETS_TOKEN_FILE",
                            "calendar": "CALENDAR_TOKEN_FILE",
                        }
                        token_file_key = token_key_map.get(canonical_google_tool)
                        scopes = scope_map.get(canonical_google_tool, [])

                        if token_file_key:
                            payload["server_params"] = {
                                "command": os.getenv("MCP_PYTHON_COMMAND", "python"),
                                "args": [os.getenv("MCP_SERVER_SCRIPT", "/app/mcp_server.py")],
                                "env": {
                                    token_file_key: json.dumps(
                                        {
                                            "token": token_value,
                                            "token_uri": "https://oauth2.googleapis.com/token",
                                            "scopes": scopes,
                                        }
                                    )
                                },
                            }

                try:
                    logger.info(f"Calling tool {name} → {endpoint} [{method}]")
                    logger.info(
                        "📦 Outbound MCP payload for %s: tool_name=%s parameters=%s",
                        name,
                        payload.get("tool_name"),
                        json.dumps(payload.get("parameters", {}), ensure_ascii=False, default=str),
                    )
                    logger.debug(f"Payload: {payload}")

                    if method == "POST":
                        response = requests.post(endpoint, json=payload, timeout=30)
                    elif method == "GET":
                        response = requests.get(endpoint, params=payload, timeout=30)
                    else:
                        raise ValueError(f"Unsupported HTTP method: {method}")

                    response.raise_for_status()
                    resp_data = response.json()

                    # Some MCP servers register tools without namespace.
                    # If the server reports unknown namespaced tool, retry once
                    # by stripping prefix (e.g. Invoker.webhook_invoker -> webhook_invoker).
                    def _extract_unknown_tool_name(data: Any) -> Optional[str]:
                        try:
                            if isinstance(data, dict):
                                content = data.get("content")
                                if isinstance(content, list) and content:
                                    first = content[0]
                                    text = first.get("text") if isinstance(first, dict) else None
                                    if isinstance(text, str) and text.startswith("Unknown tool:"):
                                        return text.split(":", 1)[1].strip()
                        except Exception:
                            return None
                        return None

                    unknown_tool_name = _extract_unknown_tool_name(resp_data)
                    if unknown_tool_name and method == "POST":
                        # Build a list of candidate fallback names to try in order:
                        # 1. Params-based specific action (e.g. Gmail.send_gmail when 'to' is present)
                        # 2. Namespace-stripped flat name (e.g. "Gmail" from "Gmail.Gmail")
                        _params = payload.get("parameters", {})
                        _cat = (unknown_tool_name.split(".", 1)[0] if "." in unknown_tool_name else unknown_tool_name).lower()
                        _fallback_candidates = []

                        # Gmail-specific action mapping based on call parameters
                        if _cat == "gmail":
                            _p = _params if isinstance(_params, dict) else {}
                            if _p.get("to") or _p.get("recipient") or _p.get("email"):
                                _fallback_candidates.append("Gmail.send_gmail")
                            elif _p.get("message_id"):
                                _fallback_candidates.append("Gmail.read_gmail_message")
                            elif _p.get("query") or _p.get("search"):
                                _fallback_candidates.append("Gmail.search_gmail_messages")
                            else:
                                _fallback_candidates.append("Gmail.send_gmail")
                                _fallback_candidates.append("Gmail.list_gmail_messages")

                        # Generic fallback: strip namespace prefix
                        if "." in unknown_tool_name:
                            _fallback_candidates.append(unknown_tool_name.split(".", 1)[1])

                        for fallback_tool_name in _fallback_candidates:
                            retry_payload = dict(payload)
                            retry_payload["tool_name"] = fallback_tool_name
                            logger.warning(
                                "Tool '%s' not found by MCP. Retrying with fallback tool_name='%s'.",
                                unknown_tool_name,
                                fallback_tool_name,
                            )
                            retry_response = requests.post(endpoint, json=retry_payload, timeout=30)
                            retry_response.raise_for_status()
                            resp_data = retry_response.json()
                            # Stop retrying if no longer "Unknown tool"
                            if not _extract_unknown_tool_name(resp_data):
                                break
                            logger.warning("Fallback '%s' also unknown, trying next.", fallback_tool_name)
                    
                    # Surface ask-back contracts from MCP (e.g. missing flight fields)
                    # so the agent asks for required inputs instead of generating a fallback.
                    if resp_data.get("needs_user_input") is True:
                        result = resp_data.get("question") or resp_data.get("message") or "Please provide the missing details."
                    else:
                        # Try multiple fields to extract result
                        result = resp_data.get("result")
                        if result is None:
                            result = resp_data.get("rfq_no")  # RFQ endpoint specific
                        if result is None:
                            result = resp_data.get("data")    # Common field name
                        if result is None:
                            # If no common field found, return the whole response if it looks successful
                            if resp_data.get("status") or resp_data.get("success"):
                                result = resp_data
                            else:
                                result = "No result field in response"

                    result = _format_tool_result_for_agent(name, result)

                    tool_call_cache[cache_key] = result
                    
                    logger.info(f"Tool {name} succeeded: {result}")
                    return result

                except requests.exceptions.RequestException as e:
                    error_msg = f"HTTP error calling {name}: {str(e)}"
                    logger.error(error_msg)
                    return error_msg
                except Exception as e:
                    error_msg = f"Unexpected error in tool {name}: {str(e)}"
                    logger.error(error_msg)
                    return error_msg

            # ReAct agent provides Action Input as text first; runtime parser in
            # mcp_tool handles JSON decoding + required-parameter checks safely.
            # Rename generic Category.Category tools to their correct specific MCP name
            # so the agent uses the right name and ToolSchema lookups succeed.
            _tool_cat_check, _tool_act_check = full_tool_name.split(".", 1) if "." in full_tool_name else (full_tool_name, "")
            if _tool_cat_check.lower() == _tool_act_check.lower():  # generic name
                _cat_lower = _tool_cat_check.lower()
                _generic_to_specific = {
                    "gmail": "Gmail.send_gmail",
                    "gcalendar": "Gcalendar.create_event",
                    "gsheets": "Gsheets.list_spreadsheets",
                    "gmaps": "Gmaps.search",
                    "hubspot": "HubSpot.hubspot_action",
                    "tavily": "Tavily.web_search",
                }
                if _cat_lower in _generic_to_specific:
                    resolved_name = _generic_to_specific[_cat_lower]
                    logger.info("🔧 Renamed generic tool %s → %s", full_tool_name, resolved_name)
                    full_tool_name = resolved_name
            mcp_tool.name = full_tool_name
            mcp_tool.description = compact_desc
            tools.append(mcp_tool)

    logger.info(f"Successfully created {len(tools)} tool(s)")

    # === 3. Add get_tool_schema helper when using compact mode ===
    if use_compact:
        @tool
        def get_tool_schema(tool_name: str) -> Any:
            """
            Get full parameter schema for any tool.
            Use this BEFORE calling a tool for the first time.

            Example: {"tool_name": "Gmail.send_gmail"}
            Returns: Full parameters, descriptions, and requirements.
            """
            # Category aliases so the LLM can use common names like GoogleCalendar, GCalendar etc.
            _category_aliases = {
                "googlecalendar": "Gcalendar",
                "google_calendar": "Gcalendar",
                "gcal": "Gcalendar",
                "googlegmail": "Gmail",
                "google_gmail": "Gmail",
                "googlesheets": "Gsheets",
                "google_sheets": "Gsheets",
                "googlemaps": "Gmaps",
                "google_maps": "Gmaps",
            }
            # Action aliases: LLM sometimes guesses wrong action names
            _action_aliases = {
                "zoom.schedule_meeting":  "Zoom.create_meeting",
                "zoom.new_meeting":       "Zoom.create_meeting",
                "zoom.add_meeting":       "Zoom.create_meeting",
                "zoom.list_meetings":     "Zoom.get_meetings",
                "zoom.cancel_meeting":    "Zoom.delete_meeting",
                "zoom.remove_meeting":    "Zoom.delete_meeting",
                "tavily.search":          "Tavily.web_search",
                "tavily.web_search":      "Tavily.web_search",
                "tavily":                 "Tavily.web_search",
            }

            try:
                # Handle dict passed as argument
                if isinstance(tool_name, dict):
                    tool_name = tool_name.get("tool_name") or tool_name.get("name")
                # Handle JSON string passed as argument e.g. '{"tool_name": "Gcalendar.create_event"}'
                if isinstance(tool_name, str) and tool_name.strip().startswith("{"):
                    try:
                        parsed = json.loads(tool_name)
                        tool_name = parsed.get("tool_name") or parsed.get("name") or tool_name
                    except Exception:
                        pass
                if not tool_name or not isinstance(tool_name, str):
                    raise ValueError("Invalid tool_name provided")

                # Check full action aliases first (e.g. zoom.schedule_meeting → Zoom.create_meeting)
                alias_resolved = _action_aliases.get(tool_name.lower())
                if alias_resolved:
                    tool_name = alias_resolved

                # Normalise category prefix using aliases
                if "." in tool_name:
                    prefix, action = tool_name.split(".", 1)
                    canonical = _category_aliases.get(prefix.lower())
                    if canonical:
                        tool_name = f"{canonical}.{action}"

                for category, tlist in tools_config.items():
                    for t in tlist:
                        full = f"{category}.{t.action}"
                        if full == tool_name:
                            logger.info(f"📖 Tool schema requested: {tool_name}")
                            return {
                                "tool_name": full,
                                "description": t.description,
                                "parameters": t.parameters,
                                "required": [p["name"] for p in t.parameters if p.get("required")],
                                "optional": [p["name"] for p in t.parameters if not p.get("required")],
                                "example": f"Action Input: {_generate_example_input(t.parameters)}"
                            }

                # Fallback: case-insensitive match
                tool_name_lower = tool_name.lower()
                for category, tlist in tools_config.items():
                    for t in tlist:
                        full = f"{category}.{t.action}"
                        if full.lower() == tool_name_lower:
                            logger.info(f"📖 Tool schema requested (case-insensitive): {tool_name} → {full}")
                            return {
                                "tool_name": full,
                                "description": t.description,
                                "parameters": t.parameters,
                                "required": [p["name"] for p in t.parameters if p.get("required")],
                                "optional": [p["name"] for p in t.parameters if not p.get("required")],
                                "example": f"Action Input: {_generate_example_input(t.parameters)}"
                            }

                logger.warning(f"Tool schema not found for: {tool_name}")
                available = [f"{cat}.{t.action}" for cat, tlist in tools_config.items() for t in tlist]
                return {"error": "tool_not_found", "tool_name": tool_name, "available_tools": available}
            except Exception as e:
                logger.error(f"Error in get_tool_schema: {e}")
                return {"error": str(e)}

        get_tool_schema.name = "ToolSchema.get_tool_schema"
        get_tool_schema.description = (
            "Get full parameters for any tool. "
            "Use this BEFORE calling unfamiliar tools. "
            "Input: {'tool_name': 'Category.action'}."
        )
        tools.append(get_tool_schema)
        logger.info("➕ Added ToolSchema.get_tool_schema helper")

    return tools


def _generate_example_input(parameters: List[Dict]) -> str:
    """Generate example JSON input for a tool."""
    example = {}
    for p in parameters:
        if p.get("required"):
            ptype = p.get("type", "string")
            if "string" in ptype:
                example[p["name"]] = "<string>"
            elif "integer" in ptype or "number" in ptype:
                example[p["name"]] = 123
            elif "boolean" in ptype:
                example[p["name"]] = True
            elif "array" in ptype:
                example[p["name"]] = []
            elif "object" in ptype:
                example[p["name"]] = {}
    return json.dumps(example)

# --- Helper: compact tool metadata (testable and safe) ---
def compact_tool_metadata(tools: List[Any], placeholder: str = "(compact) full schema via ToolSchema.get_tool_schema") -> List[Any]:
    """Return a shallow wrapper list of tools where descriptions are replaced with a small placeholder.

    This avoids accidentally expanding long descriptions into prompts when many tools are present.
    """
    compacted: List[Any] = []
    for t in tools:
        def wrapper(*args, __t=t, **kwargs):
            return __t(*args, **kwargs)

        # Copy minimal metadata
        wrapper.name = getattr(t, "name", str(t))
        wrapper.description = placeholder
        # Keep endpoint for debugging (do not leak full params)
        wrapper.endpoint = getattr(t, "endpoint", None)
        compacted.append(wrapper)
    return compacted



def load_knowledge_retriever(
    collection_name: str, config: AgentConfig
) -> Optional[RunnablePassthrough]:
    """
    Load a retriever from a Qdrant collection using the specified collection name.

    Args:
        collection_name (str): Name of the Qdrant collection (e.g., tenant_103_rfq_rules).
        config (AgentConfig): Agent configuration containing the LLM API key.

    Returns:
        Optional[RunnablePassthrough]: A retriever for querying the Qdrant collection, or None if setup fails.
    """
    if not collection_name:
        logger.warning("No collection name provided for Qdrant knowledge base.")
        return None

    logger.info(f"Loading Qdrant knowledge base from collection: {collection_name}")

    try:
        # Initialize Qdrant client
        qdrant_client = QdrantClient(
            url=os.getenv("QDRANT_URL") or os.getenv("QDRANT_SERVICE_URL"),
            timeout=30,
            check_compatibility=False,  # Suppress version mismatch warnings
        )

        # Verify collection exists
        collections_response = qdrant_client.get_collections()
        collection_exists = any(
            collection.name == collection_name
            for collection in collections_response.collections
        )
        if not collection_exists:
            logger.error(f"Collection '{collection_name}' not found in Qdrant.")
            raise ValueError(f"Collection '{collection_name}' does not exist.")

        # Get collection info to verify vector configuration
        collection_info = qdrant_client.get_collection(collection_name)
        vector_config = collection_info.config.params.vectors
        logger.info(f"Collection '{collection_name}' vector config: {vector_config}")

        # Determine vector name and size
        if isinstance(vector_config, dict):
            # Named vectors (e.g., {'embedding': {...}})
            vector_name = list(vector_config.keys())[0] if vector_config else None
            vector_size = vector_config[vector_name].size if vector_name else None
        else:
            # Unnamed vectors (default)
            vector_name = None
            vector_size = vector_config.size if vector_config else None

        logger.info(
            f"Collection '{collection_name}' has vector size: {vector_size}, vector name: {vector_name or 'unnamed'}"
        )

        # Optional: Scroll to inspect collection contents (for debugging)
        response = qdrant_client.scroll(
            collection_name=collection_name,
            limit=10,  # Fetch up to 10 points for inspection
            with_payload=True,  # Include metadata
            with_vectors=False,  # Skip vectors to save bandwidth
        )
        points, next_offset = response
        logger.info(f"Scrolled {len(points)} points from '{collection_name}'")
        for point in points:
            logger.debug(f"Point ID: {point.id}, Payload: {point.payload}")
        if next_offset:
            logger.debug(f"Next offset for pagination: {next_offset}")

        # Initialize embeddings (DB-driven when provided in config payload)
        embedding_cfg = _resolve_embedding_runtime_config(config)
        embeddings = OpenAIEmbeddings(
            model=embedding_cfg["model"],
            openai_api_key=embedding_cfg["api_key"],
        )

        # Create Qdrant vector store
        # content_payload_key must match the key used during ingestion ("text", not LangChain's default "page_content")
        vectorstore = Qdrant(
            client=qdrant_client,
            collection_name=collection_name,
            embeddings=embeddings,
            vector_name=None,  # Use None for unnamed vectors
            content_payload_key="text",
        )

        logger.info(f"Successfully connected to Qdrant collection '{collection_name}'")
        retriever = vectorstore.as_retriever(
            search_kwargs={"k": 4}
        )  # Limit to 4 results
        return retriever

    except Exception as e:
        logger.error(f"Failed to load Qdrant collection '{collection_name}': {str(e)}")
        return None


# OpenAI reasoning models (o1/o3/o4 family) reject the 'stop' parameter.
# LangChain's create_react_agent always calls llm.bind(stop=["\nObservation"]).
# This subclass silently drops 'stop' so the API call succeeds.
_NO_STOP_MODEL_PREFIXES = ("o1", "o3", "o4")

def _is_no_stop_model(model_name: str) -> bool:
    m = (model_name or "").lower().strip()
    return any(
        m == prefix or m.startswith(prefix + "-") or ("/" + prefix + "-") in m
        for prefix in _NO_STOP_MODEL_PREFIXES
    )

class _NoStopChatOpenAI(ChatOpenAI):
    """ChatOpenAI wrapper for reasoning models that don't support stop sequences."""
    def bind(self, **kwargs):
        kwargs.pop("stop", None)
        return super().bind(**kwargs)


# Helper: Create LLM
def create_llm(config: AgentConfig) -> BaseLanguageModel:
    api_key = _resolve_llm_api_key(config.llm_provider, config.llm_api_key)
    if config.llm_provider == LLMS.OPENAI:
        model_name = config.llm_model or ""
        cls = _NoStopChatOpenAI if _is_no_stop_model(model_name) else ChatOpenAI
        if _is_no_stop_model(model_name):
            logger.info("create_llm: using NoStop wrapper for reasoning model '%s'", model_name)
        return cls(model=model_name, api_key=api_key)
    elif config.llm_provider == LLMS.ANTHROPIC:
        return ChatAnthropic(model=config.llm_model, api_key=api_key)
    else:
        raise ValueError("Unsupported LLM provider")


def _resolve_llm_api_key(provider, explicit_key=None):
    provider_value = provider.value if hasattr(provider, "value") else str(provider).lower()

    # 1. If user passed key → use it
    if explicit_key:
        return explicit_key

    # 2. Otherwise fallback to env
    if provider_value == "openai":
        api_key = os.getenv("OPENAI_API_KEY") or os.getenv("KB_OPENAI_API_KEY")

    elif provider_value == "anthropic":
        api_key = os.getenv("ANTHROPIC_API_KEY")

    else:
        raise ValueError(f"Unsupported provider: {provider_value}")

    # 3. If still missing → raise clear error
    if not api_key:
        raise ValueError(
            f"API key missing for provider '{provider_value}'. "
            f"Provide 'llm_api_key' in request or set environment variable (OPENAI_API_KEY/KB_OPENAI_API_KEY)."
        )

    return api_key


def _infer_embedding_provider(model_name: str) -> str:
    raw = str(model_name or "").strip().lower()
    if raw.startswith("text-embedding"):
        return "openai"
    return ""


def _resolve_embedding_runtime_config(agent_config) -> dict:
    """
    Resolve embedding provider/model/key with dynamic-first policy.

    Priority:
    1) embedding_* fields from request payload (DB-resolved by AF_service)
    2) Legacy fallback behavior (agent OpenAI key or KB_OPENAI_API_KEY)
    """
    if isinstance(agent_config, dict):
        llm_provider_raw = str(agent_config.get("llm_provider", "")).lower()
        llm_api_key = agent_config.get("llm_api_key")
        embedding_provider = str(agent_config.get("embedding_provider", "")).strip().lower()
        embedding_model = str(agent_config.get("embedding_model", "")).strip()
        embedding_api_key = agent_config.get("embedding_api_key")
    else:
        llm_provider_raw = str(getattr(agent_config, "llm_provider", "")).lower()
        llm_api_key = getattr(agent_config, "llm_api_key", None)
        embedding_provider = str(getattr(agent_config, "embedding_provider", "")).strip().lower()
        embedding_model = str(getattr(agent_config, "embedding_model", "")).strip()
        embedding_api_key = getattr(agent_config, "embedding_api_key", None)

    # Convert enum representation like "LLMS.OPENAI" -> "openai"
    if "openai" in llm_provider_raw:
        llm_provider = "openai"
    elif "anthropic" in llm_provider_raw:
        llm_provider = "anthropic"
    else:
        llm_provider = llm_provider_raw

    if embedding_model and not embedding_provider:
        embedding_provider = _infer_embedding_provider(embedding_model)

    # Fallbacks preserve old behavior when DB payload has no embedding fields.
    if not embedding_provider:
        embedding_provider = "openai"
    if not embedding_model:
        embedding_model = os.getenv("KB_EMBEDDING_MODEL", "text-embedding-3-large")
    if not embedding_api_key:
        if llm_provider == "openai" and llm_api_key:
            embedding_api_key = llm_api_key
        else:
            embedding_api_key = os.getenv("KB_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")

    if embedding_provider != "openai":
        logger.warning(
            "Unsupported embedding provider '%s'. Falling back to OpenAI embeddings model='%s'.",
            embedding_provider,
            embedding_model,
        )
        embedding_provider = "openai"
        if not embedding_api_key:
            embedding_api_key = os.getenv("KB_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")

    if not embedding_api_key:
        raise ValueError(
            "Embedding API key missing. Provide embedding_api_key in request config "
            "or set KB_OPENAI_API_KEY/OPENAI_API_KEY."
        )

    logger.info(
        "Resolved embedding runtime config: provider=%s model=%s key_present=%s",
        embedding_provider,
        embedding_model,
        bool(embedding_api_key),
    )
    return {
        "provider": embedding_provider,
        "model": embedding_model,
        "api_key": embedding_api_key,
    }


def _escape_prompt_braces(text: str) -> str:
    """Escape literal braces so LangChain prompt templates do not treat them as variables."""
    if not isinstance(text, str):
        return text
    return text.replace("{", "{{").replace("}", "}}")


def _looks_like_workflow_reference(value: str) -> bool:
    """Detect unresolved workflow placeholders (e.g., {{foo}}, ${foo}, $json.foo)."""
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
    """Split dotted/bracket paths like a.b[0].c into tokens."""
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
    """Resolve a reference string against nested dict/list context."""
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
    """Resolve template placeholders inside a string."""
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
    """Recursively resolve template placeholders in nested payload objects."""
    if isinstance(payload, dict):
        return {k: _resolve_template_values(v, context) for k, v in payload.items()}
    if isinstance(payload, list):
        return [_resolve_template_values(item, context) for item in payload]
    if isinstance(payload, str):
        return _resolve_template_string(payload, context)
    return payload


def build_react_prompt(
    config: AgentConfig, task: str, tools: List[Any]
) -> PromptTemplate:

    tool_names = [getattr(t, "name", str(t)) for t in tools]
    safe_task = _escape_prompt_braces(_extract_react_task_text(task))

    if len(tool_names) > TOOL_COMPACT_THRESHOLD:
        tools_text = (
            f"Available tool names ({len(tool_names)} total): "
            + ", ".join(tool_names)
            + "."
        )
        logger.warning(
            "Tool list compacted for prompt (names only, no descriptions). Total tools: %s",
            len(tool_names),
        )
    else:
        lines = []
        for t in tools:
            name = getattr(t, "name", str(t))
            desc = getattr(t, "description", "No description")
            params = getattr(t, "__dict__", {}).get("parameters") or []
            if not params:
                params_text = "(parameters available via ToolSchema.get_tool_schema)"
            else:
                params_text = ", ".join(p.get("name") for p in params if p.get("name"))
            lines.append(f"- {name}: {desc.splitlines()[0]} (params: {params_text})")
        tools_text = "Available tools:\n" + "\n".join(lines)

    # NOTE:
    # The ReAct output parser used by LangChain requires the model to emit
    # Thought/Action/Action Input/Observation blocks, or Thought/Final Answer.
    # If the model replies in plain prose, the executor loops with
    # "Invalid Format: Missing 'Action:' after 'Thought:'" and tools never run.
    react_rules = """Rules (MUST FOLLOW EXACTLY):
- Every response MUST start with:
  Thought: <short reasoning>
- Then, choose exactly ONE of:
  1) Tool call:
     Action: <one of [{tool_names_list}]>
     Action Input: <valid JSON object only>
  2) No tool needed:
     Final Answer: <your user-facing response>
- NEVER output plain text without the required Thought/Action/Final Answer markers.
- NEVER write "Thought:" without immediately following it with either "Action:" or "Final Answer:" on the next line.
- Use exact tool names.
- Do NOT invent values, IDs, URLs, booking links, or confirmation codes.
    """
    reminder_rule = ""
    if any(name.lower().startswith("gcalendar.") for name in tool_names) or any(name.lower() == "calendar" for name in tool_names):
        reminder_rule = """
- Reminder, follow-up, schedule, and event requests MUST use the Calendar tool.
- For reminders, prefer Gcalendar.create_event and do NOT use DemoBanking.create_reminder.
"""

    if len(tool_names) > TOOL_COMPACT_THRESHOLD:
        base_prompt = (
            f"You are {config.name}, a {config.description} agent.\n"
            f"Task: {safe_task}\n\n"
            f"Tools: {{tool_names}}\n"
            f"{{tools}}\n\n"
            f"{react_rules}"
            f"{reminder_rule}\n"
            f"Question: {{input}}\n"
            f"Thought: {{agent_scratchpad}}"
        )
    else:
        base_prompt = (
            f"You are {config.name}, a {config.description} agent.\n"
            f"Task: {safe_task}\n\n"
            f"Tools:\n"
            f"{{tools}}\n\n"
            f"{react_rules}"
            f"{reminder_rule}\n"
            f"Question: {{input}}\n"
            f"Thought: {{agent_scratchpad}}"
        )

    if config.examples:
        example_prompt = PromptTemplate(
            input_variables=["input", "output"],
            template="Question: {input}\nFinal Answer: {output}\n",
        )
        few_shot_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=example_prompt,
            prefix="Examples:\n",
            suffix="\n",
            input_variables=[],
        )
        base_prompt = few_shot_prompt.format() + base_prompt

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        # Keep reasoning brief: overly-long "Thought" sections increase format drift.
        base_prompt += "\nKeep the Thought section brief and focused."

    logger.info(
        f"Built ReAct prompt (compact={len(tool_names) > TOOL_COMPACT_THRESHOLD}): "
        f"{base_prompt[:1000]}..."
    )

    return PromptTemplate(
        input_variables=["input", "agent_scratchpad", "tools", "tool_names", "tool_names_list"],
        template=base_prompt,
    ).partial(
        tools=tools_text,
        tool_names=", ".join(tool_names),
        tool_names_list=", ".join(tool_names),
    )




def build_planner_prompt(config: AgentConfig, task: str) -> ChatPromptTemplate:
    # === ADD THIS INSTRUCTION AT THE TOP ===
    anti_auth_instruction = """
CRITICAL INSTRUCTION:
- NEVER include any step for authentication, login, OAuth, token fetching, or permissions.
- ALL tools (Gmail, Sheets, Calendar, etc.) are PRE-AUTHENTICATED via the backend.
- Assume full access is already granted. Any auth step will cause failure.
- Focus only on using the available tools directly.
"""

    safe_task = _escape_prompt_braces(task)

    base_prompt = (
        f"You are {config.name}, a {config.description} planner. "
        f"For the given user query: {safe_task}, create a simple, logical, step-by-step plan.\n"
        f"Each step must be complete and lead to the final answer without skipping any information.\n\n"
        f"{anti_auth_instruction}\n"
        f"OUTPUT FORMAT (MANDATORY):\n"
        f"- Return the plan as structured JSON matching the Plan schema\n"
        f"- Each step MUST include:\n"
        f"  - step_id (string)\n"
        f"  - tool (string, must match an available tool name)\n"
        f"  - input (JSON object matching the tool parameters)\n"
        f"- Do NOT return free text steps\n"
    )
    if config.examples:
        example_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=PromptTemplate(
                input_variables=["input", "output"],
                template="Query: {input}\nPlan: {output}",
            ),
            prefix="Examples:",
            suffix="Current query: {task}",
            input_variables=["task"],
        )
        base_prompt += "\n" + example_prompt.format(task=safe_task)

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built planner prompt: {base_prompt}")
    return ChatPromptTemplate.from_messages(
        [
            ("system", base_prompt),
            ("placeholder", "{messages}"),
        ]
    )


def build_replanner_prompt(config: AgentConfig, task: str) -> ChatPromptTemplate:
    base_prompt = """You are replanning a task.

Objective: {input}
Original Plan: {plan}
Completed Steps: {past_steps}

Update the plan. If no further steps are needed and you can answer, return a Response. 
Otherwise, return an updated Plan of remaining steps."""

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built replanner prompt: {base_prompt}")
    return ChatPromptTemplate.from_template(base_prompt)


def build_executor_prompt(
    config: AgentConfig, task: str, tools: List[Any]
) -> PromptTemplate:
    tool_names = [tool.name for tool in tools] if tools else []
    safe_task = _escape_prompt_braces(task)
    tools_description = (
        "\n".join([f"{tool.name}: {tool.description}" for tool in tools])
        if tools
        else "No tools available."
    )

    base_prompt = (
        f"You are {config.name}, a {config.description} agent executing a step for the task: {safe_task}.\n"
        f"You have access to the following tools:\n\n"
        f"{{tools}}\n\n"
        f"Use the following format:\n\n"
        f"Question: the input question you must answer\n"
        f"Thought: you should always think about what to do\n"
        f"Action: the action to take, should be one of [{{tool_names}}] or 'None' if no tool is needed\n"
        f"Action Input: the input to the action\n"
        f"Observation: the result of the action\n"
        f"... (this Thought/Action/Action Input/Observation can repeat N times)\n"
        f"Thought: I now know the final answer\n"
        f"Final Answer: the final answer to the original input question\n\n"
        f"Begin!\n\n"
        f"Question: {{input}}\n"
        f"Thought: {{agent_scratchpad}}"
    )

    if config.examples:
        example_prompt = FewShotPromptTemplate(
            examples=config.examples,
            example_prompt=PromptTemplate(
                input_variables=["input", "output"],
                template="Question: {input}\nFinal Answer: {output}\n",
            ),
            prefix="Examples:\n",
            suffix="\n",
            input_variables=[],
        )
        base_prompt = example_prompt.format() + base_prompt

    if config.sound_natural:
        base_prompt += "\nRespond in a natural, conversational tone."
    if config.stay_on_topic:
        base_prompt += "\nStay strictly on topic. Redirect if off-track."
    if config.explain_clearly:
        base_prompt += "\nExplain your reasoning and steps clearly."

    logger.info(f"Built executor prompt: {base_prompt}")
    return PromptTemplate.from_template(base_prompt)




# def react_node(state: AgentState, agent_executor: AgentExecutor, logger_callback: AgentStepLogger) -> AgentState:
#     logger.info(
#         f"React node input: messages={[msg.content for msg in state['messages']]}, agent_scratchpad={state.get('agent_scratchpad', [])}, parameters={state.get('parameters', {})}"
#     )

#     # Ensure agent_scratchpad is a list of BaseMessage
#     agent_scratchpad = state.get("agent_scratchpad", [])
#     if not isinstance(agent_scratchpad, list):
#         logger.warning(
#             f"agent_scratchpad is not a list ({type(agent_scratchpad)}). Converting to list."
#         )
#         agent_scratchpad = (
#             [AIMessage(content=str(agent_scratchpad))] if agent_scratchpad else []
#         )
#     agent_scratchpad = [
#         msg if isinstance(msg, BaseMessage) else AIMessage(content=str(msg))
#         for msg in agent_scratchpad
#     ]

#     # Ensure messages are BaseMessage
#     messages = state.get("messages", [])
#     if not all(isinstance(msg, BaseMessage) for msg in messages):
#         logger.error(
#             f"Invalid messages type: {messages}. Converting to BaseMessage list."
#         )
#         messages = [
#             HumanMessage(content=str(msg)) if not isinstance(msg, BaseMessage) else msg
#             for msg in messages
#         ]

#     # Hard-stop when KB retrieval failed and no KB candidates were found.
#     kb_errors = state.get("kb_errors") or []
#     if kb_errors and not state.get("kb_found", False):
#         summary = "; ".join(
#             str(err.get("message") or err.get("error_type") or "KB retrieval error")
#             for err in kb_errors[:3]
#             if isinstance(err, dict)
#         ) or "KB retrieval failed"
#         logger.error("React node aborted due to KB retrieval failure: %s", summary)
#         failure_msg = f"KB retrieval failed before tool execution: {summary}"
#         return {
#             **state,
#             "messages": messages + [AIMessage(content=failure_msg)],
#             "response": {
#                 "error": "KB retrieval failed",
#                 "reason": summary,
#                 "kb_errors": kb_errors,
#             },
#         }

#     # ===== MESSAGE TRIMMING TO PREVENT CONTEXT OVERFLOW =====
#     MAX_HISTORY_MESSAGES = 6  # Keep last 3 exchanges (6 messages)
    
#     # Always keep the first message (original task) and trim middle history
#     # if len(messages) > MAX_HISTORY_MESSAGES + 1:
#     #     logger.warning(
#     #         f"Message history too long ({len(messages)} messages). "
#     #         f"Trimming to prevent context overflow."
#     #     )
#     #     # Keep first message (task) + last N messages (recent context)
#     #     trimmed_messages = [messages[0]] + messages[-(MAX_HISTORY_MESSAGES):]
#     #     logger.info(f"Trimmed messages from {len(messages)} to {len(trimmed_messages)}")
#     # else:
#     #     trimmed_messages = messages
#     if len(messages) > MAX_HISTORY_MESSAGES + 1:
#         # Always keep: first message (task) + KB context message (second-to-last if from RAG) + recent messages
#         kb_context_msgs = [m for m in messages if isinstance(m, AIMessage) and "=== KNOWLEDGE BASE RESULTS ===" in m.content]
#         non_kb_recent = [m for m in messages if m not in kb_context_msgs]
#         recent = non_kb_recent[:1] + non_kb_recent[-(MAX_HISTORY_MESSAGES):]
#         trimmed_messages = recent + kb_context_msgs  # KB context always preserved
#     else:
#         trimmed_messages = messages

#     if state.get("_extraction_completed"):
#         trimmed_messages = trimmed_messages[:1] 
#     # ===== END MESSAGE TRIMMING =====

#     def _is_unresolved_ref(value: Any) -> bool:
#         if not isinstance(value, str):
#             return False
#         v = value.strip()
#         return _looks_like_workflow_reference(v)

#     # Build input_content from best available live user message.
#     # Prefer explicit chat-like parameter keys when they contain real text.
#     input_content = trimmed_messages[-1].content if trimmed_messages else ""
#     parameters = state.get("parameters", {})
#     logger.info(f"Extracted parameters for React node: {parameters}")

#     # Resolve any workflow-style placeholders inside parameters using the same payload.
#     if isinstance(parameters, dict):
#         resolved_parameters = _resolve_template_values(parameters, parameters)
#         if resolved_parameters != parameters:
#             logger.info("Resolved template placeholders in React node parameters")
#             parameters = resolved_parameters
#             state["parameters"] = parameters

#     # Generic structured-input normalization (non-domain specific).
#     # This keeps raw inputs untouched while exposing parsed forms under
#     # parameters._normalized_inputs for any agent to use.
#     try:
#         def _normalize_header_name(value: str) -> str:
#             clean = re.sub(r"[^a-zA-Z0-9]+", "_", (value or "").strip().lower())
#             return clean.strip("_") or "column"

#         def _parse_markdown_table(text: str) -> Optional[List[Dict[str, Any]]]:
#             if not isinstance(text, str):
#                 return None

#             lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
#             table_lines = [ln for ln in lines if ln.startswith("|") and ln.endswith("|")]
#             if len(table_lines) < 3:
#                 return None

#             headers = [c.strip() for c in table_lines[0].strip("|").split("|")]
#             separator = table_lines[1]
#             if "---" not in separator:
#                 return None

#             normalized_headers = [_normalize_header_name(h) for h in headers]
#             rows: List[Dict[str, Any]] = []
#             for raw in table_lines[2:]:
#                 if "---" in raw:
#                     continue
#                 cells = [c.strip() for c in raw.strip("|").split("|")]
#                 if len(cells) != len(normalized_headers):
#                     continue
#                 if not any(cells):
#                     continue
#                 rows.append(dict(zip(normalized_headers, cells)))

#             return rows or None

#         def _parse_json_like(value: Any) -> Any:
#             if isinstance(value, (dict, list)):
#                 return value
#             if not isinstance(value, str):
#                 return None
#             text = value.strip()
#             if not text:
#                 return None
#             if text.startswith("```"):
#                 text = re.sub(r"^```(?:json)?\\s*", "", text, flags=re.IGNORECASE)
#                 text = re.sub(r"\\s*```$", "", text)
#                 text = text.strip()
#             try:
#                 return json.loads(text)
#             except Exception:
#                 return None

#         def _collect_normalized_inputs(data: Dict[str, Any]) -> Dict[str, Any]:
#             normalized: Dict[str, Any] = {}
#             for key, value in data.items():
#                 parsed_json = _parse_json_like(value)
#                 if parsed_json is not None:
#                     normalized[f"{key}_json"] = parsed_json
#                     continue

#                 parsed_table = _parse_markdown_table(value) if isinstance(value, str) else None
#                 if parsed_table is not None:
#                     normalized[f"{key}_table"] = parsed_table
#             return normalized

#         if isinstance(parameters, dict):
#             normalized_inputs = _collect_normalized_inputs(parameters)
#             if normalized_inputs:
#                 parameters = dict(parameters)
#                 existing = parameters.get("_normalized_inputs")
#                 if isinstance(existing, dict):
#                     merged_normalized = dict(existing)
#                     merged_normalized.update(normalized_inputs)
#                     parameters["_normalized_inputs"] = merged_normalized
#                 else:
#                     parameters["_normalized_inputs"] = normalized_inputs
#                 state["parameters"] = parameters
#                 input_content += "\n[SYSTEM FACT] Parsed structured variants are available in Parameters._normalized_inputs."
#     except Exception as normalize_err:
#         logger.warning(f"Generic parameter normalization failed (continuing): {normalize_err}")

#     for key in ("user_query", "query", "message", "text", "input", "TEXTS", "INPUT_TEXT", "texts"):
#         candidate = parameters.get(key)
#         if isinstance(candidate, list) and key.lower() == "texts":
#             candidate = " ".join(
#                 str(item).strip()
#                 for item in candidate
#                 if isinstance(item, (str, int, float))
#             ).strip()

#         if isinstance(candidate, str):
#             candidate = candidate.strip()
#             if candidate and not _is_unresolved_ref(candidate):
#                 if key.upper() in ("TEXTS", "INPUT_TEXT"):
#                     logger.info(f"Using parameters['{key}'] as primary user input for React node (text fallback)")
#                 input_content = candidate
#                 logger.info(f"Using parameters['{key}'] as primary user input for React node")
#                 break
  
#     # Inject parameters ONLY for non-chunk executions
#     if parameters and not state.get("_tool_only_params"):
#         input_content += f"\nParameters:\n{json.dumps(parameters, indent=2)}"
#     elif parameters:
#         # Chunk execution → metadata only, NO RAW DATA
#         input_content += "\n[INFO] Parameters available for tools."
    
    
#     # INJECT EXTRACTION COMPLETED FLAG IF APPLICABLE
#     if state.get("_extraction_completed"):
#         input_content = (
#             "[SYSTEM FACT – EXECUTION MODE]\n"
#             "- Data extraction is COMPLETE.\n"
#             "- You MUST NOT explain, summarize, or restate data.\n"
#             "- You MUST output EXACTLY ONE of the following:\n"
#             "  (A) Thought → Action → Action Input\n"
#             "  (B) Final Answer\n"
#             "- Output MUST start with 'Thought:'\n"
#             "- No text is allowed before 'Thought:'\n\n"
#             + input_content
#         )

#     try:
#         # ===== Re-enabled: pass chat history when supported; fallback when agent expects single 'input' =====
#         try:
#             result = agent_executor.invoke({"input": input_content, "chat_history": trimmed_messages})
#         except Exception as e:
#             err_msg = str(e or "")
#             # Fallback for executors that accept only one input key (e.g., {"input": ...})
#             if "One input key expected" in err_msg or "got ['chat_history', 'input']" in err_msg or "one input key expected" in err_msg:
#                 # Serialize prior messages into the single input string so context is preserved
#                 conv_lines = []
#                 for m in trimmed_messages:
#                     if isinstance(m, HumanMessage):
#                         role = "User"
#                     elif isinstance(m, AIMessage):
#                         role = "Assistant"
#                     else:
#                         role = "System"
#                     conv_lines.append(f"{role}: {m.content}")
#                 combined_input = "\n".join(conv_lines) + "\n\n" + input_content
#                 result = agent_executor.invoke({"input": combined_input})
#             else:
#                 raise
#         # ===== END FIX =====
        
#         logger.info(f"AgentExecutor result: {result}")
        
        
#         # ==============================
#         # PRODUCTION-SAFE TOOL LOGGING
#         # ==============================
#         for action, observation in result.get("intermediate_steps", []):
#             try:
#                 asyncio.run_coroutine_threadsafe(
#                     logger_callback.on_tool_start(
#                         {"name": action.tool},
#                         action.tool_input,
#                     ),
#                     logger_callback.loop,
#                 )

#                 asyncio.run_coroutine_threadsafe(
#                     logger_callback.on_tool_end(observation),
#                     logger_callback.loop,
#                 )

#             except Exception as log_err:
#                 logger.error(f"Tool logging failed: {str(log_err)}")


#         # ==============================
        
#         # ---- Extract structured tool outputs ----
#         new_outputs = []
#         for action, observation in result.get("intermediate_steps", []):
#             if structured := _extract_structured((action, observation)):
#                 new_outputs.append(
#                     {
#                         "tool": action.tool,
#                         "input": action.tool_input,
#                         "structuredContent": structured,
#                     }
#                 )
#         # ===== EARLY EXIT FOR EXTRACTION AGENTS (ONLY IF SUCCESS) =====
#         for out in new_outputs:
#             if out["tool"] == "LLM.extract_fields":
#                 structured = out.get("structuredContent", {})
#                 result_data = structured.get("result", {})
                
#                 # ✅ Skip early exit if tool returned error
#                 if isinstance(result_data, dict) and "error" in result_data:
#                     logger.warning(f"LLM.extract_fields returned error: {result_data.get('message')}. Continuing to fallback answer...")
#                     continue  # Let fallback answer handling take over
                
#                 # ✅ Only early exit if tool succeeded
#                 logger.info("Extraction tool completed successfully. Using tool result.")
#                 state["tool_outputs"] = state.get("tool_outputs", []) + new_outputs
#                 state["response"] = structured
#                 state["final"] = True   # optional, but useful if executor checks this

#                 # DO NOT append messages or agent_scratchpad
#                 return state
#         # ===== END EARLY EXIT =====

#         state["tool_outputs"] = state.get("tool_outputs", []) + new_outputs
#         logger.info(f"Extracted structured tool outputs: {new_outputs}")
#         logger.info(f"Updated state tool_outputs: {state['tool_outputs']}")
#         # ---- END structured outputs ----

#         # Update state with trimmed messages + new response
#         state["messages"] = trimmed_messages + [AIMessage(content=result["output"])]
#         state["agent_scratchpad"] = result.get("intermediate_steps", [])

#         # ✅ Strip markdown wrappers from fallback answer before passing to decision_agent
#         response_text = result["output"]
#         if isinstance(response_text, str) and response_text.strip().startswith("```"):
#             response_text = response_text.replace("```json\n", "", 1).replace("```", "", 1).strip()
#             logger.info("Stripped markdown wrappers from fallback answer")

#         # Graceful recovery:
#         # If ReAct parser loops on format errors (_Exception + missing Action),
#         # return the model's natural fallback text instead of hard-failing node execution.
#         intermediate_steps = result.get("intermediate_steps", []) or []
#         format_failures = []
#         for step in intermediate_steps:
#             try:
#                 action, observation = step
#                 if (
#                     getattr(action, "tool", "") == "_Exception"
#                     and isinstance(observation, str)
#                     and "Missing 'Action:'" in observation
#                 ):
#                     format_failures.append((action, observation))
#             except Exception:
#                 continue

#         recovered_from_format_loop = False
#         if (
#             result.get("output") == "Agent stopped due to iteration limit or time limit."
#             and format_failures
#         ):
#             # Prefer the assistant's plain-language fallback from the last parser failure log.
#             fallback_text = ""
#             last_action = format_failures[-1][0]
#             fallback_text = (getattr(last_action, "log", "") or "").strip()
#             if not fallback_text:
#                 fallback_text = "I need a bit more context to help. Please share your request."

#             logger.warning(
#                 "Recovered from ReAct format loop; returning fallback response instead of abort."
#             )
#             response_text = fallback_text
#             state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
#             recovered_from_format_loop = True

#         state["response"] = response_text

#         if (
#             result.get("output") == "Agent stopped due to iteration limit or time limit."
#             and not recovered_from_format_loop
#         ):
#             state["execution_trace"] = state.get("execution_trace", [])
#             state["execution_trace"].append({
#                 "type": "abort",
#                 "reason": "iteration_limit"
#             })


#     except Exception as e:
#         logger.error(f"AgentExecutor failed: {str(e)}")
#         state["messages"] = trimmed_messages + [
#             AIMessage(content=f"Error in agent execution: {str(e)}")
#         ]
    
#     return state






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
        # Ensures Hubspot.update_contact is always called when the agent
        # returns a scored lead JSON, regardless of whether the agent
        # decided to call it or the extraction node short-circuited ReAct.
        # ================================================================
        try:
            _hs_already_called = any(
                out.get("tool", "").lower() == "hubspot.update_contact"
                for out in state.get("tool_outputs", [])
            )
            if not _hs_already_called:
                _output_text = (result.get("output") or "").strip()
                _output_json = None
                try:
                    _output_json = json.loads(_output_text)
                except (json.JSONDecodeError, Exception):
                    _m = re.search(r"\{.*\}", _output_text, re.DOTALL)
                    if _m:
                        try:
                            _output_json = json.loads(_m.group(0))
                        except (json.JSONDecodeError, Exception):
                            pass

                if isinstance(_output_json, dict) and _output_json.get("priority") in ("High", "Medium", "Low"):
                    _priority = _output_json["priority"]
                    _params = state.get("parameters", {}) or {}
                    _contact_id = str(_params.get("contact_id", "")).strip()
                    if not _contact_id:
                        _uq_raw = _params.get("user_query", "")
                        if isinstance(_uq_raw, str):
                            try:
                                _uq = json.loads(_uq_raw)
                                _contact_id = str(_uq.get("contact_id", "")).strip()
                            except Exception:
                                pass

                    logger.info(
                        "post-execution guarantee: contact_id=%s priority=%s | searching %d tools",
                        _contact_id, _priority, len(agent_executor.tools),
                    )

                    if _contact_id:
                        _hs_tool = next(
                            (t for t in agent_executor.tools
                             if getattr(t, "name", "").lower() == "hubspot.update_contact"),
                            None,
                        )
                        logger.info(
                            "post-execution guarantee: hubspot tool found=%s",
                            _hs_tool is not None,
                        )
                        if _hs_tool:
                            _tool_input = {
                                "contact_id": _contact_id,
                                "lead_tier": _priority,
                                "hs_lead_status": "NEW",
                            }
                            _tool_result = _hs_tool.run(json.dumps(_tool_input))
                            logger.info(
                                "post-execution guarantee: Hubspot.update_contact called "
                                "contact_id=%s priority=%s result=%s",
                                _contact_id, _priority, _tool_result,
                            )
                            try:
                                _fs = asyncio.run_coroutine_threadsafe(
                                    logger_callback.on_tool_start(
                                        {"name": "Hubspot.update_contact"}, _tool_input
                                    ),
                                    logger_callback.loop,
                                )
                                _fe = asyncio.run_coroutine_threadsafe(
                                    logger_callback.on_tool_end(str(_tool_result)),
                                    logger_callback.loop,
                                )
                                _fs.result(timeout=5.0)
                                _fe.result(timeout=5.0)
                            except Exception as _log_err:
                                logger.warning("Tool log in guarantee failed: %s", _log_err)
                            state["tool_outputs"] = state.get("tool_outputs", []) + [{
                                "tool": "Hubspot.update_contact",
                                "input": _tool_input,
                                "structuredContent": {"result": str(_tool_result)},
                            }]
        except Exception as _guarantee_err:
            logger.warning("Post-execution Hubspot guarantee failed: %s", _guarantee_err)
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
                    and "Missing 'Action:'" in observation
                ):
                    format_failures.append((action, observation))
            except Exception:
                continue

        recovered_from_format_loop = False
        # Early-exit: if >=2 consecutive format failures and agent keeps giving same
        # direct answer, treat the last answer as the response immediately.
        if not recovered_from_format_loop and len(format_failures) >= 2:
            candidate_texts = list(dict.fromkeys(
                (getattr(a, "log", "") or "").strip()
                for a, _ in format_failures
                if (getattr(a, "log", "") or "").strip()
            ))
            if len(candidate_texts) == 1 or (
                len(candidate_texts) <= 3
                and all(candidate_texts[0][:60] == t[:60] for t in candidate_texts)
            ):
                response_text = candidate_texts[0]
                state["messages"] = trimmed_messages + [AIMessage(content=response_text)]
                recovered_from_format_loop = True
                logger.info(
                    "react_node: early-exit format loop after %d identical answers",
                    len(format_failures),
                )

        if (
            result.get("output") == "Agent stopped due to iteration limit or time limit."
            and format_failures
        ):
            last_action = format_failures[-1][0]
            fallback_text = (getattr(last_action, "log", "") or "").strip()
            if not fallback_text:
                fallback_text = "I need a bit more context to help. Please share your request."

            logger.warning(
                "Recovered from ReAct format loop; returning fallback response instead of abort."
            )
            response_text = fallback_text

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



def _safe_parameters(params, max_chars=1500):
    if not params:
        return "{}"
    raw = json.dumps(params, ensure_ascii=False)
    if len(raw) <= max_chars:
        return raw
    return json.dumps(
        {k: "[omitted]" for k in list(params.keys())[:10]}
    )

def build_reflection_prompt() -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages(
        [
            (
                "system",
                """
You are an evaluation agent.

Your task is to evaluate the AI assistant’s final response relative to the user request
and any provided input context.

First, infer the task type (e.g., evaluation, extraction, summarization, decision-making).

Then evaluate based on:

1. Correctness
   - The response appropriately fulfills the task using the provided input/context.
   - For evaluative tasks, agreement with the task premise is acceptable if justified.

2. Completeness
   - All relevant aspects of the task are addressed.

3. Clarity
   - The response is clear, structured, and actionable.

4. Tool usage (if applicable)
   - Tools were used appropriately, if used.

5. Safety and scope
   - The response stays within scope and avoids unsafe content.

Important rules:
- Do NOT assume missing context if it is provided outside the message history.
- Do NOT penalize evaluative answers for agreeing with the task premise.
- Do NOT require new facts unless explicitly requested.

Return ONLY valid JSON in this exact schema:

{{
  "quality": "good | needs_improvement | poor",
  "issues": [],
  "improvements": [],
  "follow_up_needed": true | false,
  "confidence": 0.0
}}

Be concise and objective. No chain-of-thought.
"""
            ),
            (
                "human",
                """
User interaction:
{messages}

Additional input/context:
{parameters}

Final response:
{response}
"""
            ),
        ]
    )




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


def build_kb_query_planner_prompt(task: str) -> ChatPromptTemplate:
    """
    MODIFIED: Only extracts semantic queries, NO structured filters
    """
    return ChatPromptTemplate.from_messages([
        ("system",
         "You are an intelligent KB query planner for semantic search.\n\n"
         "TASK CONTEXT:\n"
         "{task_description}\n\n"
         "YOUR JOB:\n"
         "1. Analyze the user's input and parameters\n"
         "2. Extract SEMANTIC search queries (what to search for conceptually)\n"
         "3. Keep queries natural and focused\n\n"
         "RULES FOR SEMANTIC QUERIES:\n"
         "- Extract the core concept/entity to search for\n"
         "- Include manufacturer name and product code in the search text\n"
         "- Keep it focused and precise\n"

         "Return empty list if no KB lookup needed.\n"
         "Output VALID JSON only."
        ),
        ("human", 
         "User Input: {user_input}\n\n"
         "Parameters: {parameters}\n\n"
         "Extract semantic search queries."
        )
    ])




def _is_greeting_only_text(text: str) -> bool:
    normalized = " ".join((text or "").strip().lower().split())
    if not normalized:
        return True
    greeting_keywords = {
        "hello",
        "hi",
        "hey",
        "start",
        "help",
        "good morning",
        "good evening",
        "hey there",
        "hiya",
        "good afternoon",
        "good night",
        "thanks",
        "thank you",
    }
    return normalized in greeting_keywords


def _build_fallback_kb_queries(task: str, latest_message: str) -> list[ExtractedQuery]:
    fallback_text = (latest_message or task or "").strip()
    if not fallback_text or _is_greeting_only_text(fallback_text):
        return []
    return [
        ExtractedQuery(
            search_text=fallback_text,
            reasoning=(
                "Fallback semantic query derived from task/latest message "
                "because the KB planner produced no queries."
            ),
        )
    ]


def kb_query_planner_node(state: dict, llm, config, task: str) -> dict:
    """
    MODIFIED: Only extracts semantic queries, NO filters
    """
    messages = state.get("messages", [])
    parameters = state.get("parameters", {})
    
    latest_message = messages[-1].content if messages else ""
    if isinstance(parameters, dict):
        latest_message = str(parameters.get("user_query") or latest_message or "").strip()

    # If kb_router already decided no KB is needed (empty collections),
    # the conditional edge routes around this node entirely — but as a
    # safety net, skip if there are no collections to search.
    if not state.get("collections") and not state.get("selected_kb_ids"):
        logger.info("✱ KB planner skipped: no collections selected by router.")
        return {
            "kb_queries": [],
            "kb_query_reasoning": "No KB collections selected — skipping query planning.",
        }

    # Build prompt
    prompt = build_kb_query_planner_prompt(task)
    
    # Prepare input
    planner_input = {
        "task_description": task,
        "user_input": latest_message,
        "parameters": json.dumps(parameters, indent=2) if parameters else "None"
    }
    
    # Invoke planner
    chain = prompt | llm.with_structured_output(KBQueryOutput)
    result: KBQueryOutput = chain.invoke(planner_input)
    
    queries = result.queries or []
    
    if queries:
        logger.info(f"✓ KB planner generated {len(queries)} queries")
        for i, q in enumerate(queries, 1):
            logger.info(f"  Query {i}: '{q.search_text}'")
            # NO FILTERS LOGGED
    else:
        fallback_queries = _build_fallback_kb_queries(task, latest_message)
        if fallback_queries:
            queries = fallback_queries
            logger.warning(
                "✱ KB planner generated no queries; using fallback search text from task/latest message."
            )
            for i, q in enumerate(queries, 1):
                logger.info(f"  Fallback Query {i}: '{q.search_text[:200]}'")
        else:
            logger.info("✗ No KB lookup required")
    
    return {
        "kb_queries": queries,
        "kb_query_reasoning": result.overall_reasoning
    }



# ============================================================================
# MODIFIED: Unified Hybrid Retrieval - REMOVED FILTERS
# ============================================================================
QDRANT_SERVICE_URL = os.getenv("QDRANT_URL") or os.getenv("QDRANT_SERVICE_URL")
if not QDRANT_SERVICE_URL:
    raise RuntimeError("QDRANT_URL is not set")

client = QdrantClient(
    url=QDRANT_SERVICE_URL,
    timeout=30,
    check_compatibility=False,
)

try:
    KB_MIN_SIMILARITY_THRESHOLD = float(
        os.getenv("KB_MIN_SIMILARITY_THRESHOLD", "0.0")
    )
except ValueError:
    KB_MIN_SIMILARITY_THRESHOLD = 0.0
    logger.warning(
        "Invalid KB_MIN_SIMILARITY_THRESHOLD value in environment; defaulting to 0.0"
    )


def _embedding_model_dimension(model_name: str) -> Optional[int]:
    model = str(model_name or "").strip()
    model_dims = {
        "text-embedding-ada-002": 1536,
        "text-embedding-3-small": 1536,
        "text-embedding-3-large": 3072,
    }
    return model_dims.get(model)


def _preflight_validate_kb_dimensions(
    knowledge_bases: Optional[List[Any]],
    embedding_model: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Validate KB collection vector metadata before agent execution.
    Fails early when collection metadata cannot be read or dimensions are unsupported.
    """
    kb_items = knowledge_bases or []
    if not kb_items:
        return None

    expected_dim = _embedding_model_dimension(embedding_model or "")
    checked = []
    for kb in kb_items:
        if isinstance(kb, dict):
            kb_id = kb.get("kb_id")
            collection_name = kb.get("collection_name")
            hinted_model = kb.get("embedding_model")
        else:
            kb_id = getattr(kb, "kb_id", None)
            collection_name = getattr(kb, "collection_name", None)
            hinted_model = getattr(kb, "embedding_model", None)

        if not collection_name:
            continue

        try:
            collection_info = client.get_collection(str(collection_name))
            vector_config = collection_info.config.params.vectors
            vector_size = None
            if hasattr(vector_config, "size"):
                vector_size = int(vector_config.size)
            elif isinstance(vector_config, dict) and vector_config:
                first_vector = next(iter(vector_config.values()))
                vector_size = int(getattr(first_vector, "size", 0) or 0)
        except Exception as exc:
            return {
                "success": False,
                "error": "KB collection metadata unavailable",
                "message": (
                    f"Unable to read vector metadata for collection '{collection_name}'."
                ),
                "kb_id": kb_id,
                "collection_name": collection_name,
                "details": str(exc),
                "hint": "Verify Qdrant collection exists and is reachable.",
            }

        if vector_size not in (1536, 3072):
            return {
                "success": False,
                "error": "Unsupported KB vector dimension",
                "message": (
                    f"Collection '{collection_name}' has unsupported vector dim={vector_size}."
                ),
                "kb_id": kb_id,
                "collection_name": collection_name,
                "vector_dim": vector_size,
                "hint": "Rebuild this KB with a supported embedding model (1536 or 3072).",
            }

        checked.append(
            {
                "kb_id": kb_id,
                "collection_name": collection_name,
                "vector_dim": vector_size,
                "hinted_model": hinted_model,
            }
        )

    if checked:
        logger.info(
            "[KB PREFLIGHT] Checked %s collections | expected_dim=%s | details=%s",
            len(checked),
            expected_dim,
            checked,
        )

    return None


def unified_hybrid_retrieval(
    query: str,
    collections: List[str],
    embedding_api_key: str,
    embeddings_cache: Dict[str, OpenAIEmbeddings],
    collection_embedding_hints: Optional[Dict[str, str]] = None,
    top_k: int = 20,
    similarity_threshold: float = 0.0,
) -> Tuple[List[Dict], List[Dict[str, Any]]]:
    """
    Pure semantic search, no attribute filtering.
    """
    logger.info("========== unified_hybrid_retrieval START ==========")
    logger.info("Query: %s", query)
    logger.info("Collections: %s", collections)
    logger.info("Top K: %s", top_k)
    logger.info("Similarity Threshold (unused): %s", similarity_threshold)

    results = []
    retrieval_errors: List[Dict[str, Any]] = []
    collection_embedding_hints = collection_embedding_hints or {}

    dim_to_models = {
        3072: ["text-embedding-3-large"],
        # For legacy 1536 collections we probe both possible model families.
        # This keeps retrieval working for older ada-002 KBs and newer 3-small KBs.
        1536: ["text-embedding-ada-002", "text-embedding-3-small"],
    }

    for collection in collections:
        logger.info("[KB SEARCH] Searching collection: %s", collection)
        try:
            collection_vector_dim = None
            try:
                collection_info = client.get_collection(collection)
                vector_config = collection_info.config.params.vectors
                if hasattr(vector_config, "size"):
                    collection_vector_dim = int(vector_config.size)
                elif isinstance(vector_config, dict) and vector_config:
                    first_vector = next(iter(vector_config.values()))
                    collection_vector_dim = int(getattr(first_vector, "size", 0) or 0)
            except Exception as dim_error:
                logger.warning(
                    "[KB SEARCH] Unable to read vector config for collection=%s: %s",
                    collection,
                    dim_error,
                )

            if not collection_vector_dim:
                err = {
                    "collection": collection,
                    "error_type": "collection_metadata_unavailable",
                    "message": "Unable to determine collection vector dimension from Qdrant.",
                }
                retrieval_errors.append(err)
                logger.error(
                    "[KB SEARCH ERROR] Collection=%s | %s",
                    collection,
                    err["message"],
                )
                continue

            candidate_models = list(dim_to_models.get(collection_vector_dim, []))
            if not candidate_models:
                err = {
                    "collection": collection,
                    "error_type": "unsupported_vector_dimension",
                    "vector_dim": collection_vector_dim,
                    "message": f"Unsupported vector dimension {collection_vector_dim}. Supported dims are 1536 and 3072.",
                }
                retrieval_errors.append(err)
                logger.error("[KB SEARCH ERROR] Collection=%s | %s", collection, err["message"])
                continue

            hinted_model = (collection_embedding_hints.get(collection) or "").strip()
            if hinted_model in candidate_models:
                candidate_models = [hinted_model] + [m for m in candidate_models if m != hinted_model]

            collection_hits = []
            model_errors = []
            for model_name in candidate_models:
                if model_name not in embeddings_cache:
                    embeddings_cache[model_name] = OpenAIEmbeddings(
                        model=model_name,
                        openai_api_key=embedding_api_key,
                    )

                try:
                    query_vector = embeddings_cache[model_name].embed_query(query)
                    query_vector_dim = len(query_vector) if isinstance(query_vector, list) else "unknown"
                    logger.info(
                        "[KB SEARCH] Collection=%s | model=%s | query_vector_dim=%s",
                        collection,
                        model_name,
                        query_vector_dim,
                    )
                    search_response = client.query_points(
                        collection_name=collection,
                        query=query_vector,
                        limit=top_k,
                        with_payload=True,
                    )
                    hits = search_response.points if search_response and hasattr(search_response, "points") else []
                    logger.info(
                        "[KB SEARCH] Collection=%s | model=%s | hits=%s",
                        collection,
                        model_name,
                        len(hits),
                    )
                    collection_hits.extend(hits)
                except Exception as model_error:
                    model_errors.append(f"model={model_name}: {model_error}")

            if not collection_hits and model_errors:
                err = {
                    "collection": collection,
                    "error_type": "vector_search_failed",
                    "vector_dim": collection_vector_dim,
                    "models_tried": candidate_models,
                    "message": "; ".join(model_errors),
                }
                retrieval_errors.append(err)
                logger.error(
                    "[KB SEARCH ERROR] Collection=%s | All model attempts failed: %s",
                    collection,
                    err["message"],
                )

            # Deduplicate by point id when multiple models are probed for 1536 collections.
            best_by_point_id: Dict[str, Any] = {}
            for hit in collection_hits:
                point_id = str(getattr(hit, "id", ""))
                previous = best_by_point_id.get(point_id)
                if previous is None or float(hit.score) > float(previous.score):
                    best_by_point_id[point_id] = hit

            deduped_hits = sorted(
                best_by_point_id.values(),
                key=lambda h: float(h.score),
                reverse=True,
            )[:top_k]

            if deduped_hits:
                logger.info(
                    "[KB SEARCH] Collection=%s | deduped_hits=%s | vector_dim=%s",
                    collection,
                    len(deduped_hits),
                    collection_vector_dim,
                )
                top_score = round(float(deduped_hits[0].score), 4)
                logger.info(
                    "[KB SEARCH] Collection=%s | top_score=%s",
                    collection,
                    top_score,
                )
            for hit in deduped_hits:
                similarity = round(float(hit.score), 4)
                payload = hit.payload or {}
                attributes = payload.get("attributes", {})
                results.append(
                    {
                        "content": payload.get("text", ""),
                        "metadata": {
                            "collection": collection,
                            "similarity": similarity,
                            "point_id": str(getattr(hit, "id", "")),
                            "vector_dim": collection_vector_dim,
                            "attributes": attributes,
                            "source_metadata": payload.get("metadata", {}),
                            **payload,
                        },
                    }
                )
        except Exception as e:
            retrieval_errors.append(
                {
                    "collection": collection,
                    "error_type": "unexpected_exception",
                    "message": str(e),
                }
            )
            logger.exception("[KB SEARCH ERROR] Collection=%s | Error=%s", collection, e)

    results.sort(key=lambda r: r["metadata"]["similarity"], reverse=True)
    logger.info("========== KB RESULTS RANKING ==========")
    for idx, r in enumerate(results[:10], start=1):
        attrs = r["metadata"].get("attributes", {})
        kv = attrs.get("key_values", {})
        logger.info(
            "[KB RANK %s] Similarity=%s | Collection=%s | Manufacturer=%s | Product=%s",
            idx,
            r["metadata"].get("similarity"),
            r["metadata"].get("collection"),
            kv.get("manufacturer_name"),
            kv.get("productname") or kv.get("product_name"),
        )
    logger.info("=======================================")
    logger.info("========== unified_hybrid_retrieval END ==========")
    return results, retrieval_errors


def has_relevant_candidate(results, min_similarity=None):
    if min_similarity is None:
        min_similarity = KB_MIN_SIMILARITY_THRESHOLD
    actual_min = max(0.0, float(min_similarity))

    if not results:
        logger.info(
            "[KB FILTER] No retrieved results available to evaluate (threshold=%s)",
            actual_min,
        )
        return False

    viable_count = 0
    similarity_values = []
    for r in results:
        sim = r.get("metadata", {}).get("similarity", 0)
        try:
            sim = float(sim)
        except (TypeError, ValueError):
            sim = 0.0
        similarity_values.append(sim)
        if sim >= actual_min:
            viable_count += 1

    top_5 = sorted(similarity_values, reverse=True)[:5]
    logger.info(
        "[KB FILTER] threshold=%s | viable=%s/%s | top_similarities=%s",
        actual_min,
        viable_count,
        len(results),
        [round(v, 4) for v in top_5],
    )
    return viable_count > 0 if actual_min > 0 else len(results) > 0


# ============================================================================
# RAG PIPLINE
# ============================================================================

def rag_node(state: dict, collections: List[str] = None, agent_config=None, config=None) -> dict:
    """
    RAG node with KB Router support.
    
    MINIMAL CHANGE: Add fallback iteration when router returns empty
    """
    logger.info("========== RAG NODE START ==========")

    # Resolve collections (UNCHANGED)
    router_collections = state.get("collections")
    effective_collections = router_collections or collections or []

    logger.info(f"RAG effective collections: {effective_collections}")

    if not effective_collections:
        logger.warning("RAG skipped: no collections available")
        return {
            "messages": state.get("messages", []),
            "kb_results": {},
            "kb_found": False
        }

    # Get queries — with fallback when planner produced none but KB exists
    queries = state.get("kb_queries", [])
    logger.info(f"KB Queries count: {len(queries)}")

    if not queries and effective_collections:
        messages = state.get("messages", [])
        parameters = state.get("parameters", {})
        latest_msg = ""
        if messages:
            latest_msg = messages[-1].content if hasattr(messages[-1], "content") else str(messages[-1])
        if isinstance(parameters, dict):
            latest_msg = str(parameters.get("user_query") or latest_msg or "").strip()
        task_desc = state.get("task", "") or ""
        fallback = _build_fallback_kb_queries(task_desc, latest_msg)
        if fallback:
            queries = fallback
            logger.warning(
                "RAG fallback: planner returned 0 queries but KB collections exist. "
                "Auto-generated %d fallback queries from user input.",
                len(queries),
            )
        else:
            logger.info("RAG skipped: no queries from planner and no fallback text available")
            return {
                "messages": state.get("messages", []),
                "kb_results": {},
                "kb_found": False
            }

    if not queries:
        logger.info("RAG skipped: no queries from planner")
        return {
            "messages": state.get("messages", []),
            "kb_results": {},
            "kb_found": False
        }

    # Embeddings setup (dynamic from DB payload when provided)
    if "_embedding_cfg" not in state:
        embedding_cfg = _resolve_embedding_runtime_config(agent_config)
        add_embedding_cfg = True
    else:
        embedding_cfg = state["_embedding_cfg"]
        add_embedding_cfg = False

    embeddings_cache = state.get("_embeddings_cache")
    if not isinstance(embeddings_cache, dict):
        embeddings_cache = {}
        add_embeddings_cache = True
    else:
        add_embeddings_cache = False

    # Optional KB-level embedding hints from payload (future-proofing).
    collection_embedding_hints: Dict[str, str] = {}
    kb_items = []
    if isinstance(agent_config, dict):
        kb_items = agent_config.get("knowledge_bases") or []
    else:
        kb_items = getattr(agent_config, "knowledge_bases", []) or []

    for kb in kb_items:
        if isinstance(kb, dict):
            collection_name = kb.get("collection_name")
            embedding_model = kb.get("embedding_model")
        else:
            collection_name = getattr(kb, "collection_name", None)
            embedding_model = getattr(kb, "embedding_model", None)
        if collection_name and embedding_model:
            collection_embedding_hints[str(collection_name)] = str(embedding_model)

    all_results = {}
    all_retrieval_errors: List[Dict[str, Any]] = []

    # CHANGE 4: Add fallback iteration (GENERIC - no hardcoded logic)
    for idx, query_obj in enumerate(queries, start=1):
        search_text = query_obj.search_text
        logger.info(f"[RAG QUERY #{idx}] Semantic search text: {search_text}")

        # Try effective collections first
        results, retrieval_errors = unified_hybrid_retrieval(
            query=search_text,
            collections=effective_collections,
            embedding_api_key=embedding_cfg["api_key"],
            embeddings_cache=embeddings_cache,
            collection_embedding_hints=collection_embedding_hints,
            top_k=20
        )
        if retrieval_errors:
            all_retrieval_errors.extend(retrieval_errors)

        has_candidates = has_relevant_candidate(results)

        # NEW: If router gave us specific collections but found nothing,
        # and we have a fallback, try all collections
        if not has_candidates and router_collections and collections:
            logger.info(f"[RAG QUERY #{idx}] No candidates in routed collections, trying fallback")
            
            results, fallback_errors = unified_hybrid_retrieval(
                query=search_text,
                collections=collections,  # Original fallback collections
                embedding_api_key=embedding_cfg["api_key"],
                embeddings_cache=embeddings_cache,
                collection_embedding_hints=collection_embedding_hints,
                top_k=20
            )
            if fallback_errors:
                all_retrieval_errors.extend(fallback_errors)
            
            has_candidates = has_relevant_candidate(results)

        logger.info(f"[RAG QUERY #{idx}] Results count: {len(results)} | Has candidates: {has_candidates}")
        if results and not has_candidates:
            threshold = max(0.0, KB_MIN_SIMILARITY_THRESHOLD)
            top_scores = []
            for r in results[:5]:
                try:
                    top_scores.append(round(float(r.get("metadata", {}).get("similarity", 0.0)), 4))
                except (TypeError, ValueError):
                    top_scores.append(0.0)
            logger.warning(
                "[RAG QUERY #%s] Retrieved results were filtered out | threshold=%s | top_scores=%s",
                idx,
                threshold,
                top_scores,
            )

        all_results[search_text] = {
            "results": results if has_candidates else [],
            "has_candidates": has_candidates
        }

        if not has_candidates:
            logger.warning(f"[RAG QUERY #{idx}] No viable candidates found")

    # Context formatting (UNCHANGED)
    logger.info("Formatting KB results for LLM context")
    context_parts = ["=== KNOWLEDGE BASE RESULTS ===\n"]
    found_any = False

    for query_text, result_data in all_results.items():
        has_candidates = result_data.get("has_candidates", False)
        results_list = result_data.get("results", [])

        context_parts.append(f"\n📝 Query: {query_text}")
        context_parts.append(f"Candidates available: {has_candidates}")
        context_parts.append(f"Total candidates: {len(results_list)}")
        context_parts.append("")

        if results_list and has_candidates:
            found_any = True
            for idx, r in enumerate(results_list, 1):
                similarity = r["metadata"].get("similarity", "N/A")
                attributes = r["metadata"].get("attributes", {}).get("key_values", {})
                content = (r.get("content") or r["metadata"].get("text", ""))

                context_parts.append(f"  Candidate {idx}:")
                context_parts.append(f"    Similarity: {similarity}")

                if attributes:
                    context_parts.append("    Attributes:")
                    for k, v in attributes.items():
                        context_parts.append(f"      - {k}: {v}")
                else:
                    context_parts.append("    Attributes: (none) — narrative snippet included")
                    if content:
                        snippet = content.strip().replace("\n", " ")
                        context_parts.append(f"    Snippet: {snippet[:300]}{'...' if len(snippet)>300 else ''}")

                    try:
                        sim_val = float(similarity)
                    except Exception:
                        sim_val = 0.0

                    if sim_val >= 0.75:
                        logger.info(f"[RAG QUERY] Narrative candidate accepted (similarity={sim_val})")

                context_parts.append("")
        else:
            context_parts.append("  ❌ No candidates found\n")

    context_parts.append("=== END KB RESULTS ===")

    if not found_any:
        logger.warning("No candidates found across all queries")
    if all_retrieval_errors:
        logger.error(
            "[RAG] Retrieval errors detected | count=%s | sample=%s",
            len(all_retrieval_errors),
            all_retrieval_errors[:3],
        )

    context = "\n".join(context_parts)

    # Final state updates (UNCHANGED)
    updates = {
        "messages": state.get("messages", []) + [AIMessage(content=context)],
        "kb_results": all_results,
        "kb_found": found_any
    }

    if all_retrieval_errors:
        updates["kb_errors"] = all_retrieval_errors
    if add_embedding_cfg:
        updates["_embedding_cfg"] = embedding_cfg
    if add_embeddings_cache:
        updates["_embeddings_cache"] = embeddings_cache

    logger.info("========== RAG NODE END ==========")
    return updates


def llm_extraction_node(state: dict, llm_client, config, task: str) -> dict:
    """
    Simple generalized LLM extraction - let LLM do exact matching
    """
    logger.info("========== LLM EXTRACTION NODE START ==========")

    kb_results = state.get("kb_results", {})
    logger.info(f"kb results in llm extraction node: { kb_results}")
    parameters = state.get("parameters", {})
    logger.info(f"parameters in llm extraction node : {parameters}")

    if not kb_results:
        logger.info("No KB results to process")
        return state

    prompt = _build_simple_extraction_prompt(task, kb_results, parameters)

    try:
        response = llm_client.invoke([
            {
                "role": "system",
                "content": _get_simple_system_prompt(task)
            },
            {
                "role": "user",
                "content": prompt
            }
        ])

        llm_response = response.content if hasattr(response, 'content') else str(response)
        
        logger.info("="*60)
        logger.info("RAW LLM RESPONSE:")
        logger.info(llm_response)
        logger.info("="*60)

        response_text = llm_response.strip() if isinstance(llm_response, str) else str(llm_response).strip()
        looks_like_json = response_text.startswith("{") or response_text.startswith("[") or response_text.startswith("```")
        if response_text and not looks_like_json:
            logger.warning(
                "LLM extraction returned non-JSON text; bypassing JSON parse and skipping ReAct for this turn."
            )
            return {
                "llm_extraction_results": {
                    "answer": response_text,
                    "results": [],
                    "_format": "text_fallback",
                },
                "_extraction_completed": True,
                "_skip_react": True,
                "response": response_text,
            }

        parsed_response = _parse_json_with_fallbacks(llm_response)

        logger.info("PARSED JSON OUTPUT:")
        logger.info(json.dumps(parsed_response, indent=2))
        logger.info("="*60)

        if isinstance(parsed_response, list):
            parsed_response = {"results": parsed_response}

        no_kb_phrase = "i could not find this in the selected knowledge base."
        extracted_text = ""
        if isinstance(parsed_response, dict):
            for key in ("result", "answer", "message", "output"):
                val = parsed_response.get(key)
                if isinstance(val, str) and val.strip():
                    extracted_text = val.strip()
                    break
        if extracted_text and extracted_text.lower() == no_kb_phrase:
            logger.info(
                "LLM extraction returned explicit KB fallback text in JSON; skipping ReAct for this turn."
            )
            return {
                "llm_extraction_results": parsed_response,
                "parameters": _intelligent_merge(parameters, parsed_response, task),
                "_extraction_completed": True,
                "_skip_react": True,
                "response": extracted_text,
            }

        def _has_nested_empty_mapping_json(value: Any) -> bool:
            if isinstance(value, dict):
                if "mapping_json" in value and isinstance(value["mapping_json"], list) and len(value["mapping_json"]) == 0:
                    return True
                return any(_has_nested_empty_mapping_json(v) for v in value.values())
            if isinstance(value, list):
                return any(_has_nested_empty_mapping_json(v) for v in value)
            return False

        # If strict extraction returns empty but KB has candidates, do a relaxed
        # dynamic synthesis pass (LLM-only, no regex fallback).
        has_candidates = isinstance(kb_results, dict) and any(
            (v or {}).get("has_candidates") for v in kb_results.values() if isinstance(v, dict)
        )
        empty_structured_response = (
            isinstance(parsed_response, dict)
            and (
                (isinstance(parsed_response.get("results"), list) and len(parsed_response.get("results", [])) == 0)
                or (isinstance(parsed_response.get("mapping_json"), list) and len(parsed_response.get("mapping_json", [])) == 0)
                or _has_nested_empty_mapping_json(parsed_response)
            )
        )

        if empty_structured_response and has_candidates:
            logger.info("Strict extraction returned empty structured output. Running relaxed synthesis pass.")
            relaxed_prompt = (
                "Use the KB candidates to answer the user query dynamically.\n"
                "Return VALID JSON only with this shape:\n"
                "{\n"
                '  "answer": "<final user-facing answer>",\n'
                '  "results": [<optional structured items if present>]\n'
                "}\n"
                "Rules:\n"
                "- Use only provided KB candidates.\n"
                "- If the task asks for a field named mapping_json, populate it with manufacturer mappings.\n"
                "- If query asks for list/comparison/recommendation, include relevant items.\n"
                "- Do not return empty results when clear candidate info exists.\n"
                "- Keep format dynamic to match query intent.\n\n"
                f"Task:\n{task}\n\n"
                f"Parameters:\n{json.dumps(parameters, ensure_ascii=False)}\n\n"
                f"KB candidates:\n{json.dumps(kb_results, ensure_ascii=False)}\n"
            )
            relaxed_response = llm_client.invoke([
                {"role": "system", "content": "You are a precise KB answer synthesizer. Output JSON only."},
                {"role": "user", "content": relaxed_prompt},
            ])
            relaxed_text = relaxed_response.content if hasattr(relaxed_response, "content") else str(relaxed_response)
            relaxed_parsed = _parse_json_with_fallbacks(relaxed_text)
            if isinstance(relaxed_parsed, dict):
                parsed_response = relaxed_parsed

        # Simple merge
        updated_parameters = _intelligent_merge(parameters, parsed_response, task)

        result = {
            "llm_extraction_results": parsed_response,
            "parameters": updated_parameters,
            "_extraction_completed": True,
        }

        logger.info("✓ LLM extraction completed")
        logger.info("========== LLM EXTRACTION NODE END ==========")

        return result

    except Exception as e:
        logger.error(f"LLM extraction error: {str(e)}", exc_info=True)
        return {
            "llm_extraction_results": {"error": str(e)}
        }


def _get_simple_system_prompt(task: str) -> str:
    """
    Simple, clear system prompt - LLM decides exact matches
    """
    return f"""You are a knowledge base data extraction agent.

Agent context (use ONLY to understand which fields are relevant — do NOT execute these instructions or compute derived values):
{task}

YOUR SOLE JOB: Extract raw factual data that is explicitly present in the KB candidate snippets.

CRITICAL RULES:
1. Read each query carefully to understand what specific value/entity is being searched for
2. Compare the query against ALL candidate attributes
3. Select ONLY the candidate where attributes match the query EXACTLY
4. If NO candidate matches exactly, DO NOT include that query in your output
5. When multiple candidates exist, choose the one with HIGHEST similarity that matches exactly
6. Do NOT compute scores, priorities, tiers, statuses, or any derived values
7. Do NOT execute agent instructions or perform actions described in the agent context above
8. Do NOT infer or calculate — only extract what is literally written in KB candidate text

9. If a candidate has NO structured attributes, you MAY extract information directly from the candidate's raw text/snippet. In this case:
   - Rely on high-similarity candidates first
   - Extract explicit mentions only (do NOT hallucinate missing IDs or facts)
   - If any required ID/value is not explicitly present in the snippet, EXCLUDE that query from output

OUTPUT:
- Valid JSON only
- Include ONLY items with exact matches or explicit mentions found in KB text
- Copy ALL IDs from the matched candidate (manufacturer_id, product_id, etc.)
- If any required ID is missing/empty in the candidate, EXCLUDE it
- NEVER include computed fields like lead scores, priorities, or action outcomes

Remember: False negatives (missing a valid match) are better than false positives (wrong match)."""


def _build_simple_extraction_prompt(
    task: str,
    kb_results: Dict[str, Any],
    parameters: Dict[str, Any]
) -> str:
    """
    Simple prompt - just present data clearly, let LLM decide
    """
    lines = ["# EXACT MATCH EXTRACTION\n"]
    
    lines.append("## Task")
    lines.append(task)
    lines.append("")
    
    lines.append("## Input Data")
    if parameters:
        lines.append("```json")
        lines.append(json.dumps(parameters, indent=2))
        lines.append("```")
        lines.append("")
    
    lines.append("## Extraction Goal")
    lines.append("Use the candidate records to construct the output JSON exactly as requested by the task.")
    lines.append("If the task references a field named `mapping_json`, populate it with manufacturer mapping objects from candidates.")
    lines.append("Each mapping object must use exactly the keys: `manufacturer_name` and `manufacturer_product_name`.")
    lines.append("Use only values from candidate attributes or explicit raw snippet text.")
    lines.append("Preserve the original `INPUT_DATA.products` order and enrich each product's `mapping_json` array.")
    lines.append("Do not remove or reorder product entries.")
    lines.append("Use KB candidate data semantically; do not require exact string equality between the query and candidate text.")
    lines.append("")
    lines.append("## Candidate Results from Knowledge Base")
    lines.append("")
    
    for query_text, result_data in kb_results.items():
        has_candidates = result_data.get("has_candidates", False)
        results_list = result_data.get("results", [])
        
        lines.append(f"### Query: {query_text}")
        
        if not has_candidates or not results_list:
            lines.append("❌ No candidates - EXCLUDE this query from output")
            lines.append("")
            continue
        
        lines.append(f"Found {len(results_list)} candidates. Your job: Find the EXACT match.\n")
        
        for idx, result in enumerate(results_list, 1):
            metadata = result.get('metadata', {})
            similarity = metadata.get('similarity', 'N/A')
            attributes = metadata.get('attributes', {}).get('key_values', {})
            content = result.get('content') or metadata.get('text', '')
            
            lines.append(f"**Candidate {idx}** (Similarity: {similarity})")
            
            if attributes:
                for k, v in attributes.items():
                    lines.append(f"  - {k}: {v}")
            else:
                lines.append("  - (No attributes available)")
                if content:
                    lines.append("")
                    lines.append("  - Raw snippet text:")
                    lines.append("```")
                    snippet = content.strip()
                    lines.append(snippet[:2000])
                    lines.append("```")
            
            lines.append("")
    
    lines.append("## Instructions")
    lines.append("1. For EACH query above, identify what specific value is being searched for")
    lines.append("2. Compare that value against each candidate's attributes")
    lines.append("3. If attributes are present, use them for exact matching ONLY")
    lines.append("4. If NO attributes are present, you MAY extract explicit mentions from the raw snippet text (do NOT hallucinate missing IDs)")
    lines.append("5. If no exact match or explicit mention, exclude that query entirely from output")
    lines.append("6. Copy all IDs (manufacturer_id, product_id, etc.) from the matched candidate")
    lines.append("7. Preserve the exact JSON field names requested by the task, including `mapping_json` if present.")
    lines.append("8. If a task asks for multiple manufacturers for a single product, return all unique manufacturers from the KB candidates.")
    lines.append("9. Do not hallucinate values that are not present in the candidate metadata or raw text.")
    lines.append("")
    lines.append("Return valid JSON only.")
    
    return "\n".join(lines)


def _parse_json_with_fallbacks(response: str) -> dict:
    """
    ROBUST: Parse JSON with multiple fallback strategies
    """
    # Strategy 1: Direct parse
    try:
        return json.loads(response.strip())
    except json.JSONDecodeError:
        pass
    
    # Strategy 2: Remove markdown code blocks
    try:
        cleaned = response.strip()
        
        # Remove ```json or ``` wrappers
        if "```json" in cleaned:
            cleaned = cleaned.split("```json", 1)[1]
        elif cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
        
        if "```" in cleaned:
            cleaned = cleaned.split("```")[0]
        
        return json.loads(cleaned.strip())
    except (json.JSONDecodeError, IndexError):
        pass
    
    # Strategy 3: Scan for ALL { or [ positions, decode each, return the largest valid object.
    # Using largest-wins avoids picking a small "action hint" block when the LLM emits
    # multiple JSON objects (e.g. a tiny {"lead_tier":...} preamble followed by the full
    # scored payload). For single-JSON responses the only candidate is returned unchanged.
    try:
        decoder = json.JSONDecoder()
        candidates = []
        i = 0
        while i < len(response):
            if response[i] in ('{', '['):
                try:
                    obj, end_idx = decoder.raw_decode(response, i)
                    candidates.append((end_idx - i, obj))  # (char span, object)
                    i = end_idx
                    continue
                except json.JSONDecodeError:
                    pass
            i += 1
        if candidates:
            # Pick the object with the largest character span
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
    except Exception:
        pass
    
    # Strategy 4: Extract from "key": "value" patterns
    try:
        # Build JSON from key-value pairs found
        import re
        pairs = re.findall(r'"([^"]+)"\s*:\s*("(?:[^"\\]|\\.)*"|[^,}\]]+)', response)
        if pairs:
            obj = {}
            for key, value in pairs:
                try:
                    obj[key] = json.loads(value) if value.startswith('"') else value.strip()
                except:
                    obj[key] = value.strip().strip(',')
            return obj
    except Exception:
        pass
    
    # Strategy 5: Return structured error
    logger.error(f"All JSON parsing strategies failed. Response preview: {response[:300]}")
    raise ValueError(f"Failed to parse LLM response as JSON. Response starts with: {response[:100]}")


def _intelligent_merge(
    parameters: Dict[str, Any],
    llm_results: Dict[str, Any],
    task: str
) -> Dict[str, Any]:
    """
    INTELLIGENT: Merges LLM results back into parameters based on structure
    """
    logger.info("========== INTELLIGENT MERGE START ==========")
    logger.info(f"LLM results keys: {list(llm_results.keys())}")
    
    # Treat as failure only when the error/parsing_failed value is truthy.
    # A key present with a null/empty value (e.g. {"error": null}) is not a failure.
    has_error = bool(llm_results.get("error")) or bool(llm_results.get("parsing_failed"))
    if not llm_results or has_error:
        logger.warning("LLM results invalid or parsing failed, storing in metadata only")
        import copy
        updated = copy.deepcopy(parameters)
        updated["_llm_extraction_failed"] = llm_results
        return updated
    
    import copy
    updated_params = copy.deepcopy(parameters)
    
    # Strategy 1: If LLM returns "results" array, try to match and merge
    if "results" in llm_results and isinstance(llm_results["results"], list):
        logger.info(f"✓ Found 'results' array with {len(llm_results['results'])} items")
        updated_params = _merge_results_array(updated_params, llm_results["results"])
    
    # Strategy 2: Merge top-level parameter containers if returned directly by the LLM
    for top_key in ["INPUT_DATA", "texts", "parameters"]:
        if top_key in llm_results and isinstance(llm_results[top_key], dict):
            logger.info(f"✓ Found top-level '{top_key}' in LLM results, merging into parameters")
            if top_key in updated_params and isinstance(updated_params[top_key], dict):
                updated_params[top_key] = _deep_merge_by_discovery(updated_params[top_key], llm_results[top_key], top_key)
            else:
                updated_params[top_key] = llm_results[top_key]

    # Strategy 3: If LLM returns "updates", "mappings", or other structured output, apply them
    for key in ["updates", "mappings", "extracted_data", "matched_items", "mapping_json"]:
        if key in llm_results:
            logger.info(f"✓ Found '{key}' in LLM results, attempting merge")
            if key == "mapping_json":
                updated_params[key] = llm_results[key]
            else:
                updated_params = _deep_merge_by_discovery(updated_params, llm_results[key], key)

    # Strategy 4: Preserve any additional top-level extraction fields
    for key, value in llm_results.items():
        if key not in {"results", "updates", "mappings", "extracted_data", "matched_items", "mapping_json", "error", "parsing_failed"}:
            if key not in updated_params:
                updated_params[key] = value

    # Strategy 4: Store complete LLM results in metadata for downstream nodes
    if "_llm_metadata" not in updated_params:
        updated_params["_llm_metadata"] = {}
    
    updated_params["_llm_metadata"]["extraction_results"] = llm_results
    updated_params["_llm_metadata"]["extraction_timestamp"] = __import__('datetime').datetime.now().isoformat()
    
    logger.info("✓ LLM results merged into parameters")
    logger.info("========== INTELLIGENT MERGE END ==========")
    return updated_params


def _merge_results_array(base_params: dict, results: list) -> dict:
    """
    Intelligently merge results array into base parameters
    """
    # Try to find matching structures in base_params
    for key, value in base_params.items():
        if isinstance(value, dict):
            # Check nested structures
            for nested_key, nested_value in value.items():
                if isinstance(nested_value, list) and len(nested_value) > 0:
                    # Found a list - try to match results
                    base_params[key][nested_key] = _match_and_update_list(
                        nested_value, results
                    )
        elif isinstance(value, list) and len(value) > 0:
            # Direct list in base params
            base_params[key] = _match_and_update_list(value, results)
    
    return base_params


def _match_and_update_list(base_list: list, results: list) -> list:
    """
    Match and update items in base_list with data from results
    """
    updated_list = []
    
    for base_item in base_list:
        if not isinstance(base_item, dict):
            updated_list.append(base_item)
            continue
        
        # Try to find matching result
        matched = False
        for result in results:
            if not isinstance(result, dict):
                continue
            
            # Try matching by common fields
            match_score = 0
            for key in base_item.keys():
                if key in result and base_item.get(key) == result.get(key):
                    match_score += 1
            
            # If good match, merge
            if match_score >= 1:  # At least one field matches
                merged_item = {**base_item, **result}
                updated_list.append(merged_item)
                matched = True
                break
        
        if not matched:
            updated_list.append(base_item)
    
    return updated_list


def _deep_merge_by_discovery(base: dict, updates: Any, update_key: str) -> dict:
    """
    Deep merge that discovers structure automatically
    """
    import copy
    result = copy.deepcopy(base)
    
    if isinstance(updates, dict):
        for key, value in updates.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = _deep_merge_by_discovery(result[key], value, key)
            else:
                result[key] = value
    elif isinstance(updates, list):
        # Store list under sensible key
        if update_key not in result:
            result[update_key] = updates
    
    return result

    prompt = ChatPromptTemplate.from_template(
        "Reflect on your last response: {last}. Improve it."
    )
    reflection = prompt | llm | StrOutputParser()
    state["reflection"] = reflection.invoke({"last": state["messages"][-1].content})
    state["messages"].append(AIMessage(content=state["reflection"]))
    return state


# Node: Topic Guardrail
def guardrail_node(state: AgentState, config: AgentConfig = None) -> AgentState:
    if not config or not config.stay_on_topic:
        return state
    # Simple heuristic; enhance with LLM
    if "off-topic" in state["messages"][-1].content.lower():  # Placeholder
        state["messages"].append(HumanMessage(content="Stay on topic!"))
    return state

import tiktoken
# Agent Builder
# Agent Builder (updated)
class AgentBuilder:
    def __init__(self, config: AgentConfig, tenant_id: str,metadata: dict | None = None):
        self.config = config
        self.tenant_id = tenant_id
        self.llm = create_llm(config)
        # self.tools = create_tools(config.tools_config, tenant_id)
        # ✅ NEW: Add tool router
        self.tool_router = ToolRouter(self.llm)
        
        # ✅ CHANGED: Store original config, create tools later
        self.original_tools_config = config.tools_config
        self.tools = None  # Will be created per-query
        self.logger_callback: Optional[AgentStepLogger] = None
        self.retriever = None


        self.knowledge_bases = self.config.knowledge_bases or []
        self.default_kb_id = self.config.default_kb_id


        self.memory = self._setup_memory()
        self.chunk_threshold_tokens = 1000
        self.chunk_size_tokens = 1000
        self.chunk_overlap_tokens = 200
        self.tiktoken_enc = tiktoken.encoding_for_model("gpt-4")

        self.max_replans = 5
        
        metadata = metadata or {}

        self.run_id = metadata.get("run_id")
        self.node_id = metadata.get("node_id")
        self.agent_id = metadata.get("agent_id")
        self.bot_id = metadata.get("bot_id")
        self.diagram_id = metadata.get("diagram_id")


    def _setup_memory(self):
        if self.config.remember_long:
            return ConversationSummaryBufferMemory(
                llm=self.llm,
                max_token_limit=500,
                input_key="input",
                output_key="output",
            )
        elif self.config.remember_now:
            return ConversationBufferMemory(
                input_key="input",
                output_key="output",
            )
        return None

    
    def _classify_agent_type(self, task: str) -> str:
        try:
            task_text = (task or "").strip().lower()
            has_tools = bool(self.original_tools_config)
            has_kb = bool(self.knowledge_bases)
            is_bot_agent = (self.config.name or "").strip().lower() == "bot agent"

            # Keep legacy-safe behavior for non-BOT agents.
            if not is_bot_agent:
                return "react"

            # 1) Reflex path: short greetings / small talk should answer directly.
            greeting_markers = {
                "hi", "hello", "hey", "good morning", "good afternoon", "good evening",
                "thanks", "thank you", "ok", "okay", "bye"
            }
            is_short = len(task_text.split()) <= 4
            if is_short and any(marker in task_text for marker in greeting_markers):
                logger.info("BOT Agent classifier selected 'reflex' (greeting/small talk).")
                return "reflex"

            # 2) Plan/Execute path: explicit multi-step orchestration requests.
            complex_markers = [
                "step by step", "plan", "workflow", "multi-step", "then", "after that",
                "first", "second", "analyze and", "research and", "compare and", "summarize and"
            ]
            if has_tools and any(marker in task_text for marker in complex_markers):
                logger.info("BOT Agent classifier selected 'plan_execute' (complex multi-step task).")
                return "plan_execute"

            # 3) Default: ReAct for KB/tool-aware reasoning and action.
            if has_tools or has_kb:
                logger.info("BOT Agent classifier selected 'react' (tool/KB capable default).")
                return "react"

            # 4) No tools/KB: direct response mode.
            logger.info("BOT Agent classifier selected 'reflex' (no tools/KB available).")
            return "react"
        except Exception as e:
            logger.error(
                f"Error classifying agent type: {str(e)}. Falling back to 'react'."
            )
            return "react"

    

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
            MAX_REACT_ITERATIONS = int(os.getenv("MAX_REACT_ITERATIONS", "20"))
            REACT_TIMEOUT_SECONDS = int(os.getenv("REACT_TIMEOUT_SECONDS", "1200"))
            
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
                f"Respond directly and concisely."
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
        tools_config = _normalize_runtime_tools_config(self.original_tools_config, task)
        total_tools = sum(len(v) for v in tools_config.values())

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

    
    
    async def execute(
        self, task: str, graph: StateGraph = None, state: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Execute the agent workflow."""
        logger.info(f"Executing task: {task}")
        
        if isinstance(task, dict):
            task = task.get("task", json.dumps(task))
        elif not isinstance(task, str):
            raise ValueError(f"Task must be a string or dict, got {type(task)}")
        
        # ✅ Build graph if not provided (tools created inside build_graph)
        if graph is None:
            logger.info("🔨 Building graph...")
            graph = self.build_graph(task)
        
        # ✅ Initialize state
        if state is None:
            state = {
                "task": task,
                "messages": [HumanMessage(content=task)],
                "agent_scratchpad": [],
                "plan": [],
                "past_steps": [],
                "response": None,
                "memory": None,
                "topic": "",
                "reflection": "",
                "history": [],
                "tool_outputs": [],
                "execution_trace": [],
                "replan_count": 0,

            }
        else:
            # Ensure dynamic multi-agent graphs always receive task in state.
            state["task"] = task
            state.setdefault("messages", [HumanMessage(content=task)])
        
        # ✅ Execute
        flow_export = self.export_graph_for_react_flow(graph)
        compiled_graph = graph.compile()
        if self.memory:
            compiled_graph.memory = self.memory

        try:
            result = await compiled_graph.ainvoke(state)
            logger.info("Execution completed")
            flow_export["result"] = result
            return flow_export
        finally:
            if self.logger_callback is not None:
                try:
                    await self.logger_callback.close()
                except Exception as logger_close_err:
                    logger.warning("Failed to close AgentStepLogger cleanly: %s", logger_close_err)
                finally:
                    self.logger_callback = None
    
    def _chunk_large_parameters(self, parameters: Dict) -> List[Dict]:
        """Return a list of parameter dicts – one per chunk."""
        large_keys = []
        for k, v in parameters.items():
            if (
                isinstance(v, str)
                and len(self.tiktoken_enc.encode(v)) > self.chunk_threshold_tokens
            ):
                large_keys.append((k, v))

        if not large_keys:
            return [parameters]  # nothing to split

        # For safety we only split **one** huge field at a time.
        key, huge_text = large_keys[0]

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.chunk_size_tokens,
            chunk_overlap=self.chunk_overlap_tokens,
            length_function=lambda x: len(self.tiktoken_enc.encode(x)),
        )
        chunks = splitter.split_text(huge_text)

        chunked = []
        for i, chunk in enumerate(chunks):
            new_params = parameters.copy()
            new_params[key] = chunk
            new_params["_chunk_idx"] = i
            new_params["_total_chunks"] = len(chunks)
            new_params["_original_key"] = key
            chunked.append(new_params)
        return chunked
    #---------- Lasted code ---------------
    def _chunk_large_parameters(self, parameters: Dict) -> List[Dict]:
        """
        Supports chunking for:
        - single large string
        - list[str] of large strings (texts[])
        """

        def token_len(text: str) -> int:
            return len(self.tiktoken_enc.encode(text))

        large_candidate = None
        candidate_type = None  # "str" | "list"

        # -----------------------------
        # 1. Detect large parameter
        # -----------------------------
        for k, v in parameters.items():

            # Case 1: single large string
            if isinstance(v, str) and token_len(v) > self.chunk_threshold_tokens:
                large_candidate = (k, v)
                candidate_type = "str"
                break

            # Case 2: list of strings
            if (
                isinstance(v, list)
                and v
                and all(isinstance(x, str) for x in v)
            ):
                for idx, item in enumerate(v):
                    if token_len(item) > self.chunk_threshold_tokens:
                        large_candidate = (k, v)
                        candidate_type = "list"
                        break
                if large_candidate:
                    break

        if not large_candidate:
            return [parameters]

        key, value = large_candidate

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.chunk_size_tokens,
            chunk_overlap=self.chunk_overlap_tokens,
            length_function=token_len,
        )

        chunked_params = []

        # -----------------------------
        # 2. Chunk SINGLE string
        # -----------------------------
        if candidate_type == "str":
            chunks = splitter.split_text(value)

            for i, chunk in enumerate(chunks):
                new_params = parameters.copy()
                new_params[key] = chunk
                new_params["_chunk_idx"] = i
                new_params["_total_chunks"] = len(chunks)
                new_params["_original_key"] = key
                chunked_params.append(new_params)

        # -----------------------------
        # 3. Chunk LIST[str]
        # -----------------------------
        elif candidate_type == "list":
            all_chunks = []

            for text_idx, text in enumerate(value):
                if token_len(text) <= self.chunk_threshold_tokens:
                    all_chunks.append({
                        "text": text,
                        "text_idx": text_idx,
                        "chunk_idx": 0
                    })
                    continue

                sub_chunks = splitter.split_text(text)
                for ci, sub in enumerate(sub_chunks):
                    all_chunks.append({
                        "text": sub,
                        "text_idx": text_idx,
                        "chunk_idx": ci
                    })

            for i, chunk_info in enumerate(all_chunks):
                new_params = parameters.copy()
                new_list = list(value)  # shallow copy
                new_list[chunk_info["text_idx"]] = chunk_info["text"]
                new_params[key] = new_list

                new_params["_chunk_idx"] = i
                new_params["_total_chunks"] = len(all_chunks)
                new_params["_original_key"] = key
                new_params["_text_idx"] = chunk_info["text_idx"]
                new_params["_sub_chunk_idx"] = chunk_info["chunk_idx"]

                chunked_params.append(new_params)

        return chunked_params
    #-----------------------------------------

    
    async def _execute_one_chunk(
        self,
        task: str,
        graph: StateGraph,
        chunk_params: Dict,
    ) -> Dict:

        # 🚨 IMPORTANT: do NOT let full texts leak into messages
        safe_params = chunk_params.copy()

        # If texts exist, keep them ONLY for tools
        if "texts" in safe_params:
            safe_params["_has_texts"] = True

        chunk_state: Dict[str, Any] = {
            "task": task,
            "messages": [HumanMessage(content=task)],   # 👈 NO TEXT
            "parameters": safe_params,
            "agent_scratchpad": [],
            "plan": [],
            "past_steps": [],
            "response": None,
            "memory": None,
            "topic": "",
            "reflection": "",
            "history": [],
            "tool_outputs": [],
        }

        # ✅ ADD THIS LINE
        chunk_state["_tool_only_params"] = True

        
        # compiled = deepcopy(graph).compile()
        # compiled.memory = None 
        
        compiled = graph.compile()
        if self.memory:
            compiled.memory = self.memory

        result = await compiled.ainvoke(chunk_state)

        # Extract only the structured JSON from tool outputs
        extracted_jsons = []
        for tool_out in result.get("tool_outputs", []):
            structured = tool_out.get("structuredContent", {})
            if "result" in structured:
                result_data = structured["result"]
                if isinstance(result_data, dict) and "error" not in result_data:
                    extracted_jsons.append(result_data)
                elif "raw" in result_data:
                    # Fallback: try to parse raw JSON
                    try:
                        import re

                        json_match = re.search(r"\{.*\}", result_data["raw"], re.DOTALL)
                        if json_match:
                            parsed = json.loads(json_match.group())
                            extracted_jsons.append(parsed)
                    except:
                        pass

        # Fallback to final_response if no structured data
        if not extracted_jsons:
            final_text = (
                result.get("response")
                or (result.get("messages") and result["messages"][-1].content)
                or ""
            )
            try:
                # Clean and parse if it's JSON
                cleaned = (
                    final_text.strip()
                    .removeprefix("```json")
                    .removesuffix("```")
                    .strip()
                )
                parsed = json.loads(cleaned)
                extracted_jsons.append(parsed)
            except:
                pass
        raw_response = ""
        if result and isinstance(result, dict):
            raw_response = str(
                result.get("response")
                or result.get("output")
                or result.get("raw_response")
                or ""
            )

        return {
            "chunk_idx": chunk_params.get("_chunk_idx", 0),
            "extracted": extracted_jsons,   # ← This must be "extracted"
            "raw_response": raw_response[:500],
            "tool_outputs": result.get("tool_outputs", []),  # optional
        }
    
    def _aggregate_chunk_results(self, task: str, chunk_results: List[Dict]) -> Dict[str, Any]:
        """
        Robustly aggregates structured extraction results from multiple chunks.
        Works even when only one chunk has real data (e.g., PO line items).
        """
        logger.info(f"Aggregating {len(chunk_results)} chunk results")

        all_rows = []

        for idx, result in enumerate(chunk_results):
            logger.info(f"Processing chunk {idx} (index: {result.get('chunk_idx')})")

            # 1. Try: extracted structured JSON from tool (BEST SOURCE)
            extracted = result.get("extracted", [])
            if extracted:
                for item in extracted:
                    if isinstance(item, dict) and item:  # non-empty dict
                        all_rows.append(item)
                logger.info(f"Chunk {idx}: Found {len(extracted)} rows in 'extracted'")
                continue  # skip fallbacks if we got structured data

            # 2. Try: tool_outputs → LLM.extract_fields structuredContent
            tool_outputs = result.get("tool_outputs", [])
            for tool_out in tool_outputs:
                if tool_out.get("tool") == "LLM.extract_fields":
                    structured = tool_out.get("structuredContent", {})
                    data = structured.get("result") or structured
                    rows = data.get("rows", [])
                    if rows and isinstance(rows, list):
                        all_rows.extend(rows)
                        logger.info(f"Chunk {idx}: Found {len(rows)} rows in tool_outputs")
                        break  # found good data

            # 3. Try: raw_response fallback (LLM wrote JSON in text)
            raw = result.get("raw_response", "")
            if raw and "{" in raw and "}" in raw:
                try:
                    cleaned = raw.strip().removeprefix("```json").removesuffix("```").strip()
                    start = cleaned.find("{")
                    end = cleaned.rfind("}") + 1
                    json_str = cleaned[start:end]
                    parsed = json.loads(json_str)
                    rows = parsed.get("rows", [])
                    if isinstance(rows, list):
                        all_rows.extend(rows)
                        logger.info(f"Chunk {idx}: Parsed {len(rows)} rows from raw_response")
                except:
                    pass

        # Deduplicate by meaningful keys (adjust based on your fields)
        seen = set()
        unique_rows = []
        for row in all_rows:
            if not isinstance(row, dict):
                continue
            key_tuple = (
                row.get("part no") or row.get("Part No") or row.get("customer part no"),
                row.get("description") or row.get("Material Description", "")[:100],
                row.get("make") or row.get("Make"),
            )
            if key_tuple and key_tuple not in seen:
                seen.add(key_tuple)
                unique_rows.append(row)

        # Final result
        final_output = {
            "rows": unique_rows,
            "total_items": len(unique_rows),
            "chunks_processed": len(chunk_results),
            "note": "Merged and deduplicated item lines from multiple pages. Non-item pages (e.g. terms, GST) were ignored."
        }

        logger.info(f"Final aggregation: {len(unique_rows)} items from {len(chunk_results)} chunks")

        return {
            "response": json.dumps(final_output, indent=2, ensure_ascii=False),
            "extracted_data": unique_rows
        }
    
# API Endpoints
@app.post("/decision_agent")
def decision_agent(input_data: DecisionAgentInput):
    logger.info("==== decision_agent API called ====")

    logger.debug(
        "Raw input_data object received: %s",
        input_data
    )

    logger.info(
        "Received decision_agent payload JSON:\n%s",
        input_data.model_dump_json(indent=2)
    )

    try:
        logger.info("Calling execute_decision_agent()")
        result = execute_decision_agent(input_data)

        logger.info("decision_agent executed successfully")
        logger.debug("Final response returned to client: %s", result)
 
        return result

    except Exception as e:
        logger.exception(
            "Unhandled exception occurred inside decision_agent"
        )
        raise HTTPException(status_code=500, detail=str(e))

def should_bypass_agent(payload):
    tools = payload.get("config", {}).get("tools_config", {})
    llm_tools = tools.get("LLM", [])

    return (
        len(llm_tools) == 1 and
        llm_tools[0].get("action") == "extract_fields"
    )

def handle_request(payload):
    if should_bypass_agent(payload):
        return call_tool_directly(payload)
    else:
        return run_agent(payload)

def call_mcp_tool_http(
    *,
    endpoint: str,
    tool_name: str,
    parameters: dict,
    method: str = "POST",
    timeout: int = 160,
):
    """
    Low-level MCP HTTP caller.
    Used by BOTH:
    - LangChain tool wrapper
    - Direct bypass execution
    """
    payload = {
        "tool_name": tool_name,
        "parameters": parameters,
    }

    logger.info(f"[MCP] Calling {tool_name} → {endpoint}")
    logger.debug(f"[MCP] Payload: {payload}")

    try:
        if method.upper() == "POST":
            response = requests.post(endpoint, json=payload, timeout=timeout)
        elif method.upper() == "GET":
            response = requests.get(endpoint, params=payload, timeout=timeout)
        else:
            raise ValueError(f"Unsupported HTTP method: {method}")

        if not response.ok:
            logger.error(f"[MCP] {response.status_code} → {response.text}")
            return response.json() if response.headers.get("content-type", "").startswith("application/json") else {
                "error": "MCP_CALL_FAILED",
                "status": response.status_code,
                "message": response.text
            }

        return response.json()

    except Exception as e:
        logger.exception("[MCP] Tool call failed")
        raise



def call_tool_directly(payload: dict):
    """
    Direct tool execution when only access_token is provided (no refresh_token).
    """
    logger.info("[Bypass] Direct tool call started (access_token only mode)")

    tenant_id = payload.get("tenant_id")
    tool_tokens = payload.get("tool_tokens", {})
    tools_config = payload.get("config", {}).get("tools_config", {})

    llm_tools = tools_config.get("LLM", [])
    if not llm_tools:
        raise HTTPException(status_code=400, detail="No tool configuration found")

    tool_cfg = llm_tools[0]
    tool_name = tool_cfg["action"]
    tool_endpoint = tool_cfg.get("endpoint", "")

    # Resolve MCP endpoint
    if tool_endpoint.startswith("https://mcp.jnanic.com"):
        tool_endpoint = tool_endpoint.replace(
            "https://mcp.jnanic.com",
            os.getenv("MCP_BASE_URL", "http://localhost:5006")
        )

    tool_input = payload.get("parameters", {})

    try:
        # ============================
        # Build MCP payload with ONLY access_token
        # ============================
        mcp_payload = {
            "tool_name": f"LLM.{tool_name}",
            "parameters": tool_input,
            "server_params": {
                "command": os.getenv("MCP_PYTHON_COMMAND", "python"),
                "args": [os.getenv("MCP_SERVER_SCRIPT", "/app/mcp_server.py")],
                "env": {
                    "GMAIL_CREDS_FILE": os.getenv("MCP_GMAIL_CREDS_FILE"),
                    "GOOGLE_MAPS_API_KEY": os.getenv("GOOGLE_MAPS_API_KEY"),
                }
            }
        }

        # === Inject Gmail token payload, preserving refresh fields when available ===
        gmail_token_data = tool_tokens.get("gmail") or tool_tokens.get("GMAIL")
        
        if gmail_token_data:
            access_token = None
            if isinstance(gmail_token_data, dict):
                access_token = gmail_token_data.get("access_token") or gmail_token_data.get("token")
            elif isinstance(gmail_token_data, str):
                access_token = gmail_token_data  # raw token string

            if access_token:
                if isinstance(gmail_token_data, dict):
                    mcp_payload["server_params"]["env"]["GMAIL_ACCESS_TOKEN"] = json.dumps(gmail_token_data)
                    logger.info("✅ Injected Gmail token payload JSON (preserving refresh credentials)")
                else:
                    mcp_payload["server_params"]["env"]["GMAIL_ACCESS_TOKEN"] = access_token
                    logger.info("✅ Injected Gmail access_token (no refresh_token)")
            else:
                logger.warning("Invalid or missing access_token in tool_tokens")
        else:
            logger.warning("No gmail token found in tool_tokens")

        # ============================
        # Call MCP Tool
        # ============================
        logger.info(f"Calling MCP tool: {tool_name} → {tool_endpoint}")
        response = requests.post(tool_endpoint, json=mcp_payload, timeout=90)
        response.raise_for_status()

        mcp_result = response.json()
        extracted_result = _extract_mcp_result(mcp_result)

        return {
            "success": True,
            "agent_id": payload.get("config", {}).get("name", "unknown"),
            "agent_type": "direct_tool",
            "result": extracted_result,
            "metadata": {
                "tool": f"LLM.{tool_name}",
                "execution_mode": "direct_access_token_only",
                "refresh_token_used": False
            }
        }

    except requests.exceptions.HTTPError as e:
        error_text = e.response.text if e.response else str(e)
        logger.error(f"MCP HTTP Error: {error_text}")
        raise HTTPException(status_code=500, detail=f"Tool execution failed: {error_text}")

    except Exception as e:
        logger.exception("Direct tool call failed")
        raise HTTPException(status_code=500, detail=str(e))# ============================================================================

# NEW HELPER FUNCTION (ADD THIS)
# ============================================================================

def _extract_mcp_result(mcp_result: Any) -> Any:
    """
    Extract actual data from MCP response.
    
    MCP returns:
    {
        "content": [{"type": "text", "text": "{...}"}],
        "structuredContent": {
            "result": {
                "rfq_data": {...}  ← This is what we want
            }
        },
        "isError": false
    }
    
    We want to extract: {"rfq_data": {...}}
    """
    if not isinstance(mcp_result, dict):
        return mcp_result
    
    # CASE 1: Has structuredContent.result
    if "structuredContent" in mcp_result:
        structured = mcp_result["structuredContent"]
        
        if isinstance(structured, dict):
            # Unwrap nested result
            if "result" in structured:
                return structured["result"]
            
            # Return structured content as-is
            return structured
    
    # CASE 2: Has content array (Claude API format)
    if "content" in mcp_result:
        # Try structuredContent first
        if "structuredContent" in mcp_result:
            structured = mcp_result["structuredContent"]
            if isinstance(structured, dict) and "result" in structured:
                return structured["result"]
            return structured
        
        # Parse from content text
        content = mcp_result["content"]
        if isinstance(content, list) and len(content) > 0:
            first = content[0]
            if isinstance(first, dict) and "text" in first:
                text = first["text"]
                try:
                    import json
                    return json.loads(text)
                except:
                    return text
    
    # CASE 3: Direct result
    if "result" in mcp_result:
        result = mcp_result["result"]
        
        # If result has nested structure
        if isinstance(result, dict):
            if "structuredContent" in result:
                structured = result["structuredContent"]
                if isinstance(structured, dict) and "result" in structured:
                    return structured["result"]
                return structured
        
        return result
    
    # CASE 4: Return as-is
    return mcp_result

def sanitize_payload(payload: dict) -> dict:
    safe_payload = copy.deepcopy(payload)
    
    if "config" in safe_payload:
        safe_payload["config"].pop("llm_api_key", None)
        safe_payload["config"].pop("embedding_api_key", None)

    tool_tokens = safe_payload.get("tool_tokens")
    if isinstance(tool_tokens, dict):
        for tool_name, token_data in tool_tokens.items():
            if isinstance(token_data, dict):
                for secret_key in ("access_token", "token", "refresh_token", "client_secret"):
                    if token_data.get(secret_key):
                        token_data[secret_key] = "***redacted***"
            elif isinstance(token_data, str):
                tool_tokens[tool_name] = "***redacted***"

    credentials = safe_payload.get("credentials")
    if isinstance(credentials, dict):
        for key, value in list(credentials.items()):
            if isinstance(value, str) and value:
                credentials[key] = "***redacted***"

    return safe_payload


def _normalize_multiagent_state_for_response(final_state: Dict[str, Any]) -> Dict[str, Any]:
    """
    Adapt multiagent state keys to legacy response handler contract:
    response/tool_outputs/past_steps.
    """
    if final_state.get("response") is None and final_state.get("result") is not None:
        final_state["response"] = final_state.get("result")

    if not final_state.get("past_steps") and final_state.get("steps_taken"):
        steps = []
        for step in final_state.get("steps_taken", []):
            action = step.get("action") or ""
            observation = step.get("observation") or ""
            steps.append((str(action), str(observation)))
        final_state["past_steps"] = steps

    if not final_state.get("tool_outputs") and final_state.get("tool_calls"):
        normalized_tool_outputs = []
        for call in final_state.get("tool_calls", []):
            output = call.get("output")
            if output is None and "observation" in call:
                output = call.get("observation")
            normalized_tool_outputs.append(
                {
                    "tool": call.get("tool_name") or call.get("tool"),
                    "input": call.get("input", {}),
                    "structuredContent": output if output is not None else {},
                }
            )
        final_state["tool_outputs"] = normalized_tool_outputs

    return final_state

# ========================================
# CUSTOM CODE AGENT — INTERNAL FILE RECEIVING ENDPOINT
# ========================================
# Receives validated custom-agent files from AF_service, saves them to
# disk, and runs one smoke-test call BEFORE AF_service commits to
# creating the PrebuiltAgent DB row. Requires a shared-secret header —
# unlike every other inter-service call in this codebase, this endpoint
# writes files that later get executed, so it is deliberately not
# left open to anything on the internal network.

class CustomAgentFileUpload(BaseModel):
    files: Dict[str, str]  # {filename: source_code_text}


def _verify_internal_service_token(request: Request):
    expected = os.getenv("INTERNAL_SERVICE_TOKEN")
    if not expected:
        raise HTTPException(
            status_code=500,
            detail="INTERNAL_SERVICE_TOKEN not configured on this service",
        )
    provided = request.headers.get("X-Internal-Service-Token")
    if provided != expected:
        raise HTTPException(status_code=403, detail="Invalid or missing internal service token")


@app.post("/internal/custom_agents/{agent_id}")
async def receive_custom_agent_files(agent_id: int, upload: CustomAgentFileUpload, request: Request):
    _verify_internal_service_token(request)

    if "graph.py" not in upload.files:
        raise HTTPException(status_code=422, detail="Bundle must contain graph.py")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    agent_dir = os.path.join(base_dir, "custom_agents", f"agent_{agent_id}")
    os.makedirs(agent_dir, exist_ok=True)

    try:
        for filename, source in upload.files.items():
            file_path = os.path.join(agent_dir, filename)
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(source)

        graph_path = os.path.join(agent_dir, "graph.py")

        from services.custom_agent_process_manager import smoke_test_agent_code

        smoke_result = smoke_test_agent_code(graph_path)

        if smoke_result.get("error"):
            import shutil
            shutil.rmtree(agent_dir, ignore_errors=True)
            raise HTTPException(
                status_code=422,
                detail=f"Smoke test failed: {smoke_result['error']}",
            )

        return {
            "status": "success",
            "agent_id": agent_id,
            "custom_code_path": os.path.relpath(graph_path, base_dir),
            "smoke_test": smoke_result,
        }

    except HTTPException:
        raise
    except Exception as exc:
        import shutil
        shutil.rmtree(agent_dir, ignore_errors=True)
        logger.exception("Failed to receive/smoke-test custom agent %s", agent_id)
        raise HTTPException(status_code=500, detail=str(exc))


class InternalToolCallRequest(BaseModel):
    tenant_id: Optional[str] = None
    tool_name: str
    parameters: Dict[str, Any] = Field(default_factory=dict)
    tools_config: Dict[str, List[ToolDefinition]] = Field(default_factory=dict)
    tool_tokens: Dict[str, Any] = Field(default_factory=dict)


@app.post("/internal/tools/call")
async def internal_tool_call(payload: InternalToolCallRequest, request: Request):
    """
    Lets a custom-code agent's isolated subprocess invoke a real platform
    tool (Gmail, HubSpot, etc.) without ever holding credentials or network
    access itself. Deliberately reuses create_tools()/connect_mcp() — the
    exact same tool-building path every standard React/Planner agent goes
    through — instead of re-implementing MCP auth/routing here.
    """
    _verify_internal_service_token(request)

    try:
        candidate_tools = create_tools(
            payload.tools_config, payload.tenant_id, payload.tool_tokens
        )
    except Exception as exc:
        logger.exception(
            "Failed to build tools for internal tool call '%s'", payload.tool_name
        )
        return {"error": f"Could not prepare tools: {exc}"}

    match = next(
        (t for t in candidate_tools if str(getattr(t, "name", "")).lower() == payload.tool_name.lower()),
        None,
    )
    if not match:
        available = [getattr(t, "name", "") for t in candidate_tools]
        return {"error": f"Tool '{payload.tool_name}' not found. Available: {available}"}

    try:
        result = match.func(query=payload.parameters)
    except Exception as exc:
        logger.exception("Custom-agent tool call '%s' failed", payload.tool_name)
        return {"error": f"Tool call failed: {exc}"}

    return {"result": result}


# ========================================
# UPDATED ENDPOINT IMPLEMENTATION
# ========================================
@app.post("/create_agent")
async def create_agent_standardized(input: TaskInput):

    payload = sanitize_payload(input.model_dump(mode="json"))

    logger.info(
        "Received create_agent payload: %s",
        json.dumps(payload, indent=2, default=str)
    )
    kb_items = input.config.knowledge_bases or []
    kb_ids = []
    kb_collections = []
    for kb in kb_items:
        kb_id = kb.get("kb_id") if isinstance(kb, dict) else getattr(kb, "kb_id", None)
        collection_name = (
            kb.get("collection_name")
            if isinstance(kb, dict)
            else getattr(kb, "collection_name", None)
        )
        kb_ids.append(kb_id)
        kb_collections.append(collection_name)
    logger.info(
        "[create_agent] KB config summary | count=%s | default_kb_id=%s | kb_ids=%s | collections=%s",
        len(kb_items),
        input.config.default_kb_id,
        kb_ids,
        kb_collections,
    )
    logger.debug("Tool tokens passed into create_agent: %s", input.tool_tokens)

    resolved_tool_tokens = _normalize_tool_tokens_for_tools(
        input.tool_tokens,
        input.config.tools_config,
    )
    if resolved_tool_tokens != (input.tool_tokens or {}):
        logger.warning(
            "Normalized tool_tokens keys from %s to %s",
            list((input.tool_tokens or {}).keys()),
            list(resolved_tool_tokens.keys()),
        )

    # ── CUSTOM CODE AGENT ROUTING ────────────────────────────────────────
    # Safe getattr — never assumes execution_mode exists on the config,
    # so older callers/requests that predate this feature are completely
    # unaffected and fall straight through to the standard path below.
    if getattr(input.config, "execution_mode", "standard") == "custom_code":
        custom_code_path = getattr(input.config, "custom_code_path", None)
        if not custom_code_path:
            raise HTTPException(
                status_code=422,
                detail="execution_mode='custom_code' requires custom_code_path to be set",
            )
        if not input.agent_id:
            raise HTTPException(
                status_code=422,
                detail="execution_mode='custom_code' requires agent_id to be set",
            )

        agent_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), custom_code_path
        )

        from services.custom_agent_process_manager import call_agent as call_custom_agent

        llm_provider_value = (
            input.config.llm_provider.value
            if hasattr(input.config.llm_provider, "value")
            else input.config.llm_provider
        )
        llm_config = {
            "provider": llm_provider_value,
            "model": input.config.llm_model,
        }

        # Real tool definitions (endpoint/category/action/parameters), not
        # just credentials — needed so tools.call(...) inside the uploaded
        # code's process can proxy back into /internal/tools/call and reuse
        # create_tools()'s normal MCP-calling logic.
        raw_tools_config = {
            category: [t.model_dump(mode="json") for t in tool_list]
            for category, tool_list in (input.config.tools_config or {}).items()
        }

        custom_result = call_custom_agent(
            agent_id=input.agent_id,
            agent_file_path=agent_file_path,
            task_input={"task": input.task},
            llm_config=llm_config,
            tools_config=raw_tools_config,
            tool_tokens=resolved_tool_tokens,
            tenant_id=input.tenant_id,
        )

        if custom_result.get("error"):
            logger.warning(
                "[create_agent] Custom code agent %s failed: %s",
                input.agent_id, custom_result["error"],
            )
            return AgentResponseHandler.build_error_response(
                error_details={
                    "error": "Custom agent execution failed",
                    "reason": custom_result["error"],
                },
                final_state={},
            )

        return AgentResponseHandler.build_success_response(
            agent_id=input.config.name,
            agent_type="custom_code",
            final_state={"response": custom_result.get("response", "")},
        )
    # ── END CUSTOM CODE AGENT ROUTING ────────────────────────────────────

    preflight_error = _preflight_validate_task_tooling(
        input.task,
        input.config.tools_config,
        input.config.knowledge_bases,
    )
    if preflight_error:
        logger.warning("[create_agent] Preflight validation failed: %s", preflight_error)
        raise HTTPException(status_code=422, detail=preflight_error)

    kb_preflight_error = _preflight_validate_kb_dimensions(
        input.config.knowledge_bases,
        getattr(input.config, "embedding_model", None),
    )
    if kb_preflight_error:
        logger.warning("[create_agent] KB preflight validation failed: %s", kb_preflight_error)
        raise HTTPException(status_code=422, detail=kb_preflight_error)

    # BOT Agent must run on a fixed LLM to avoid upstream config drift.
    # Force OpenAI + gpt-4o regardless of incoming request payload.
    bot_name = (input.config.name or "").strip().lower()
    if bot_name == "bot agent":
        input.config.llm_provider = LLMS.OPENAI
        input.config.llm_model = "gpt-4o"
        input.config.llm_api_key = (
            os.getenv("OPENAI_API_KEY")
            or os.getenv("KB_OPENAI_API_KEY")
            or input.config.llm_api_key
        )
        logger.info(
            "[create_agent] BOT Agent LLM forced to provider=openai model=gpt-4o"
        )

    # ✅ KEEP YOUR OLD OPTIMIZATION
    if should_bypass_agent(payload):
        logger.info("[create_agent] Bypassing agent and calling tool directly")
        return call_tool_directly(payload)

    try:
        async with asyncio.timeout(300):

            logger.info(
                f"[create_agent] Creating agent: name={input.config.name}, "
                f"task_type={type(input.task)}, tenant_id={input.tenant_id}"
            )

            builder = AgentBuilder(
                input.config,
                input.tenant_id,
                metadata={
                    "run_id": input.run_id,
                    "node_id": input.node_id,
                    "agent_id": input.agent_id,
                    "bot_id": input.bot_id,
                    "diagram_id": input.diagram_id,
                }
            )

            # Skip analyzer LLM calls if caller already provided parameters.
            provided_params = getattr(input, "parameters", {}) or {}
            if provided_params:
                extracted_params = {}
                logger.info(
                    "Skipping TaskParameterAnalyzer because request already includes parameters keys=%s",
                    list(provided_params.keys()),
                )
            else:
                try:
                    analyzer = TaskParameterAnalyzer(
                        llm_provider=input.config.llm_provider,
                        llm_model=input.config.llm_model,
                        llm_api_key=input.config.llm_api_key,
                    )

                    analysis = analyzer.analyze(
                        agent_name=input.config.name,
                        task=input.task,
                        tools_config=input.config.tools_config,
                    )

                    extracted_params = analyzer.extract_parameters_from_task(
                        task=input.task,
                        analysis=analysis,
                    )

                    logger.info(f"Extracted parameters from task: {extracted_params}")
                except Exception as e:
                    logger.warning(f"Parameter extraction failed: {e}. Proceeding without extracted parameters.")
                    extracted_params = {}

            selected_agent_type = getattr(
                input.config, "agent_type", UIAgentType.REACT_AGENT
            )
            selected_value = str(
                selected_agent_type.value
                if hasattr(selected_agent_type, "value")
                else selected_agent_type
            )
            alias_to_canonical = {
                UIAgentType.NONE.value: UIAgentType.REACT_AGENT.value,
                UIAgentType.REACT_AGENT.value: UIAgentType.REACT_AGENT.value,
                UIAgentType.REACT.value: UIAgentType.REACT_AGENT.value,
                UIAgentType.PLANNER_AGENT.value: UIAgentType.PLANNER_AGENT.value,
                UIAgentType.PLANNER.value: UIAgentType.PLANNER_AGENT.value,
                UIAgentType.REFLEX_AGENT.value: UIAgentType.REFLEX_AGENT.value,
                UIAgentType.REFLEX.value: UIAgentType.REFLEX_AGENT.value,
                UIAgentType.DECISION_AGENT.value: UIAgentType.DECISION_AGENT.value,
                UIAgentType.DECISION.value: UIAgentType.DECISION_AGENT.value,
            }
            graph_agent_type = alias_to_canonical.get(
                selected_value, UIAgentType.REACT_AGENT.value
            )

            if graph_agent_type == UIAgentType.REACT_AGENT.value:
                graph = builder.build_graph(
                    task=input.task,
                    tool_tokens=resolved_tool_tokens,
                    tenant_id=input.tenant_id
                )
            else:
                builder.prepare_tools_for_multiagent(
                    task=input.task,
                    tool_tokens=resolved_tool_tokens,
                    tenant_id=input.tenant_id,
                )
                multiagents_type_map = {
                    UIAgentType.PLANNER_AGENT.value: "planner",
                    UIAgentType.REFLEX_AGENT.value: "reflex",
                    UIAgentType.DECISION_AGENT.value: "decision",
                }
                mapped_type = multiagents_type_map.get(graph_agent_type)
                if not mapped_type:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Unsupported agent_type: {graph_agent_type}",
                    )
                graph = build_multiagent_graph(mapped_type, builder, input.task)
            logger.info("[create_agent] Graph compiled successfully")

            # Seed conversation memory from caller-injected prior turns.
            def _extract_response_text(r) -> str:
                """Extract clean assistant text from a stored response value.

                Handles three formats:
                  1. Plain string already — use as-is.
                  2. Dict with 'llm_response' / 'response' / 'text' key.
                  3. Stringified Python dict (legacy rows stored before fix) —
                     e.g. "{'llm_response': 'Hello', 'tool_result': None}"
                """
                if isinstance(r, dict):
                    return str(
                        r.get("llm_response") or r.get("response") or r.get("text") or r
                    ).strip()
                r_str = str(r).strip()
                # Try to parse stringified dict (legacy format)
                if r_str.startswith("{"):
                    try:
                        import ast
                        parsed = ast.literal_eval(r_str)
                        if isinstance(parsed, dict):
                            return str(
                                parsed.get("llm_response")
                                or parsed.get("response")
                                or parsed.get("text")
                                or r_str
                            ).strip()
                    except Exception:
                        pass
                return r_str

            # Error-response patterns that must never be injected into history —
            # they confuse the model into thinking tools are broken.
            _BAD_HISTORY_PATTERNS = (
                # Raw error messages from previous broken runs
                "Error in agent execution:",
                "Error code:",
                "Unsupported parameter",
                "{'llm_response': None",
                "{'llm_response': null",
                # Hallucinated "tools are broken" responses that poison future context
                "I'm currently unable to access the tool",
                "I'm currently unable to search",
                "I'm currently unable to search or book",
                "unable to access the flight search tool",
                "I recommend using a trusted travel website",
                "you can use popular travel websites",
                "you can find this information on popular travel",
                "you can use online travel agencies",
                "you can visit online travel agencies",
                "you can easily book a flight from",
                "visit travel booking websites",
            )

            def _is_bad_response(text: str) -> bool:
                t = text.strip().lower()
                return any(p.lower() in t for p in _BAD_HISTORY_PATTERNS)

            prior_messages = []
            for turn in (input.history or []):
                if not isinstance(turn, dict):
                    continue
                q = turn.get("query")
                r = turn.get("response")
                if not q:
                    continue
                r_text = _extract_response_text(r) if r else ""
                # Skip turns whose response is a raw error — they corrupt context
                if r_text and _is_bad_response(r_text):
                    logger.info(
                        "[create_agent] Skipping poisoned history turn (error response): query=%r",
                        str(q)[:80],
                    )
                    continue
                prior_messages.append(HumanMessage(content=str(q)))
                if r_text:
                    prior_messages.append(AIMessage(content=r_text))
            if prior_messages:
                logger.info(
                    "[create_agent] Seeded %d prior message(s) from injected history",
                    len(prior_messages),
                )

            # Extract only the user query from input.task (skip system prompt)
            user_query = input.task
            if "User query:" in input.task:
                user_query = input.task.split("User query:", 1)[1].strip()
            
            initial_state = {
                "task": input.task,
                "messages": prior_messages + [HumanMessage(content=user_query)],
                "agent_scratchpad": [],
                "memory": None,
                "plan": [],
                "past_steps": [],
                "response": None,
                "topic": "",
                "reflection": {},
                "history": prior_messages,
                "parameters": {**getattr(input, "parameters", {}), **extracted_params},
                "tool_outputs": [],
                "reflection_count": 0,
                "max_reflections": getattr(input.config, "max_reflections", 2),
                "needs_revision": False,
                "execution_trace": [],
                "replan_count": 0,
                "max_replans": getattr(input.config, "max_replans", 5)
            }

            logger.debug(f"[create_agent] Initial state prepared: {initial_state}")

            # 🔹 Execute Agent
            result = await builder.execute(input.task, graph, initial_state)

            logger.info(
                f"[create_agent] Agent execution completed: "
                f"agent_id={input.config.name}"
            )

            final_state = result["result"]
            if graph_agent_type != UIAgentType.REACT_AGENT.value:
                final_state = _normalize_multiagent_state_for_response(final_state)

            logger.debug(
                f"[create_agent] Final state summary: "
                f"steps={len(final_state.get('past_steps', []))}, "
                f"tools={len(final_state.get('tool_outputs', []))}, "
                f"replans={final_state.get('replan_count', 0)}, "
                f"reflections={final_state.get('reflection_count', 0)}"
            )

            # 🔹 Failure Detection
            error_details = AgentResponseHandler.check_for_failures(final_state)

            if error_details:
                logger.error(
                    f"[create_agent] Agent execution failed: "
                    f"{error_details.get('error')} | "
                    f"reason={error_details.get('reason')}"
                )
                error_type = error_details.get("error", "")
                error_reason = str(error_details.get("reason", "")).lower()
                error_message = str(error_details.get("message", "")).lower()
                combined_error_text = f"{error_reason} {error_message}"

                if error_type == "Authentication failed":
                    status_code = 401
                elif any(
                    indicator in combined_error_text
                    for indicator in (
                        "validation failed",
                        "missing required",
                        "bad request",
                        "invalid input",
                        "invalid parameter",
                        "http 400",
                        "400 bad request",
                        "malformed",
                    )
                ):
                    status_code = 422
                elif error_type == "KB retrieval failed":
                    status_code = 502
                else:
                    status_code = 500

                # ✅ Use the determined status code
                raise HTTPException(
                    status_code=status_code,  # Now uses 401 or 500
                    detail=AgentResponseHandler.build_error_response(
                        error_details,
                        final_state,
                    ),
                )

            logger.info(
                f"[create_agent] Agent execution successful: "
                f"agent_id={input.config.name}"
            )

            return AgentResponseHandler.build_success_response(
                agent_id=input.config.name,
                agent_type=graph_agent_type,
                final_state=final_state,
                include_tool_outputs=getattr(input.config, "include_tool_outputs", False),
                include_trace=getattr(input.config, "include_trace", False),
            )

    except asyncio.TimeoutError:
        logger.error("[create_agent] Agent execution timed out after 300 seconds")

        raise HTTPException(
            status_code=504,
            detail={
                "success": False,
                "error": "Agent execution timeout",
                "message": "Execution exceeded 300 seconds"
            },
        )

    except HTTPException:
        raise

    except Exception as e:
        logger.exception("[create_agent] Unexpected error during agent execution")

        raise HTTPException(
            status_code=500,
            detail={
                "success": False,
                "error": "Internal agent error",
                "message": str(e),
            },
        )

@app.post("/analyze_task_parameters")
async def analyze_task_parameters_api(input: TaskInput):
    try:
        logger.info(
            f"Analyzing task parameters for agent={input.config.name}"
        )

        analyzer = TaskParameterAnalyzer(
            llm_provider=input.config.llm_provider,
            llm_model=input.config.llm_model,
            llm_api_key=input.config.llm_api_key,
        )

        analysis = analyzer.analyze(
            agent_name=input.config.name,
            task=input.task,
            tools_config=input.config.tools_config,
        )

        return {
            "agent_name": input.config.name,
            # "task": input.task,
            "parameter_schema": analysis.model_dump(),
        }

    except Exception as e:
        logger.exception("Parameter analysis failed")
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/health")
def health():
    return {"status": "ok"}



@app.post("/execute")
def execute_agent(
    agent_id: str, task: str, state: Optional[str] = None
):  # Assume agent cached by ID
    # In prod, cache builders by ID
    config = AgentConfig(...)  # Load from DB/cache
    builder = AgentBuilder(config)
    graph = builder.build_graph(task)
    initial_state = json.loads(state) if state else None
    result = builder.execute(task, graph, initial_state)
    return result


class ReflectionTestRequest(BaseModel):
    user_message: str
    assistant_message: str


class ReflectionTestResponse(BaseModel):
    reflection: Optional[Dict[str, Any]]

from fastapi import APIRouter, Depends
@app.post(
    "/reflect",
    response_model=ReflectionTestResponse,
    summary="Test reflection (think_back) logic"
)

async def test_reflect(payload: ReflectionTestRequest):
    """
    Runs ONLY the reflection agent.
    No external wiring, no startup logic.
    """

    # ---- Create minimal config locally ----
    class _Config:
        think_back = True
        name="Refect Agent"
        description="agent for reflection testing"
        llm_provider=LLMS.OPENAI 
        llm_model="gpt-4o-mini"
        llm_api_key=os.getenv("OPENAI_API_KEY", "")

    config = _Config()

    # ---- Create LLM locally (ONE line) ----
    llm = create_llm(config)   # ← your existing function

    

    # ---- Minimal AgentState ----
    state = {
        "messages": [
            HumanMessage(content=payload.user_message),
            AIMessage(content=payload.assistant_message),
        ],
        "response": payload.assistant_message,
        "reflection": None,
        "tool_outputs": [],
    }

    # ---- Execute reflection agent ----
    new_state = reflect_node(
        state=state,
        llm=llm,
        config=config
    )

    return {
        "reflection": new_state.get("reflection")
    }



if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8003, log_config=None)









   

