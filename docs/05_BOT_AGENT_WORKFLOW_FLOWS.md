# Bot, Agent & Workflow — Creation, Deployment & Publishing Flows

This document covers the **end-to-end API call sequence** for every major creation flow in the platform, from the moment a user clicks "Create" through to a live, deployed resource.

---

## 1. BOT CREATION FLOW (6-Step Wizard)

### Overview

Bots are created through a 6-step guided wizard in the frontend (`/bot/guided-approach-*`). Each step calls the API and saves progress. The `completed_step` integer in the DB tracks how far the user has gotten so the wizard can resume from the correct step.

### Step 0 — Open "New Bot" (before wizard)

**Frontend:** User clicks "New Bot" button on the `/bot` page.  
**Action:** Opens Step 1. Bot is NOT created yet at this point.

Bot templates are loaded first:
```
GET /bot_template/
→ Returns list of active bot templates
→ User selects a template (or "Custom Bot")
```

---

### Step 1 — Bot Identity (`guided-approach-start.js`)

**Creates the bot record in the database.**

```
POST /custom_bot/create
Body: {
  "bot_name": "Support Bot",
  "channel": "Website",          // Website | WhatsApp | Slack | API
  "avatar": "<base64 or URL>",
  "template_id": 3               // optional — if created from a template
}

Response: {
  "bot_id": 42,
  "completed_step": 1
}
```

**On success:**
- `bot_id` is saved to `sessionStorage.bot_id`
- `completed_step = 1` is saved to `sessionStorage.completed_step`
- User is navigated to Step 2

---

### Step 2 — Bot Configuration (`guided-approach-second.js`)

**Saves basic bot settings.**

```
PUT /custom_bot/update/<bot_id>
Body: {
  "bot_description": "Handles customer support queries",
  "purpose": "Support",
  "language": "English",
  "completed_step": 2
}

Response: { "success": true, "completed_step": 2 }
```

---

### Step 3 — Workflow Assignment (`guided-approach-three.js`)

**Assigns a workflow diagram to the bot OR initializes a new one.**

#### If creating a new workflow:
```
POST /bot_diagram/<bot_id>/initialize-workflow
Body: {
  "bot_id": 42,
  "workflow_name": "Support Flow"
}

Response: {
  "diagram_id": 18,
  "workflow_name": "Support Flow"
}
```
`diagram_id` → saved to `sessionStorage.workflow_id`

#### If selecting existing workflow:
```
GET /bot_diagram/get_diagram/<bot_id>
→ Returns existing diagram_id for the bot
```

Then update bot:
```
PUT /custom_bot/update/<bot_id>
Body: {
  "diagram_id": 18,
  "completed_step": 3
}
```

---

### Step 4 — Knowledge Base Assignment (`guided-approach-kb.js`)

**Assigns one or more Knowledge Bases to the bot.**

List available KBs first:
```
GET /knowledge_base/
→ Returns all KBs for the tenant
```

Then assign:
```
PATCH /custom_bot/update-knowledge-base/<bot_id>
Body: {
  "knowledge_base_ids": [1, 5],
  "completed_step": 4
}

Response: { "success": true }
```

---

### Step 5 — AI Configuration (`guided-approach-ai-config.js`)

**Configures the LLM for this bot.**

Load available LLMs first:
```
GET /llm/
→ Returns configured LLM providers for the tenant
```

Save AI config:
```
PUT /custom_bot/update/<bot_id>
Body: {
  "llm_id": 3,                   // LLM configuration ID
  "llm_provider": "openai",
  "llm_model": "gpt-4o",
  "temperature": 0.7,
  "completed_step": 5
}

Response: { "success": true }
```

---

### Step 6 — Deploy & Publish (`guided-approach-sixth.js`)

**Sets the bot to "Live" status.**

```
PATCH /custom_bot/update-status/<bot_id>
Body: {
  "status": "Live",
  "completed_step": 6
}

Response: { "success": true, "status": "Live" }
```

**Additional optional calls at this step:**

Save UI customization:
```
POST /custom_bot/save-customize/<bot_id>
Body: {
  "primary_color": "#3B82F6",
  "chat_bubble_color": "#fff",
  "font_family": "Inter",
  "logo_url": "...",
  "bot_avatar_url": "..."
}
```

Save greeting message:
```
POST /custom_bot/save-static-greeting/<bot_id>
Body: {
  "greeting": "Hi! How can I help you today?"
}
```

Get embed code:
```
GET /custom_bot/get-customize/<instance_id>
→ Returns embed snippet: <script src="https://api.jnanic.com/custom_bot/JnanicChatbotJs.js">
```

---

### Bot Status Lifecycle

```
(not yet created)
      ↓
   [Draft]       ← After step 1 (bot_id created)
      ↓
   [Created]     ← After step 3 (workflow assigned)
      ↓
   [Live]        ← After step 6 (publish)
      ↕
   [Paused]      ← Can pause/resume at any time
```

### Step Guard (useStepGuard.js)

The frontend hook `useStepGuard` reads `sessionStorage.completed_step` on every page load and redirects the user back to the first incomplete step. This prevents skipping steps. When editing an existing bot, `getBotPersonalization(botId)` is called first to load `completed_step` from the API and write it to sessionStorage.

---

## 2. AGENT CREATION FLOW (7-Step Wizard)

### Overview

Agents are AI assistants (not bots). They have their own wizard at `/agents/create`. Each step PATCHes the agent record. Deployment is the final step.

---

### Step 1 — Configure (Basic Info)

**Creates the agent record.**

```
POST /agents/create
Body: {
  "agent_name": "Sales Assistant",
  "agent_description": "Helps qualify leads",
  "agent_role": "Sales",
  "agent_status": "Draft"
}

Response: {
  "agent_id": 7,
  "agent_name": "Sales Assistant"
}
```

`agent_id` saved to sessionStorage.

---

### Step 2 — Customize (Identity & Persona)

```
PATCH /agents/<agent_id>/overview
Body: {
  "agent_name": "Sales Assistant",
  "agent_description": "Helps qualify leads and schedule demos",
  "persona": "Professional and friendly",
  "avatar": "<url or base64>"
}
```

---

### Step 3 — AI Config (LLM Selection)

Load available LLMs:
```
GET /llm/
→ Returns tenant's configured LLM providers
```

Save:
```
PATCH /agents/<agent_id>/ai-config
Body: {
  "llm_provider": "openai",
  "llm_model": "gpt-4o",
  "llm_api_key": "sk-...",     // optional if using platform key
  "temperature": 0.7,
  "max_tokens": 2048
}
```

---

### Step 4 — Behaviour

```
PATCH /agents/<agent_id>/behaviour
Body: {
  "tone": "professional",       // professional | friendly | formal | casual
  "response_style": "concise",  // concise | detailed | balanced
  "language": "English",
  "fallback_message": "I'm not sure about that. Let me transfer you to a human."
}
```

---

### Step 5 — Conversation

```
PATCH /agents/<agent_id>/conversation
Body: {
  "greeting": "Hi! I'm your Sales Assistant. How can I help?",
  "farewell": "Thanks for chatting! Have a great day.",
  "max_turns": 20,
  "memory_mode": "structured"
}
```

---

### Step 6 — Knowledge Base

List available KBs:
```
GET /knowledge_base/
```

Assign KB:
```
PATCH /agents/<agent_id>/knowledge-base
Body: {
  "knowledge_base_ids": [2, 4]
}
```

Or via dedicated endpoint:
```
POST /agents/agent_kb/<agent_id>
Body: {
  "kb_id": 2
}
```

---

### Step 7 — Guardrails

```
PATCH /agents/<agent_id>/guardrails
Body: {
  "no_financial_advice": true,
  "no_medical_advice": false,
  "no_legal_advice": true,
  "no_competitor_mentions": true,
  "no_personal_data": false,
  "no_price_negotiations": false,
  "response_behaviour": "escalate_to_human",
  "response_length": "moderate"
}
```

---

### Deploy Agent (Publish)

```
PATCH /agents/<agent_id>/publish
Body: {
  "agent_status": "Live"
}

Response: {
  "agent_id": 7,
  "status": "Live",
  "api_key": "ag_xxxxxxxxxxxx"   // API key for external access
}
```

**After publishing:**
- Agent is accessible via `POST /agents/chat/<agent_id>`
- Or streaming via `POST /agents/stream/<api_key>`
- Public info at `GET /agents/info/<api_key>`

---

### Agent Status Lifecycle

```
[Draft]
   ↓
[Created]      ← step-by-step wizard completion
   ↓
[Live]         ← after /publish
   ↕
[Paused]       ← can pause/resume
```

---

### Rollback to Previous Version

```
POST /agents/rollback/<agent_id>/<version_id>
→ Reverts agent config to the specified version from tbl_agent_version
```

---

### Testing Agent Before Publishing

Chat test:
```
POST /agents/chat/<agent_id>
Body: { "message": "What products do you offer?" }

Response: {
  "response": "We offer...",
  "tool_calls": [],
  "session_id": "test_session_1"
}
```

---

## 3. WORKFLOW BUILDER FLOW

### Overview

Workflows are visual node graphs. The canvas is at `/workflows/:diagram_id`. Workflows are stored as JSON (`{nodes: [], edges: []}`) in the `tbl_bot_diagram` table.

---

### Create New Workflow (from Workflows list page)

```
POST /bot_diagram/<bot_id>/initialize-workflow
Body: {
  "bot_id": 42,
  "workflow_name": "Lead Qualification Flow"
}

Response: {
  "diagram_id": 23,
  "workflow_name": "Lead Qualification Flow"
}
```

Navigates to `/workflows/23` (canvas editor).

---

### Open Existing Workflow

```
GET /bot_diagram/diagram/<diagram_id>
→ Returns full diagram JSON with nodes and edges

Response: {
  "diagram_id": 23,
  "workflow_name": "Lead Qualification Flow",
  "status": "Draft",
  "data": {
    "nodes": [...],
    "edges": [...]
  }
}
```

---

### Save Workflow (auto-save on every change)

```
POST bot_diagram/save_diagram
Body: {
  "diagram_id": 23,
  "bot_id": 42,
  "workflow_name": "Lead Qualification Flow",
  "data": {
    "nodes": [
      {
        "id": "node_1",
        "type": "ChatTriggerNode",
        "data": { "label": "Chat Trigger", "config": {} },
        "position": { "x": 100, "y": 100 }
      },
      {
        "id": "node_2",
        "type": "GenericAgentNode",
        "data": { "label": "AI Agent", "agent_id": 7, "config": {} },
        "position": { "x": 300, "y": 100 }
      }
    ],
    "edges": [
      { "id": "e1-2", "source": "node_1", "target": "node_2" }
    ]
  }
}
```

---

### Rename Workflow

```
PUT /bot_diagram/update_diagram_name/<diagram_id>
Body: { "workflow_name": "New Name" }
```

---

### List All Workflows

```
GET /bot_diagram/diagrams?page=1&limit=10&channel=Website&status=Draft
```

---

### Delete Workflow

```
DELETE /bot_diagram/diagram/<diagram_id>
```

---

### Publish Workflow (Make Live)

```
POST /bot_diagram/diagram/<diagram_id>/live

Response: { "status": "Live", "diagram_id": 23 }
```

Or update status:
```
PUT /bot_diagram/diagram/<diagram_id>/status
Body: { "status": "Live" }
```

---

### Execute Workflow Manually (Test Run)

```
POST /workflow/execute
Body: {
  "diagram_id": 23,
  "bot_id": 42,
  "trigger_data": {
    "message": "Hello",
    "user_id": "test_user"
  }
}

Response: {
  "execution_id": "exec_abc123",
  "status": "completed",
  "results": {
    "node_1": { "status": "completed", "output": {...} },
    "node_2": { "status": "completed", "output": {"response": "..."} }
  }
}
```

---

### View Workflow Logs

Node-level logs:
```
GET /workflow/logs/node?bot_id=42&diagram_id=23&node_id=node_2
→ Returns per-node execution log entries
```

Execution history:
```
GET /workflow/runs?diagram_id=23
→ Returns list of past workflow run records
```

---

### Webhook Trigger Workflows

For webhook-triggered workflows, the trigger node registers a unique URL:
```
GET /webhook/<trigger_node_id>/info
→ Returns the webhook URL to paste in external service:
{
  "webhook_url": "https://api.jnanic.com/webhook/abc-node-id-123"
}
```

When the external service fires the webhook:
```
POST /webhook/<trigger_node_id>
Body: { ...event payload... }
→ Starts workflow execution from that trigger node
```

---

### WhatsApp / Slack Trigger Workflows

Register in WhatsApp Business or Slack:
```
GET /webhook/<trigger_node_id>/info → get the URL
POST /webhook/whatsapp/<trigger_node_id>  ← WhatsApp fires this
POST /webhook/slack/<trigger_node_id>     ← Slack fires this
```

---

## 4. KNOWLEDGE BASE FLOW

### Create KB (async — recommended)

```
POST /builds/register-async
Content-Type: multipart/form-data
Body:
  - file: <PDF, DOCX, CSV file>          // optional
  - url: "https://docs.example.com"      // optional  
  - kb_name: "Product Documentation"
  - description: "All product docs"
  - chunk_size: 500
  - chunk_overlap: 50

Response: {
  "task_id": "task_xyz789",
  "status": "pending"
}
```

Poll for status:
```
GET /builds/task_xyz789
→ { "status": "running", "progress": 45, "chunks_processed": 23 }
→ { "status": "completed", "kb_id": 9, "total_chunks": 52 }
```

The frontend KB build status page (`/build-status`) polls this endpoint and shows progress.

---

### Update KB (async)

```
POST /builds/update-async/<kb_id>
Content-Type: multipart/form-data
Body: (same fields as create)

Response: { "task_id": "task_abc456" }
```

---

### Delete KB (async)

```
DELETE /builds/delete-async/<kb_id>
→ Removes KB record + Qdrant collection + all chunks

Response: { "task_id": "task_del789" }
```

---

### Assign KB to Bot

```
PATCH /custom_bot/update-knowledge-base/<bot_id>
Body: { "knowledge_base_ids": [9] }
```

### Assign KB to Agent

```
PATCH /agents/<agent_id>/knowledge-base
Body: { "knowledge_base_ids": [9] }
```

---

## 5. TOOLS & CONNECTORS FLOW

### View Available Tools

```
GET /tools/
→ Returns list of local tools (Calendar, Gmail, etc.)

GET /mcp_tools/tools
→ Returns tools from connected MCP servers
```

### Connect Google Tools (OAuth)

1. Frontend calls OAuth initiation (redirects to Google):
```
GET /multi_agents/oauth2callback/google
→ Redirects user to Google OAuth consent page
```

2. User approves → Google redirects back with `?code=...`
3. AF_service exchanges code for tokens → saves to `tbl_tool_authorization`
4. Tool appears in connected tools list:
```
GET /auth_tools/user/tools
→ [{ "tool_name": "Gmail", "connected": true, "expires_at": "..." }]
```

### Connect HubSpot (OAuth)

Similar OAuth flow but handled via AF_mcp_service:
```
GET /hubspot/oauth/callback?code=...   ← HubSpot redirects here
→ Tokens saved to tbl_tool_authorization
```

### Connect MCP Server

```
POST /mcp_tools/connect
Body: {
  "mcp_url": "https://my-mcp-server.com",
  "server_type": "remote",      // "remote" | "stdio"
  "name": "My Custom Tools",
  "tenant_id": "tenant_123"
}

Response: {
  "status": "connected",
  "tools": { "Custom": ["tool_a", "tool_b"] }
}
```

Save MCP config for an agent:
```
POST /mcp_tools/list   (or saveMCP in frontend)
Body: {
  "agent_id": 7,
  "mcp_config": {...}
}
```

### Assign Tool to Agent

```
POST /mcp_agent_tools/
Body: {
  "agent_id": 7,
  "tool_name": "send_gmail",
  "mcp_server": "gmail",
  "server_params": { "type": "stdio", "service": "gmail" }
}
```

---

## 6. SUPERADMIN FLOWS

### Create Bot Template (from existing bot)

```
POST /bot_template/
Body: {
  "bot_id": 42,                        // source bot
  "template_name": "Support Bot Template",
  "template_description": "Pre-configured support bot"
}

Response: { "template_id": 5 }
```

Toggle template visibility:
```
PUT /bot_template/status/<template_id>
Body: { "status": "Active" }    // or "Inactive"
```

### Import Prebuilt Agent

```
GET /superadmin/prebuilt/agents
→ Returns list of prebuilt agent packages

GET /superadmin/prebuilt/agents/<agent_id>
→ Returns full agent definition with tools, KB configs, prompts
```

Tenant imports a prebuilt agent:
```
POST /superadmin/prebuilt/import
Body: { "agent_id": "<prebuilt_agent_id>" }
→ Creates a new Agent record in the tenant's account
```

### Manage Subscription Plans

```
POST /bot-plan/register
Body: {
  "plan_name": "Pro",
  "max_bots": 10,
  "max_agents": 20,
  "max_messages_per_month": 50000,
  "price_monthly": 99.00
}
```

---

## 7. SYSTEM ARCHITECTURE SUMMARY

```
User (Browser)
    │
    ▼ HTTPS + JWT Bearer + X-Tenant-Id
[jnanic — React SPA :3000]
    │
    ▼ REST API calls
[AF_service — Flask :5000]
    │
    ├── PostgreSQL (db_botbuilder)     ← all relational data
    ├── Qdrant (:6333)                 ← vector embeddings
    │
    │ POST /create_agent, /execute, /decision_agent
    ▼
[AF_langgraph_service — FastAPI :8001]
    │
    │ POST /call_tool
    ▼
[AF_mcp_service — FastAPI :5006]
    │
    ├── stdio subprocess → Gmail MCP server
    ├── stdio subprocess → Calendar MCP server
    ├── stdio subprocess → HubSpot MCP server
    ├── stdio subprocess → ERPNext MCP server
    ├── SSE/HTTP → external remote MCP servers
    └── built-in → DemoBanking (MongoDB)
```

---

## 8. COMMON ENVIRONMENT VARIABLES (across all services)

| Variable | AF_service | AF_langgraph | AF_mcp |
|----------|-----------|--------------|--------|
| `POSTGRES_*` / `SQLALCHEMY_DATABASE_URI` | ✅ | — | ✅ |
| `QDRANT_URL` | ✅ | ✅ | — |
| `OPENAI_API_KEY` | ✅ | ✅ | ✅ |
| `ANTHROPIC_API_KEY` | — | ✅ | — |
| `JWT_SECRET_KEY` | ✅ | — | — |
| `LANGGRAPH_SERVICE_URL` | ✅ | — | — |
| `AF_SERVICE_URL` | — | ✅ | ✅ |
| `MCP_SERVICE_URL` | — | ✅ | — |
| `REACT_APP_HOST_API` | — | — | — |

---

## 9. DOCKER COMPOSE SERVICES

Defined in `docker-compose.yml`:

| Service | Image/Build | Port | Description |
|---------|-------------|------|-------------|
| `AF_service` | `./AF_service` | 5000 | Main Flask API |
| `AF_langgraph_service` | `./AF_langgraph_service` | 8001 | AI Agent engine |
| `AF_mcp_service` | `./AF_mcp_service` | 5006 | MCP tool gateway |
| `AF_frontend` | `./AF_frontend` | 3000 | React frontend (nginx) |
| `postgres` | `postgres:15` | 5432 | PostgreSQL DB |
| `qdrant` | `qdrant/qdrant` | 6333 | Vector DB |

Start all services:
```bash
docker-compose up -d
```

GPU variant (for local embeddings):
```bash
docker-compose -f docker-compose.gpu.yml up -d
```

---

## 10. QUICK REFERENCE — KEY API ENDPOINTS

| Action | Method | Endpoint |
|--------|--------|----------|
| Login | POST | `/user/login` |
| Create Bot | POST | `/custom_bot/create` |
| List Bots | GET | `/custom_bot_new/` |
| Update Bot | PUT | `/custom_bot/update/:id` |
| Publish Bot | PATCH | `/custom_bot/update-status/:id` |
| Create Agent | POST | `/agents/create` |
| Publish Agent | PATCH | `/agents/:id/publish` |
| Chat with Agent | POST | `/agents/chat/:id` |
| Create KB | POST | `/builds/register-async` |
| KB Build Status | GET | `/builds/:task_id` |
| Save Workflow | POST | `bot_diagram/save_diagram` |
| Execute Workflow | POST | `/workflow/execute` |
| Workflow Logs | GET | `/workflow/logs/node` |
| Connect MCP | POST | `/mcp_tools/connect` |
| List Tools | GET | `/tools/` |
| Bot Analytics | GET | `/custom_bot_new/dashboard/analytics` |
| Agent Analytics | GET | `/agents/dashboard/analytics` |
| Dashboard Stats | GET | `/dashboard/` |

