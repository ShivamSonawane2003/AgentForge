# Backend Documentation — AF_mcp_service (MCP Tool Gateway)

## Overview

**AF_mcp_service** is the Model Context Protocol (MCP) gateway. It acts as a broker between the AI agents and external tool servers. Instead of each agent calling external APIs directly, all external tool calls are proxied through this service, which handles authentication, connection management, and protocol translation.

- **Framework:** FastAPI (Python 3.10+)
- **Protocol:** MCP (Model Context Protocol) — JSON-RPC 2.0 over stdio or SSE/HTTP
- **Called by:** AF_langgraph_service (to execute tool calls)
- **Default port:** 5006

---

## Directory Structure

```
AF_mcp_service/
├── mcp_server.py           # FastAPI app entry point
├── mcp_routes.py           # All route handlers
├── mcp_config.py           # Config + environment
├── mcp_client.py           # Stdio MCP client (subprocess management)
├── remote_mcp_client.py    # Remote SSE/HTTP MCP client
├── db_token_loader.py      # Fetches OAuth tokens from PostgreSQL
├── hubspot_oauth.py        # HubSpot OAuth flow
├── hubspot_service.py      # HubSpot MCP server wrapper
├── gmail_service.py        # Gmail MCP server wrapper
├── calendar_service.py     # Google Calendar MCP server wrapper
├── google_sheets.py        # Google Sheets MCP server wrapper
├── erpnext_service.py      # ERPNext MCP server wrapper
├── webhook_service.py      # Webhook MCP server
├── seed_demo_mongo.py      # Seed demo MongoDB for banking scenario
├── mcp_server.json         # MCP server registry config
├── .env.example            # Environment variable template
├── env.production          # Production env vars
├── Dockerfile
└── requirements.txt
```

---

## Configuration

### Key Environment Variables

| Variable | Description |
|----------|-------------|
| `AF_SERVICE_URL` | URL of AF_service (for credential lookups) |
| `POSTGRES_HOST` | PostgreSQL host |
| `POSTGRES_DB` | Database name (`db_botbuilder`) |
| `POSTGRES_USER` | DB user |
| `POSTGRES_PASSWORD` | DB password |
| `MONGO_URI` | MongoDB URI (for demo banking) |
| `OPENAI_API_KEY` | For LLM-based parameter enrichment |
| `MCP_SERVER_PORT` | This service's port (default 5006) |
| `GOOGLE_CLIENT_ID` | Google OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | Google OAuth client secret |
| `HUBSPOT_CLIENT_ID` | HubSpot OAuth client ID |
| `HUBSPOT_CLIENT_SECRET` | HubSpot OAuth client secret |

---

## FastAPI Routes (`mcp_routes.py`)

### `GET /status`
Check connection state and list first 10 available tools from the currently connected MCP server.

**Response:**
```json
{
  "connected": true,
  "tools": [{"name": "send_gmail", "description": "..."}, ...]
}
```

---

### `POST /connect_mcp`
Connect to one or more MCP servers. Returns grouped tools by category.

**Request:**
```json
{
  "mcpServers": {
    "gmail": {
      "command": "python",
      "args": ["-m", "gmail_service"],
      "env": {"GOOGLE_TOKEN": "..."}
    }
  },
  "tenant_id": "tenant_123"
}
```

**Connection types:**
- **stdio:** Starts a subprocess running the MCP server. Client communicates via stdin/stdout JSON-RPC.
- **remote (SSE/HTTP):** Sends a probe-connect to discover available tools then disconnects until tool execution.

**Response:**
```json
{
  "status": "connected",
  "tools": {
    "Gmail": ["send_gmail", "read_gmail", "search_gmail"],
    "Calendar": ["create_event", "list_events"]
  }
}
```

---

### `POST /call_tool`
Execute a specific tool. The main endpoint called by AF_langgraph_service during agent execution.

**Request:**
```json
{
  "tool_name": "send_gmail",
  "parameters": {
    "to": "user@example.com",
    "subject": "Hello",
    "body": "..."
  },
  "server_params": {
    "type": "stdio",
    "service": "gmail"
  },
  "tenant_id": "tenant_123",
  "client": "stdio"
}
```

**Routing logic:**
1. If `client == "stdio"` or `server_params.type == "stdio"` → uses subprocess MCP client
2. If remote URL provided → creates ephemeral SSE connection, calls tool, disconnects
3. If tool is `demo_banking_*` → routes to built-in DemoBanking service (MongoDB-backed)

**Pre-call processing:**
- **Token injection:** Fetches OAuth token from `tbl_tool_authorization` table for the `tenant_id` + service name. Writes to temp file or env var before spawning subprocess.
- **Parameter normalization:** JSON-decodes stringified params, auto-fills Google Flights date fields, extracts dates from natural language.
- **LLM enrichment (remote tools):** For remote MCP tools, if parameters are incomplete, sends to LLM to fill missing values from the conversation context.

**Response:**
```json
{
  "status": "success",
  "result": {"message_id": "abc123", "thread_id": "..."},
  "tool_name": "send_gmail"
}
```

---

### `GET /list_tools`
List all available tools from the currently connected stdio MCP client.

**Response:**
```json
{
  "tools": [
    {"name": "send_gmail", "description": "...", "inputSchema": {...}},
    ...
  ]
}
```

---

### `POST /shutdown`
Gracefully disconnect the stdio MCP subprocess client.

---

### `POST /disconnect_remote`
Tear down a remote (SSE/HTTP) MCP session.

---

### `POST /disconnect_local`
Tear down the stdio MCP subprocess.

---

### `GET /hubspot/oauth/callback`
HubSpot OAuth 2.0 callback handler.

**Query params:** `?code=<auth_code>`  
**Flow:**
1. Exchanges `code` for `access_token` + `refresh_token` via HubSpot token endpoint
2. Saves tokens to `tbl_tool_authorization` for the tenant
3. Redirects back to frontend with success confirmation

---

## Supported Integrations

### Local (stdio subprocess) MCP Servers

| Service | File | Tools |
|---------|------|-------|
| Gmail | `gmail_service.py` | `send_gmail`, `read_gmail`, `search_gmail`, `reply_gmail`, `get_gmail_thread` |
| Google Calendar | `calendar_service.py` | `create_event`, `list_events`, `update_event`, `delete_event`, `get_event` |
| Google Sheets | `google_sheets.py` | `read_sheet`, `write_sheet`, `append_row`, `create_sheet`, `list_sheets` |
| HubSpot | `hubspot_service.py` | `get_contacts`, `create_contact`, `update_contact`, `create_deal`, `get_deals`, `send_email` |
| ERPNext | `erpnext_service.py` | ERP operations (create SO, get items, etc.) |
| Webhook | `webhook_service.py` | `send_webhook` |

### Remote (SSE/HTTP) MCP Servers

Any MCP-compliant HTTP server can be connected. Common examples:
- **SerpAPI:** Web search tool (auto-auth from URL token parameter)
- **Custom servers:** Any `POST /call_tool` compatible endpoint

### Built-in Services

| Service | Description |
|---------|-------------|
| DemoBanking | MongoDB-backed fake banking API for demos. Tools: `check_balance`, `transfer_funds`, `get_transactions`, `get_account_info` |
| Hospital | Hospital sandbox integration |
| Databricks | Databricks SQL tools |
| PostgreSQL | Direct SQL query tools |

---

## MCP Client Architecture

### Stdio Client (`mcp_client.py`)

Manages a persistent subprocess:
1. On `connect_mcp`: spawns `python -m <service>` as a subprocess
2. Communication: JSON-RPC 2.0 over subprocess stdin/stdout
3. Requests have: `{"jsonrpc": "2.0", "method": "tools/call", "params": {...}, "id": <n>}`
4. Responses parsed from stdout
5. One subprocess per active MCP session (not per call)

**Token injection before subprocess start:**
```python
token_data = load_token_from_db(tenant_id, "Gmail")
write_temp_token_file(token_data, "/tmp/gmail_token.json")
env = {"GOOGLE_TOKEN_PATH": "/tmp/gmail_token.json"}
subprocess.Popen(["python", "-m", "gmail_service"], env=env)
```

### Remote Client (`remote_mcp_client.py`)

Creates short-lived SSE connections per tool call:
1. Connect to `{mcp_url}/sse`
2. Send tool call via SSE message
3. Wait for response event
4. Disconnect immediately after

For tool discovery (connect phase), probes the server and returns tool list without staying connected.

---

## Token Management (`db_token_loader.py`)

Fetches OAuth tokens from the PostgreSQL `tbl_tool_authorization` table:

```sql
SELECT token_json
FROM tbl_tool_authorization
WHERE tenant_id = :tenant_id
  AND tool_name = :tool_name
  AND del_flag = 0
ORDER BY created_at DESC
LIMIT 1;
```

**Token refresh:** If the fetched Google token is expired, automatically refreshes using the stored `refresh_token` before returning.

**HubSpot tokens:** Stored in `tbl_tool_authorization` with `tool_name = "HubSpot"`. Injected to `/app/hubspot_token.json` before each HubSpot MCP subprocess call.

---

## MCP Server Registry (`mcp_server.json`)

Stores the list of configured MCP servers and their startup params. Loaded at service startup to know which servers are available for connection.

```json
{
  "gmail": {
    "command": "python",
    "args": ["-m", "gmail_service"],
    "description": "Gmail MCP Server"
  },
  "calendar": {
    "command": "python",
    "args": ["-m", "calendar_service"],
    "description": "Google Calendar MCP Server"
  }
}
```

---

## Parameter Enrichment

When calling remote MCP tools, parameters may be incomplete. The service uses an LLM to fill gaps:

1. Receives `{tool_name, parameters, conversation_context}`
2. Sends to OpenAI with structured prompt: "Fill in the missing parameters for this tool call based on the conversation"
3. Returns complete parameter dict
4. Proceeds with tool call

This prevents failures when the agent LLM forgot to extract a required parameter.

---

## HubSpot OAuth Flow

1. Frontend redirects user to: `https://app.hubspot.com/oauth/authorize?client_id=...&redirect_uri=...&scope=...`
2. User approves → HubSpot redirects to: `GET /hubspot/oauth/callback?code=<code>`
3. `mcp_routes.py` exchanges code for tokens via HubSpot token endpoint
4. Tokens saved to `tbl_tool_authorization` for the tenant
5. Future HubSpot MCP calls use stored tokens automatically

---

## Google OAuth Flow

1. Frontend calls `GET /multi_agents/oauth2callback/google?code=<code>&scope=<scope>` (on AF_service)
2. AF_service exchanges code via Google token endpoint
3. Tokens saved to `tbl_tool_authorization` with `tool_name = "Gmail"` or `"Calendar"` depending on scope
4. Future calls fetch token from DB and inject into subprocess env

---

## Running the Service

```bash
# Install dependencies
pip install -r requirements.txt

# Start server
uvicorn mcp_server:app --host 0.0.0.0 --port 5006 --reload

# Docker
docker-compose up AF_mcp_service
```

---

## Log Files

| File | Content |
|------|---------|
| `mcp_server.log` | Service startup + request logs |
| `mcp_client.log` | Stdio subprocess communication |
| `mcp_jsonrpc.log` | Raw JSON-RPC message trace |

---

## Error Handling

| Scenario | Behavior |
|----------|----------|
| Token expired (Google) | Auto-refresh before call |
| Subprocess crash | Re-spawn on next call attempt |
| Remote server timeout | Returns error with `status: "error"` |
| Missing required params | LLM enrichment attempt, then error if still incomplete |
| HubSpot rate limit | Returns 429 error with retry-after header |
| Unknown tool name | Returns 404 with available tools list |

