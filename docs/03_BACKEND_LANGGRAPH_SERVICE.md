# Backend Documentation — AF_langgraph_service (AI Agent Engine)

## Overview

**AF_langgraph_service** is the AI execution engine for the platform. It runs AI agents powered by LangGraph (a stateful graph framework built on top of LangChain). It handles chat, tool calling, knowledge base retrieval, multi-agent orchestration, reflection, and planning.

- **Framework:** FastAPI (Python 3.10+)
- **AI Orchestration:** LangGraph + LangChain
- **Supported LLMs:** OpenAI (GPT-4o, GPT-4, etc.) and Anthropic (Claude)
- **Vector Store:** Qdrant (for RAG)
- **Called by:** AF_service (via HTTP POST)
- **Default port:** Configured via environment (`LANGGRAPH_SERVICE_URL`)

---

## Directory Structure

```
AF_langgraph_service/
├── app.py                      # FastAPI app + all route handlers + agent graph definitions
├── agents.py                   # Lazy module wrappers (avoids circular imports)
├── tools.py                    # Tool builders + prompt builders
├── tool_router.py              # LLM-powered tool selector (for large tool sets)
├── models.py                   # Pydantic request/response models
├── config.py                   # Environment config
├── logging_config.py           # Rotating log file setup
├── helpers/
│   ├── agent_response_handler.py  # Normalize LangGraph output → API response
│   └── agent_logger_service.py    # Per-step I/O logging
├── multiagents/                # Multi-agent system (separate submodule)
│   ├── __init__.py             # build_multiagent_graph() entry point
│   ├── agent_factory.py        # Factory to build agent instances
│   ├── base/
│   │   └── agent_graph.py      # Base LangGraph graph builder
│   ├── core/
│   │   ├── constants.py
│   │   ├── logger.py
│   │   └── telemetry.py
│   ├── decision/               # Decision/routing agent pattern
│   │   ├── graph.py
│   │   ├── prompts.py
│   │   ├── complexity_classifier.py
│   │   └── runtime_router.py
│   ├── planner/                # Plan-and-execute pattern
│   │   ├── graph.py
│   │   ├── orchestrator.py
│   │   ├── planner_node.py
│   │   ├── evaluator.py
│   │   ├── wave_executor.py
│   │   └── prompts.py
│   ├── react/                  # ReAct agent pattern
│   │   ├── graph.py
│   │   ├── nodes.py
│   │   └── prompts.py
│   ├── reflex/                 # Reflex (supervisor + worker) pattern
│   │   ├── graph.py
│   │   ├── reflex_supervisor.py
│   │   ├── worker_executor.py
│   │   ├── reflex_aggregator.py
│   │   └── prompts.py
│   ├── graph/
│   │   └── unified_graph.py    # Unified routing across all agent patterns
│   └── shared/
│       ├── helpers.py
│       ├── reflection.py
│       └── guardrails.py
├── mcp_connect.json            # Loaded at startup: MCP server configs
├── tools_config.json           # Tool definitions (categories, actions, endpoints)
├── agentconfig.json            # Sample agent config for testing
├── logs/                       # Rotating log files
│   ├── rfq_agent.log           # Main agent log (10MB rotate, 5 backups)
│   ├── react.log
│   ├── planner.log
│   ├── decision.log
│   ├── reflex.log
│   └── ...
└── requirements.txt
```

---

## Configuration

### Key Environment Variables (`.env` / `env.production`)

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | Default OpenAI API key |
| `ANTHROPIC_API_KEY` | Default Anthropic API key |
| `QDRANT_URL` | Qdrant vector DB URL |
| `AF_SERVICE_URL` | AF_service URL (for fetching tool credentials) |
| `MCP_SERVICE_URL` | AF_mcp_service URL (for tool execution) |
| `LANGSMITH_ENABLED` | `true`/`false` — enable LangSmith tracing |
| `LANGSMITH_API_KEY` | LangSmith API key |
| `TOOL_COMPACT_THRESHOLD` | Tool count above which LLM routing activates (default: 20) |

---

## FastAPI Routes

### `POST /create_agent`
Build and register a LangGraph agent from a config spec.

**Request body: `AgentConfig`**
```json
{
  "name": "My Agent",
  "description": "Customer support agent",
  "llm_provider": "openai",
  "llm_model": "gpt-4o",
  "llm_api_key": "sk-...",
  "tools_config": {
    "Gmail": [{"category": "Gmail", "action": "send_gmail", ...}]
  },
  "knowledge_bases": [{"kb_id": 1, "collection_name": "kb_1", "summary": "..."}],
  "think_back": true,
  "max_reflections": 2,
  "max_workers": 3,
  "guardrails": {...},
  "memory_mode": "structured"
}
```

**Response:** Agent ID / confirmation

---

### `POST /execute`
Run a registered agent with a user message.

**Request body:**
```json
{
  "agent_id": "...",
  "message": "What is the status of my order?",
  "session_id": "abc123",
  "context": {...}
}
```

**Response:**
```json
{
  "response": "Your order is...",
  "tool_calls": [...],
  "reflection": "...",
  "session_id": "abc123"
}
```

---

### `POST /decision_agent`
Run the **decision agent pipeline**: determines routing for complex queries.

**Pipeline stages:**
1. **context** — gather context from KB and memory
2. **analysis** — analyze the query intent
3. **evaluation** — evaluate feasibility / confidence
4. **decision** — output a routing `branch` key

**Request body:**
```json
{
  "message": "I need a refund",
  "agent_config": {...},
  "available_branches": ["billing", "support", "escalate"]
}
```

**Response:**
```json
{
  "route": "billing",
  "confidence": 0.92,
  "reasoning": "..."
}
```

---

### `POST /analyze_task_parameters`
Discover required/optional parameters from a natural language task description. Called by AF_service when building agent tool schemas.

**Request:**
```json
{
  "task_description": "Send an email to the customer",
  "tools_available": [...]
}
```

**Response:**
```json
{
  "required_params": ["to", "subject", "body"],
  "optional_params": ["cc", "attachments"]
}
```

---

### `GET /health`
Returns `{ "status": "ok" }`.

---

## Core Data Models (`models.py`)

### `AgentConfig`
The main configuration object passed when creating an agent.

```python
class AgentConfig(BaseModel):
    name: str
    description: str
    llm_provider: str           # "openai" | "anthropic"
    llm_model: str              # e.g. "gpt-4o", "claude-opus-4-8"
    llm_api_key: str
    tools_config: Dict[str, List[ToolDefinition]]
    knowledge_bases: List[KBMeta]
    think_back: bool = False
    max_reflections: int = 2
    max_workers: int = 3
    max_replans: int = 3
    guardrails: GuardrailsConfig
    memory_mode: str = "structured"
    system_prompt: Optional[str] = None
```

### `ToolDefinition`
```python
class ToolDefinition(BaseModel):
    category: str          # e.g. "Gmail"
    action: str            # e.g. "send_gmail"
    description: str
    endpoint: str          # URL or MCP endpoint
    parameters: List[Dict]
    mcp_server_params: Optional[Dict]  # For MCP-backed tools
```

### `KBMeta`
```python
class KBMeta(BaseModel):
    kb_id: int
    collection_name: str   # Qdrant collection name
    summary: str           # What this KB contains
```

### `GuardrailsConfig`
```python
class GuardrailsConfig(BaseModel):
    no_financial_advice: bool = False
    no_medical_advice: bool = False
    no_legal_advice: bool = False
    no_competitor_mentions: bool = False
    no_personal_data: bool = False
    no_price_negotiations: bool = False
    response_behaviour: str = "give_best_guess"
    # Options: ask_for_clarification | escalate_to_human | give_best_guess | decline_to_answer
    response_length: str = "moderate"
    # Options: concise | moderate | detailed
```

### `AgentState` (LangGraph TypedDict)
The shared state object flowing through the LangGraph node pipeline:

```python
class AgentState(TypedDict):
    messages: List[BaseMessage]
    memory: Dict
    plan: List[str]
    past_steps: List[Tuple]
    response: str
    reflection: str
    parameters: Dict
    tool_outputs: List[Dict]
    execution_trace: List[Dict]
    kb_results: List[Dict]
    selected_kb_ids: List[int]
    decision: str
    workers: List[Dict]
    worker_results: List[Dict]
    context_summary: str
    analysis: str
    evaluation: str
    route: str
    steps_taken: int
    tool_calls: List[Dict]
    session_id: str
    status: str       # "running" | "completed" | "failed"
    error: Optional[str]
```

---

## Agent Architecture

The service supports **4 agent patterns**, automatically selected based on query complexity:

### 1. ReAct Agent (`multiagents/react/`)
**When used:** Simple to moderate queries with direct tool calls.  
**Pattern:** Think → Act → Observe → Repeat until answer  
**Graph:** `react/graph.py` — `reason_node` → `tool_node` → conditional edge back to `reason_node` or END  

### 2. Plan-and-Execute Agent (`multiagents/planner/`)
**When used:** Complex multi-step tasks requiring planning.  
**Pattern:** Plan → Execute steps in waves → Re-plan if needed → Synthesize  
**Graph:** `planner/graph.py`  
**Key nodes:**
- `planner_node` — generates a step-by-step plan
- `wave_executor` — executes steps in parallel waves
- `evaluator` — checks if plan succeeded
- `orchestrator` — decides replanning vs. final answer

### 3. Reflex Agent (`multiagents/reflex/`)
**When used:** Queries requiring supervisor → multiple specialized workers.  
**Pattern:** Supervisor analyzes → spawns N workers → workers execute in parallel → aggregator synthesizes  
**Key components:**
- `reflex_supervisor.py` — decides which workers to dispatch
- `worker_executor.py` — worker executes its assigned sub-task
- `reflex_aggregator.py` — combines worker results into final answer

### 4. Decision Agent (`multiagents/decision/`)
**When used:** Routing/classification queries (e.g. which workflow branch to take).  
**Pattern:** Classify complexity → route to sub-agent → return routing decision  
**Key components:**
- `complexity_classifier.py` — scores query complexity
- `runtime_router.py` — picks the right pattern (ReAct / Planner / Reflex)

### Unified Graph (`multiagents/graph/unified_graph.py`)
Entry point for all agent execution. Routes to the appropriate pattern at runtime.

---

## RAG Pipeline (Knowledge Base Retrieval)

When KBs are configured, the following nodes execute before the main agent:

```
query
  ↓
[guardrail_node]       — check if query passes guardrails
  ↓
[kb_router_node]       — LLM selects which KBs to query
  ↓
[kb_query_planner_node] — generates optimized sub-queries for each KB
  ↓
[rag_node]             — fetches top-k chunks from Qdrant for each sub-query
  ↓
[llm_extraction_node]  — extracts/synthesizes relevant info from chunks
  ↓
[reflect_node]         — (optional) checks if answer is sufficient
  ↓
[make_revision_node]   — (optional) generates improved answer
  ↓
final response
```

**Reflection loop:** If `think_back=True`, `reflect_node` evaluates answer quality. If insufficient, `make_revision_node` re-runs retrieval with refined query. Loops up to `max_reflections` times.

---

## Tool Router (`tool_router.py`)

When an agent has more than `TOOL_COMPACT_THRESHOLD` (default: 20) tools, the `ToolRouter` uses an LLM call to pre-select only the relevant tools before the main agent runs.

**How it works:**
1. Takes query + full tool list
2. Sends to LLM with a structured prompt
3. LLM returns `{selected_categories, selected_tools, confidence}` as JSON
4. Only selected tools are passed to the agent
5. Results cached by query string (in-memory dict)
6. Falls back to all tools if `confidence < 0.3`

**Caching:** Query-level in-memory cache. Keys = query string. Prevents repeated LLM calls for similar queries.

---

## Multi-Agent Orchestration

### How `build_multiagent_graph()` Works
Called on every `/create_agent` or `/execute` request:
1. Parses `AgentConfig`
2. Calls `build_tools(config.tools_config)` — creates LangChain tool objects
3. Determines agent pattern (ReAct / Planner / Reflex) based on config or complexity
4. Builds LangGraph `StateGraph` with appropriate nodes
5. Compiles graph
6. Returns a `CompiledGraph` object ready to invoke

### Shared Utilities (`multiagents/shared/`)
- `helpers.py` — format tool outputs, merge state, extract final answer
- `reflection.py` — reflection/self-critique prompts and node
- `guardrails.py` — guardrail evaluation (checks against `GuardrailsConfig`)

---

## Tool Execution Flow

When an agent decides to call a tool:
1. Agent invokes tool by name
2. `tool_router.py` routes to the right backend
3. For **MCP tools**: sends `POST {MCP_SERVICE_URL}/call_tool` with `{tool_name, parameters, server_params, tenant_id}`
4. For **local tools**: calls the tool endpoint directly
5. Result is returned to agent as a `ToolMessage`
6. Agent incorporates result into next reasoning step

---

## Prompt Templates (`tools.py`)

Key prompt builders:

| Function | Description |
|----------|-------------|
| `build_react_prompt(config)` | System prompt for ReAct agent (includes tool list, KB summaries, guardrails) |
| `build_planner_prompt(config)` | System prompt for planning phase |
| `build_replanner_prompt(config)` | Prompt for re-planning after failed execution |
| `build_executor_prompt(config)` | Prompt for plan step execution |
| `build_kb_query_planner_prompt(config)` | Prompt for KB query decomposition |

All prompts use LangChain `PromptTemplate` (with `{variable}` placeholders) or `ChatPromptTemplate` (with message roles).

**Note:** Template variables use `{var}` syntax — literal curly braces in prompts must be escaped as `{{` and `}}` to avoid `KeyError` in LangChain's `PromptTemplate.format()`.

---

## Agent Response Handler (`helpers/agent_response_handler.py`)

Normalizes raw LangGraph output into a clean API response:
- Extracts final `response` string from `AgentState`
- Collects `tool_calls` list with inputs/outputs
- Formats `reflection` if present
- Returns `{response, tool_calls, reflection, session_id, execution_trace}`

---

## Agent Step Logger (`helpers/agent_logger_service.py`)

Logs every node execution step for debugging/audit:
- Input state snapshot
- Node name
- Output state snapshot
- Duration in ms
- Errors

Writes to `logs/agent_logger_service.log` (rotating).

---

## Memory

Agents use `ConversationBufferMemory` or `ConversationSummaryBufferMemory` depending on `memory_mode`.

- **`structured`** (default): `ConversationSummaryBufferMemory` — summarizes older turns to manage context window
- Short conversations: buffer holds all messages
- Long conversations: older turns get summarized via LLM

`session_id` is used as the memory key — same session_id = same conversation history.

---

## LangSmith Tracing

Set `LANGSMITH_ENABLED=true` + `LANGSMITH_API_KEY` to enable LangSmith tracing for all agent runs. Traces appear in your LangSmith project under the agent name.

Disabled by default to avoid rate limit warnings.

---

## Running the Service

```bash
# Install dependencies
pip install -r requirements.txt

# Start FastAPI server
uvicorn app:app --host 0.0.0.0 --port 8001 --reload

# Docker
docker-compose up AF_langgraph_service
```

---

## Log Files

| Log File | Content |
|----------|---------|
| `logs/rfq_agent.log` | Main agent execution (10MB rotate, 5 backups) |
| `logs/react.log` | ReAct agent steps |
| `logs/planner.log` | Planner agent steps |
| `logs/decision.log` | Decision agent routing |
| `logs/reflex.log` | Reflex supervisor/worker |
| `logs/tool_router.log` | Tool selection decisions |
| `logs/shared_reflection.log` | Reflection loop |
| `logs/agent_logger_service.log` | Step-level I/O |

