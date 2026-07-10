# Complete `/workflow/execute` Execution Flow

**Bot Builder Platform — Deep Technical Reference**  
*Created: June 2026*

---

## Overview

This document traces every function call, file, and service involved when `POST /workflow/execute` is triggered — from the React button click all the way through to the visual update on the canvas. It covers:

- Frontend trigger (two call sites)
- Flask route handler
- WorkflowExecutor parallel vs sequential engine
- GenericAgentNode → AF_langgraph_service
- ToolRouter pre-selection
- RAG pipeline (Knowledge Base)
- LangGraph agent patterns (ReAct / Planner / Reflex / Decision)
- MCP tool calls → AF_mcp_service → stdio subprocess / remote SSE
- WaitNode pause and resume cycle
- Response path back to the canvas

---

## LAYER 1 — Frontend Trigger (jnanic React)

There are **two places** in the frontend that fire this API call.

### Trigger A — Single Node "Run" Button

**File:** `jnanic/src/sections/overview/botWorkFlow/Build-BotFlowContext.js` **line 762**

When the user clicks the play button on an individual node inside the ReactFlow canvas:

```js
// line ~750 — build the payload
const triggerPayload = collectTriggerInputs(node);   // reads node's form fields
const payload = {
  bot_id: resolvedBotId,
  diagram_id,
  nodeId,
  node_id: nodeId,
  node_type: node.type,
  inputData: triggerPayload,
  trigger_data: { [nodeId]: triggerPayload },   // keyed by this node's ID only
  ...workflowSnapshot,   // full nodes + edges JSON from ReactFlow state
};

// line 762 — direct axios call
const res = await axiosInstance.post("/workflow/execute", payload);
```

`axiosInstance` is the configured instance from `jnanic/src/utils/axios.js`. It auto-injects two headers on every request:
- `Authorization: Bearer <token>` — JWT from localStorage
- `X-Tenant-Id: <tenantId>` — subdomain-resolved tenant identifier

### Trigger B — "Run All" Button (Full Workflow)

**File:** `jnanic/src/sections/overview/botWorkFlow/Build-BotFlowContext.js` **line 1371**

```js
// line 1371
const result = await executeWorkflowNode(payload);
```

`executeWorkflowNode` is imported from `jnanic/src/api/workflow.js` line 214:

```js
export const executeWorkflowNode = (payload) =>
  postApi("/workflow/execute", payload);
```

`postApi` calls `axiosInstance.post(...)` — identical transport. The difference is the payload includes **all** trigger nodes, so `trigger_data` has entries for every trigger node in the workflow.

### After the Response Comes Back (Both Triggers)

**File:** `Build-BotFlowContext.js` ~line 770–820

```js
const outputData = res.data;
// { node_outputs: {nodeId: {...}}, status: "completed", ... }

setFlowData(outputData);

setNodes((nds) =>
  nds.map((n) => {
    const nodeOutput = outputData.node_outputs?.[n.id];
    if (nodeOutput) {
      return {
        ...n,
        data: {
          ...n.data,
          executionStatus: nodeOutput.status,   // "completed" | "failed" | "waiting"
          executionOutput: nodeOutput,
        },
      };
    }
    return n;
  })
);
```

Each node on the canvas gets coloured based on its returned `status`. This is pure React state — no second API call.

---

## LAYER 2 — Flask Route Handler (AF_service)

**File:** `AF_master/AF_service/app/routes/workflow_routes.py` **line 108**

```python
@workflow_bp.route("/workflow/execute", methods=["POST"])
@jwt_required()
def execute_workflow():
```

### Step-by-step inside this function:

**1. JWT decode**
`get_jwt_identity()` returns `user_id`; `get_jwt()["tenant_id"]` returns `tenant_id`. Any invalid JWT returns 401.

**2. Parse body**
`data = request.get_json()`. Extracts:
- `bot_id`, `diagram_id`, `nodeId` (optional single-node run)
- `node_type`, `inputData`, `trigger_data`
- `nodes`, `edges` (full ReactFlow diagram snapshot)
- `enable_parallel` (default `True`)
- `max_retries` (default `3`)
- `detailed` (default `True` — return full context)

**3. Load workflow from DB**
Queries `tbl_bot_diagram` for the `diagram_id` owned by this `tenant_id`. If not found returns 404.

**4. Merge trigger_data**
If the request body has `trigger_data`, it is merged with any existing persisted trigger data for the diagram.

**5. Build WorkflowExecutor:**

```python
executor = WorkflowExecutor(
    workflow,
    enable_parallel=data.get('enable_parallel', True),
    max_retries=data.get('max_retries', 3),
)
```

**6. Call `.execute()`:**

```python
result = executor.execute(
    trigger_data=trigger_data,
    return_context=data.get('detailed', True)
)
```

**7. Return response**
Maps the `WorkflowExecutionContext` into JSON and returns HTTP 200.

---

## LAYER 3 — WorkflowExecutor.execute()

**File:** `AF_master/AF_service/engine/workflow_executor.py` **line 902**

```python
def execute(self, trigger_data=None, return_context=True):
```

### 3a. Create DB execution record

```python
self.execution_db_id = self.create_execution_record()
# INSERT INTO tbl_workflow_run (workflow_id, status="running", started_at=now)
```

### 3b. Build the context

```python
context = WorkflowExecutionContext(
    workflow_id=...,
    execution_id=self.execution_db_id,
    node_results={},
    node_outputs={},
    started_at=datetime.utcnow(),
    total_nodes=len(nodes),
    executed_nodes=0,
)
```

### 3c. Route to execution strategy

```python
if len(nodes) == 1:
    self._execute_single_node(nodes[0], trigger_data, context)

elif self.enable_parallel:
    self._execute_parallel_workflow(nodes, edges, trigger_data, context)

else:
    self._execute_sequential_workflow(nodes, edges, trigger_data, context)
```

### 3d. Finalize

```python
self._finalize_execution_in_db(context, "completed")
# UPDATE tbl_workflow_run SET status="completed", completed_at=now, result_json={...}
```

---

## LAYER 4A — Sequential Execution

**File:** `workflow_executor.py` **line 1005** — `_execute_sequential_workflow()`

```
build_graph(nodes, edges)
    → adjacency dict {node_id: [downstream_node_ids]}
compute_dependencies(graph)
    → {node_id: count_of_incoming_edges}
```

Nodes with 0 dependencies go into a `deque` (the ready queue) first — these are your trigger nodes.

### BFS Loop:

```python
while queue:
    node_id = queue.popleft()
    node_def = find_node(nodes, node_id)

    # Collect outputs from all upstream nodes as this node's input
    inputs = self._collect_inputs(node_id, graph, context)

    # Execute the node
    result = self._execute_node_safe(node_def, inputs, context)

    context.node_results[node_id] = result
    context.node_outputs[node_id] = result.output

    if result.status == NodeStatus.COMPLETED:
        context.executed_nodes += 1
        next_nodes = self._get_next_nodes(node_id, result.output, outgoing, nodes)
        for next_node in next_nodes:
            dep_count[next_node] -= 1
            if dep_count[next_node] == 0:
                queue.append(next_node)   # ready to run
    else:
        raise RuntimeError(f"Node {node_id} failed — stopping workflow")
```

**On WaitNode:** If a node raises `WorkflowPausedException`, the exception propagates up, is caught in `execute()`, which saves context to DB and returns `{"status": "waiting", "wait_node_id": "..."}`.

---

## LAYER 4B — Parallel Execution

**File:** `workflow_executor.py` **line 1153** — `_execute_parallel_workflow()`

Uses `ThreadPoolExecutor(max_workers=10)`. Same graph-building as sequential, but nodes run concurrently.

### Initial submission:

```python
futures = {}
for node_id in ready_nodes:
    inputs = self._collect_inputs(node_id, graph, context)
    futures[node_id] = self.executor.submit(
        self._execute_node_wrapper, node_def, inputs, context
    )
```

### Polling loop (100ms between polls):

```python
while futures or ready_nodes:
    # Submit any newly-ready nodes
    for node_id in ready_nodes:
        futures[node_id] = self.executor.submit(...)
    ready_nodes.clear()

    # Check completed futures
    for node_id, future in list(futures.items()):
        if future.done():
            result = future.result()
            context.node_outputs[node_id] = result.output

            for next_node in _get_next_nodes(node_id, ...):
                pending_dependencies[next_node] -= 1
                if pending_dependencies[next_node] == 0:
                    ready_nodes.append(next_node)

            del futures[node_id]
```

### WaitNode in parallel mode:

If any future raises `WorkflowPausedException`:

```python
# Cancel ALL remaining futures
for f in futures.values():
    f.cancel()
futures.clear()

# Recreate ThreadPoolExecutor (clean slate)
self.executor.shutdown(wait=False, cancel_futures=True)
self.executor = ThreadPoolExecutor(max_workers=self.max_workers)

raise  # re-raise to execute()
```

### Trigger nodes with no data:

If a trigger node (e.g. `SlackTriggerNode`) receives no `trigger_data` for this run (because a WhatsApp message arrived, not Slack), it is **skipped** rather than failing the workflow:

```python
NodeClass = NODE_REGISTRY.get(node_type)
is_trigger = getattr(NodeClass, "is_trigger_node", False)
no_trigger_data = not (trigger_data and node_id in trigger_data)
if is_trigger and no_trigger_data:
    completed.add(node_id)
    context.node_outputs[node_id] = {}   # skip silently
```

### On node failure:

```python
context.node_outputs[node_id] = {
    "status": "failed",
    "error": result.error,
    "message": f"Node execution failed: {result.error}",
}
# Cancel all pending futures
for f in futures.values():
    f.cancel()
context.status = "failed"
raise RuntimeError(f"Workflow stopped due to node failure: {node_id}")
```

---

## LAYER 5 — Node Execution: _execute_node_safe()

**File:** `workflow_executor.py` **line 1381**

Called for **every** node. Wrapped in `_execute_node_wrapper()` (line 1372) which catches non-pause exceptions and returns `NodeExecutionResult(status=FAILED)`.

```python
def _execute_node_safe(self, node_def, inputs, context):
    node_type = node_def["type"]
    NodeClass = NODE_REGISTRY.get(node_type)
```

**NODE_REGISTRY** is populated at startup via `load_all_nodes()` which scans `AF_service/nodes/` and imports every file. Each file uses `@register_node("TypeName")` decorator to self-register.

### Retry logic:

- `WaitNode` and any `GenericAgentNode` subclass: `max_retries = 0` (no retry)
- Everything else: uses `self.max_retries` (default 3)

```python
for attempt in range(max_retries + 1):
    try:
        node_instance = NodeClass(node_def, context)
        output = node_instance.execute(inputs)
        return NodeExecutionResult(status=COMPLETED, output=output, ...)
    except WorkflowPausedException:
        raise   # never retry a pause
    except Exception as e:
        if attempt == max_retries:
            return NodeExecutionResult(status=FAILED, error=str(e), ...)
        time.sleep(2 ** attempt)   # exponential backoff: 1s, 2s, 4s
```

### Agent IO logging:

After each node execution, writes a JSONL record to `logs/agent_io_{diagram_id}.jsonl`:

```json
{"agent_name": "...", "node_input": {...}, "agent_parameters": {...}, "agent_output": {...}}
```

### NodeStatus enum values:

| Value | Meaning |
|-------|---------|
| PENDING | Not yet started |
| RUNNING | Currently executing |
| COMPLETED | Finished successfully |
| FAILED | Error occurred |
| SKIPPED | Trigger had no data for this run |
| TIMEOUT | Exceeded time limit |
| WAITING | WaitNode paused execution |

---

## LAYER 6 — GenericAgentNode (AI Agent Nodes)

**File:** `AF_master/AF_service/engine/generic_agent_node.py`

Used by: `GenericAgentNode`, `ResponseAgentNode`, `GreetingAgentNode` (all registered via `@register_node`).

### Step 6a — prepare_task(context)

Resolves the agent's task/prompt by substituting `{placeholder}` variables from upstream node outputs:

```python
task = node_def["data"]["formData"]["task"]
# e.g. "Summarize this: {node_abc.output.text}"

resolved = resolve_field(context, "{node_abc.output.text}")
task = task.replace("{node_abc.output.text}", resolved)

# Unescape {{ -> { and }} -> } so LangChain templates don't error
task = task.replace("{{", "{").replace("}}", "}")

# Append user query if present
if "user_query" in inputs:
    task += f"\n\nUser message: {inputs['user_query']}"
```

### Step 6b — prepare_data(context)

Resolves the `data_mapping` from `formData` — maps upstream outputs into the agent's input dict:

```python
for key, path in data_mapping.items():
    if isinstance(path, list):
        # Multi-source: collect array of values from N upstream paths
        value = [resolve_field(context, p) for p in path]
    else:
        # Single path: e.g. "node_xyz.output.result"
        value = resolve_field(context, path)
    data[key] = value
```

If `pass_all_context=True`, flattens the entire `context.node_outputs` dict into one flat dict and passes it all.

### Fallback query extraction:

If `data_mapping` resolves to `None` for a key like `user_query`, `_extract_fallback_query()` scans candidate paths in priority order:

```python
candidate_paths = [
    ("user_query",),
    ("query",),
    ("message",),
    ("parameters", "user_query"),
    ("parameters", "query"),
    ("parameters", "message"),
]
```

### Step 6c — HTTP POST to AF_langgraph_service

Calls `BaseAgentNode.call_agent(agent_config, task, data)` which sends:

```
POST http://AF_langgraph_service:8001/execute
Content-Type: application/json

{
  "agent_id": "...",
  "message": "<resolved task string>",
  "session_id": "<workflow_run_id>_<node_id>",
  "context": { ...resolved data... }
}
```

---

## LAYER 7 — AF_langgraph_service: /execute

**File:** `AF_master/AF_langgraph_service/app.py`

### Step 7a — ToolRouter pre-selection

If the agent has more than 20 tools (`TOOL_COMPACT_THRESHOLD`), `ToolRouter` is invoked first.

**File:** `AF_master/AF_langgraph_service/tool_router.py`

```python
router = ToolRouter(all_tools, llm)
selected_tools = router.select_tools(query=message)
# Sends to LLM: "From these 40 tools, which are relevant to: '{message}'?"
# LLM returns: {"selected_tools": ["send_gmail", "get_contacts"], "confidence": 0.87}
# If confidence < 0.3: fall back to all tools
# Cache hit: skip LLM call entirely
```

Results are cached in-memory by query string to avoid repeated LLM calls.

### Step 7b — Agent pattern selection

`build_multiagent_graph(agent_config)` picks a pattern based on config or auto-detected complexity:

| Pattern | File | When Used |
|---------|------|-----------|
| ReAct | `multiagents/react/graph.py` | Simple/direct tool use |
| Planner | `multiagents/planner/graph.py` | Multi-step complex tasks |
| Reflex | `multiagents/reflex/graph.py` | Supervisor + parallel workers |
| Decision | `multiagents/decision/graph.py` | Routing/classification queries |

### Step 7c — RAG pipeline (if KB configured)

Before the main agent runs, if `knowledge_bases` is non-empty:

```
[guardrail_node]          check if query passes guardrails
        |
[kb_router_node]          LLM selects which KBs to query
        |
[kb_query_planner_node]   generates optimized sub-queries for each KB
        |
[rag_node]                fetches top-k chunks from Qdrant per sub-query
        |
[llm_extraction_node]     synthesizes relevant facts from chunks
        |
[reflect_node]            (if think_back=True) evaluates answer quality
        |
[make_revision_node]      (if quality insufficient) refines and re-retrieves
        |
    final KB context injected into AgentState.kb_results
```

**Reflection loop:** If `think_back=True`, `reflect_node` evaluates answer quality. If insufficient, `make_revision_node` re-runs retrieval with a refined query. Loops up to `max_reflections` times.

### Step 7d — LangGraph execution

```python
state = AgentState(
    messages=[HumanMessage(content=message)],
    context=context,
    kb_results=kb_results,
    ...
)
final_state = graph.invoke(state)
```

### ReAct graph (most common):

```
reason_node --> tool_node --> reason_node --> ... --> END
```

`reason_node` calls the LLM. When the LLM decides to use a tool, it produces a `ToolCall` message. `tool_node` intercepts it and executes the tool. Results are returned as `ToolMessage` and fed back into `reason_node` for the next reasoning step.

### Planner graph:

```
planner_node --> wave_executor (parallel steps) --> evaluator --> orchestrator
                                                         |
                                                  (replan if failed)
```

### Reflex graph:

```
reflex_supervisor --> worker_executor x N (parallel) --> reflex_aggregator
```

---

## LAYER 8 — MCP Tool Execution (AF_mcp_service)

When the LangGraph agent decides to call an MCP-backed tool (e.g. `send_gmail`):

### Step 8a — Tool invocation from LangGraph

Inside `tool_node`, the tool is a LangChain `Tool` object whose `func` sends:

```
POST http://AF_mcp_service:5006/call_tool
Content-Type: application/json

{
  "tool_name": "send_gmail",
  "parameters": {
    "to": "customer@example.com",
    "subject": "Your Order",
    "body": "..."
  },
  "server_params": {"type": "stdio", "service": "gmail"},
  "tenant_id": "tenant_123",
  "client": "stdio"
}
```

### Step 8b — AF_mcp_service routing

**File:** `AF_master/AF_mcp_service/mcp_routes.py` — `POST /call_tool`

```python
if client == "stdio" or server_params.type == "stdio":
    # Subprocess path
    token_data = load_token_from_db(tenant_id, "Gmail")
    # SELECT token_json FROM tbl_tool_authorization
    # WHERE tenant_id=... AND tool_name='Gmail'

    write_temp_token_file(token_data, "/tmp/gmail_token_<tenant>.json")

    mcp_client.connect({
        "command": "python",
        "args": ["-m", "gmail_service"],
        "env": {"GOOGLE_TOKEN_PATH": "/tmp/gmail_token_<tenant>.json"}
    })

    result = mcp_client.call_tool("send_gmail", parameters)

elif remote_url:
    # SSE/HTTP path
    remote_client = RemoteMCPClient(url=remote_url)
    result = remote_client.call_tool(tool_name, parameters)

elif tool_name.startswith("demo_banking_"):
    # Built-in MongoDB service
    result = demo_banking_service.execute(tool_name, parameters)
```

### Step 8c — Stdio subprocess communication

**File:** `AF_master/AF_mcp_service/mcp_client.py`

The `gmail_service.py` subprocess is already running (spawned at `/connect_mcp` time) and waiting on stdin. The client sends JSON-RPC 2.0:

```json
{
  "jsonrpc": "2.0",
  "method": "tools/call",
  "params": {
    "name": "send_gmail",
    "arguments": {
      "to": "customer@example.com",
      "subject": "Your Order",
      "body": "..."
    }
  },
  "id": 42
}
```

The subprocess executes the Gmail API call using the injected OAuth token and writes back to stdout:

```json
{
  "jsonrpc": "2.0",
  "result": {
    "content": [{"type": "text", "text": "{\"message_id\": \"abc123\"}"}]
  },
  "id": 42
}
```

**Token expiry:** If the Google token is expired, `db_token_loader.py` auto-refreshes it using the stored `refresh_token` before spawning the subprocess.

### Supported MCP integrations:

| Service | File | Tools |
|---------|------|-------|
| Gmail | `gmail_service.py` | `send_gmail`, `read_gmail`, `search_gmail`, `reply_gmail`, `get_gmail_thread` |
| Google Calendar | `calendar_service.py` | `create_event`, `list_events`, `update_event`, `delete_event`, `get_event` |
| Google Sheets | `google_sheets.py` | `read_sheet`, `write_sheet`, `append_row`, `create_sheet`, `list_sheets` |
| HubSpot | `hubspot_service.py` | `get_contacts`, `create_contact`, `update_contact`, `create_deal`, `get_deals`, `send_email` |
| ERPNext | `erpnext_service.py` | ERP operations (create SO, get items, etc.) |
| DemoBanking | built-in | `check_balance`, `transfer_funds`, `get_transactions`, `get_account_info` |

### Step 8d — Return to LangGraph

```
AF_mcp_service -> HTTP 200 -> AF_langgraph_service tool_node
```

The result is wrapped as a `ToolMessage` and appended to `AgentState.messages`. LangGraph transitions back to `reason_node`, which sees the tool output and either calls another tool or produces a final answer.

---

## LAYER 9 — Response Flows Back

```
AF_langgraph_service  ->  HTTP 200  ->  GenericAgentNode (AF_service)
                                              |
                                    agent_response_handler.py normalizes:
                                    {
                                      "response": "I've sent the email...",
                                      "tool_calls": [{"name":"send_gmail","output":{...}}],
                                      "reflection": "...",
                                      "session_id": "...",
                                      "execution_trace": [...]
                                    }
```

GenericAgentNode returns this as its `output` dict. `_execute_node_safe` records:

```python
result = NodeExecutionResult(
    node_id=node_id,
    status=NodeStatus.COMPLETED,
    output={"response": "...", "tool_calls": [...], ...},
    started_at=...,
    completed_at=...,
    duration_ms=...,
)
```

Agent IO log entry is written to `logs/agent_io_<diagram_id>.jsonl`.

The sequential/parallel executor picks up the result, stores it in `context.node_outputs[node_id]`, and moves to the next ready downstream node.

---

## LAYER 10 — WaitNode Pause and Resume

If the workflow hits a `WaitNode` (e.g. "wait for human approval via webhook"):

### Pause:

```python
# WaitNode.execute() in AF_service/nodes/wait_node.py
db.session.add(WaitState(
    workflow_run_id=context.execution_id,
    node_id=self.node_id,
    status="waiting",
    context_snapshot=json.dumps(context.to_dict()),
    webhook_token=generate_token(),
))
db.session.commit()
raise WorkflowPausedException(node_id=self.node_id)
```

`WorkflowPausedException` propagates through `_execute_node_safe` → `_execute_node_wrapper` → parallel/sequential executor → `execute()` → caught at the top level:

```python
except WorkflowPausedException:
    self._finalize_execution_in_db(context, "waiting")
    return {"status": "waiting", "wait_node_id": "..."}
```

### Resume (via webhook):

```
POST /workflow/resume/<webhook_token>
    |
workflow_routes.py finds WaitState by token
    |
WorkflowExecutor.resume_from_wait_state(wait_state_id)
    |   (line 220 in workflow_executor.py)
Atomically updates: status "waiting" -> "resuming"
Restores context from context_snapshot JSON
Calls _resume_execution_from_nodes(context, start_node_id=wait_node_id)
    |
Continues BFS/parallel execution from the node after WaitNode
```

---

## Complete Call Chain (Top-Down Summary)

```
[Browser click]
    |
Build-BotFlowContext.js:762  axiosInstance.post("/workflow/execute", payload)
    | HTTP POST  Authorization: Bearer JWT  X-Tenant-Id: tenant_123
workflow_routes.py:108  execute_workflow()
    JWT decode -> tenant_id
    Load diagram from tbl_bot_diagram
    Build trigger_data
    WorkflowExecutor(workflow, enable_parallel=True, max_retries=3)
    executor.execute(trigger_data)
        |
workflow_executor.py:902  execute()
    create_execution_record() -> INSERT tbl_workflow_run
    WorkflowExecutionContext created
    ---- parallel path --------------------------------------------------
    _execute_parallel_workflow()
        build_graph() -> adjacency dict
        compute_dependencies() -> dep counts
        Submit trigger nodes to ThreadPoolExecutor(10)
        Poll futures, decrement deps, submit newly-ready nodes
        | per node thread:
    _execute_node_wrapper() -> _execute_node_safe()
        NODE_REGISTRY.get(node_type) -> NodeClass
        NodeClass.execute(inputs)
        ---- if GenericAgentNode ----------------------------------------
        generic_agent_node.py
            prepare_task(context)  -> resolve {placeholders}
            prepare_data(context)  -> resolve data_mapping
            BaseAgentNode.call_agent()
                | HTTP POST :8001/execute
        AF_langgraph_service app.py
            ToolRouter.select_tools(query)  [if >20 tools]
                -> LLM call -> {selected_tools, confidence}
            build_multiagent_graph(config) -> StateGraph compiled
            RAG pipeline [if KB configured]:
                guardrail_node
                kb_router_node -> LLM picks KBs
                kb_query_planner_node -> LLM generates sub-queries
                rag_node -> Qdrant vector search top-k
                llm_extraction_node -> synthesize from chunks
                reflect_node -> quality check (if think_back=True)
            graph.invoke(AgentState)
                reason_node -> LLM reasoning -> ToolCall decision
                tool_node -> executes tool
                    | HTTP POST :5006/call_tool
                AF_mcp_service mcp_routes.py
                    load_token_from_db(tenant_id, "Gmail")
                    Spawn gmail_service subprocess (or reuse)
                    JSON-RPC 2.0 via stdin:  tools/call  send_gmail
                    <- JSON-RPC 2.0 via stdout: result
                    <- HTTP 200 {status: "success", result: {...}}
                <- ToolMessage added to AgentState.messages
                reason_node -> sees tool result -> final answer
            agent_response_handler.py -> normalize output
            <- HTTP 200 {response: "...", tool_calls: [...]}
        NodeExecutionResult(COMPLETED, output={...})
        write agent_io log entry
    context.node_outputs[node_id] = output
    downstream deps decremented -> next nodes submitted
    _finalize_execution_in_db(context, "completed")
    <- {node_outputs: {nodeId: {...}}, status: "completed", ...}
workflow_routes.py returns JSON 200
    | HTTP 200
Build-BotFlowContext.js
    setFlowData(outputData)
    setNodes() -> each node gets executionStatus colour on canvas
```

---

## Key Files Quick Reference

| Layer | File | Key Function |
|-------|------|-------------|
| Frontend trigger A | `Build-BotFlowContext.js:762` | inline `axiosInstance.post` |
| Frontend trigger B | `Build-BotFlowContext.js:1371` | `executeWorkflowNode()` |
| API function | `src/api/workflow.js:214` | `executeWorkflowNode()` |
| Axios config | `src/utils/axios.js` | headers auto-inject |
| Flask handler | `workflow_routes.py:108` | `execute_workflow()` |
| Engine entry | `workflow_executor.py:902` | `execute()` |
| Sequential BFS | `workflow_executor.py:1005` | `_execute_sequential_workflow()` |
| Parallel threads | `workflow_executor.py:1153` | `_execute_parallel_workflow()` |
| Node dispatch | `workflow_executor.py:1381` | `_execute_node_safe()` |
| AI agent node | `generic_agent_node.py` | `prepare_task()`, `prepare_data()` |
| AI service | `AF_langgraph_service/app.py` | `POST /execute` |
| Tool pre-filter | `tool_router.py` | `ToolRouter.select_tools()` |
| MCP gateway | `AF_mcp_service/mcp_routes.py` | `POST /call_tool` |
| Token fetch | `AF_mcp_service/db_token_loader.py` | `load_token_from_db()` |
| WaitNode resume | `workflow_executor.py:220` | `resume_from_wait_state()` |

---

*Bot Builder Platform — Developer Handover Documentation*  
*Document 06 of 06*

