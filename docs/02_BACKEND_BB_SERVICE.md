# Backend Documentation — AF_service (Main Flask API)

## Overview

**AF_service** is the core backend for the Bot Builder platform. It handles all business logic: user/tenant management, bot lifecycle, knowledge bases, workflow execution, agent CRUD, subscriptions, billing, and more.

- **Framework:** Flask (Python 3.10+)
- **Database:** PostgreSQL (via SQLAlchemy ORM + Flask-Migrate/Alembic)
- **Vector DB:** Qdrant (knowledge base embeddings)
- **Auth:** Flask-JWT-Extended (Bearer tokens, 1-day expiry)
- **Entry point:** `run.py`
- **Default port:** 5000

---

## Directory Structure

```
AF_service/
├── run.py                     # App factory, middleware, CORS, blueprint registration
├── app/
│   ├── app.py                 # Google Calendar utility (separate mini Flask app)
│   ├── __init__.py
│   ├── config.py              # DB config, settings
│   ├── models.py              # SQLAlchemy models (all tables)
│   ├── utils.py               # Shared helper functions
│   ├── middleware/
│   │   └── api_key_auth.py    # API key middleware (for external bot embed)
│   └── routes/
│       ├── __init__.py        # api_blueprint factory (imports all sub-blueprints)
│       ├── user_routes.py
│       ├── tenant_routes.py
│       ├── custom_bot_routes.py
│       ├── new_routes/
│       │   └── custom_bot_routes.py    # /custom_bot_new endpoints
│       ├── agent_routes.py             # New agent wizard API
│       ├── langgraph_agent_routes.py   # LangGraph proxy
│       ├── knowledge_base_routes.py
│       ├── kb_build_routes.py          # Async KB build jobs
│       ├── workflow_routes.py
│       ├── bot_diagrams_routes.py
│       ├── tool_routes.py
│       ├── auth_tools.py               # OAuth tool credentials
│       ├── mcp_tools.py                # MCP tool management
│       ├── mcp_agent_tools.py
│       ├── multi_agentic_system_routes.py
│       ├── base_agents_routes.py
│       ├── superadmin_bot_template_routes.py
│       ├── webhook_routes.py
│       └── ... (many more)
├── engine/
│   ├── workflow_executor.py    # Core workflow graph engine
│   ├── load_nodes.py           # Auto-discover node types
│   ├── langgraph_urls.py       # URLs for calling AF_langgraph_service
│   ├── registry.py             # NODE_REGISTRY singleton
│   ├── cache_service_hybrid.py # Hybrid cache (memory + DB)
│   ├── graph_utils.py          # Topology sort, graph helpers
│   ├── base_node.py            # BaseNode abstract class
│   ├── base_agent_node.py      # Agent node base
│   └── generic_agent_node.py   # GenericAgentNode implementation
├── nodes/                      # All workflow node implementations
│   ├── chat_trigger_node.py
│   ├── manual_trigger_node.py
│   ├── gmail_trigger_node.py
│   ├── whatsapp_trigger_node.py
│   ├── slack_trigger_node.py
│   ├── decision_agent.py
│   ├── set_node.py
│   ├── switch_node.py
│   ├── loop_node.py
│   ├── wait_node.py
│   ├── pdf_extractor_node.py
│   ├── textsplitter_node.py
│   ├── export_node.py
│   ├── Iteratorstart_node.py
│   ├── Iteratorend_node.py
│   ├── whatsapp_send_message_node.py
│   ├── whatsapp_send_and_wait_node.py
│   ├── whatsapp_send_template_node.py
│   ├── slack_send_message_node.py
│   ├── slack_send_and_wait_node.py
│   ├── gmail_trigger_node.py
│   └── ...
├── migrations/                 # Alembic SQL migrations
│   └── *.sql                   # Manual SQL migration files
├── logs/                       # Per-node rotating log files
├── tests/                      # Pytest test suite
└── requirements.txt
```

---

## Startup & Configuration

**Entry point:** `run.py`

### Key Configurations (from `.env` / `env.production`)

| Variable | Description |
|----------|-------------|
| `SQLALCHEMY_DATABASE_URI` | PostgreSQL DSN — `postgresql+psycopg2://user:pass@host/db_botbuilder` |
| `JWT_SECRET_KEY` | Secret for JWT signing |
| `SECRET_KEY` | Flask session secret |
| `BASE_URL` | Public URL (e.g. `https://api.jnanic.com`) |
| `QDRANT_URL` | Qdrant vector DB URL (default `http://localhost:6333`) |
| `LANGGRAPH_SERVICE_URL` | URL of AF_langgraph_service |
| `AF_SERVICE_URL` | Public URL of this service (used by langgraph to call back) |
| `OPENAI_API_KEY` | Default OpenAI key for embeddings/KB |
| `OPENAI_EMBEDDING_MODEL` | Default embedding model |
| `SESSION_COOKIE_SECURE` | `true` in production (HTTPS only) |
| `MAX_CONTENT_LENGTH` | Set to `None` (no upload size limit) |

### CORS Origins
Allowed: `localhost:3000`, `localhost:3001`, `localhost:5173`, `jnanic.com` subdomains, and the production domain.

### Middleware
- `ProxyFix` — handles `X-Forwarded-For` headers from nginx
- `api_key_auth` — allows `?api_key=` query param auth for chatbot embeds

---

## Database Models (Key Tables)

All defined in `app/models.py`. Database: `db_botbuilder` (PostgreSQL).

| Model | Table | Description |
|-------|-------|-------------|
| `LoginUser` | `tbl_login_user` | Users (tenant members + superadmin) |
| `Tenant` | `tbl_tenant` | Tenant organizations |
| `SuperAdmin` | `tbl_super_admin` | Superadmin accounts |
| `CustomBot` | `tbl_custom_bot` / `tbl_custom_bot_new` | Bot records |
| `Agent` | `tbl_agent` | AI agent records |
| `AgentVersion` | `tbl_agent_version` | Agent version history for rollback |
| `KnowledgeBase` | `tbl_knowledge_base` | KB metadata |
| `LLM` | `tbl_llm` | LLM config per agent/bot |
| `EmbeddingModel` | `tbl_embedding_model` | Embedding model config |
| `SystemLLM` | `tbl_system_llm` | Platform-level LLM defaults |
| `SystemEmbeddingModel` | `tbl_system_embedding_model` | Platform-level embedding defaults |
| `Tools` | `tbl_tools` | Available tools |
| `McpAgentTools` | `tbl_mcp_agent_tools` | MCP tool↔agent bindings |
| `Conversation` | `tbl_conversation` | Chat history records |
| `WorkflowRun` | `tbl_workflow_run` | Workflow execution records |
| `WorkflowWaitState` | `tbl_workflow_wait_state` | Paused workflow states (for WaitNode) |
| `BotPlan` | `tbl_bot_plan` | Subscription plan definitions |
| `TenantSubscription` | `tbl_tenant_subscription` | Tenant → plan binding |
| `BaseAgent` | `tbl_base_agent` | Greeting/base agent configs |
| `SupplierDetails` | `tbl_supplier_details` | Supplier info (RFQ use case) |
| `tbl_tool_authorization` | — | OAuth tokens per tenant per tool |

---

## API Blueprint Map

All routes are registered under a single `api_blueprint` in `app/routes/__init__.py`.

| URL Prefix | Blueprint | File |
|------------|-----------|------|
| `/tenant` | `tenant_blueprint` | `tenant_routes.py` |
| `/user` | `user_blueprint` | `user_routes.py` |
| `/roles` | `role_blueprint` | `role_routes.py` |
| `/custom_bot` | `custom_bot_blueprint` | `custom_bot_routes.py` |
| `/custom_bot_new` | `custom_bot_blueprint_new` | `new_routes/custom_bot_routes.py` |
| `/agents` | `agents_blueprint` | `agent_routes.py` |
| `/agents/import` | `agent_import_blueprint` | `agent_import_routes.py` |
| `/agent` | `agent_blueprint` | `langgraph_agent_routes.py` |
| `/knowledge_base` | `knowledge_base_blueprint` | `knowledge_base_routes.py` |
| `/builds` | `kb_build_blueprint` | `kb_build_routes.py` |
| `/workflow` | `workflow_blueprint` | `workflow_routes.py` |
| `/workflow_agent` | `workflow_agent_bp` | `workflow_agent_routes.py` |
| `/bot_diagram` | `bot_diagram_blueprint` | `bot_diagrams_routes.py` |
| `/tools` | `tools_blueprint` | `tool_routes.py` |
| `/tool` | `tool_blueprint` | `get_tool_credentials_routes.py` |
| `/auth_tools` | `authTool_blueprint` | `auth_tools.py` |
| `/related_tools` | `related_tools_blueprint` | `related_tools.py` |
| `/mcp_tools` | `mcp_blueprint` | `mcp_tools.py` |
| `/mcp_agent_tools` | `mcp_agents_blueprint` | `mcp_agent_tools.py` |
| `/multi_agents` | `multi_agents_blueprint` | `multi_agentic_system_routes.py` |
| `/local_tool` | `local_tool_blueprint` | `local_tool_routes.py` |
| `/base_agents`, `/base_agent` | `base_agent_blueprint` | `base_agents_routes.py` |
| `/base_llm` | `base_llm_blueprint` | `base_llm_routes.py` |
| `/llm` | `llm_blueprint` | `llm_routes.py` |
| `/embedding_model` | `embedding_model_blueprint` | `embedding_model_routes.py` |
| `/bot-plan` | `bot_plan_blueprint` | `bot_plan_routes.py` |
| `/subscription` | `subscription_blueprint` | `subscription_routes.py` |
| `/plans` | `plans_subscription` | `plans_routes.py` |
| `/billing` | `billing_info` | `billing_routes.py` |
| `/dashboard` | `dashboard_blueprint` | `dashboard_routes.py` |
| `/chat-history` | `chat_history_blueprint` | `chathistory_routes.py` |
| `/bot_template` | `bot_template_blueprint` | `superadmin_bot_template_routes.py` |
| `/system_llm` | `system_llm_blueprint` | `system_llm_routes.py` |
| `/system_embedding_model` | `system_embedding_model_blueprint` | `system_embedding_model_routes.py` |
| `/super_admin` | `super_admin_blueprint` | `super_admin_routes.py` |
| `/contact_us` | `contact_us_blueprint` | `contact_us_routes.py` |
| `/rfq` | `rfq_blueprint` | `rfq_blueprint.py` |
| `/rfq/webhook` | `rfq_webhook_blueprint` | `rfq_webhook_routes.py` |
| `/suppliers` | `suppliers_blueprint` | `supplier_details.py` |
| `/supplier` | `supplier_bp` | `supplier_bp.py` |
| `(root)` | `webhook_bp` | `webhook_routes.py` |
| `(root)` | `superadmin_prebuilt` | prebuilt superadmin routes |
| `(root)` | `tenant_prebuilt` | prebuilt tenant import routes |

---

## Route Reference

### Authentication (`/user`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/user/login` | Login — returns JWT `access_token` |
| POST | `/user/register` | Register new user under a tenant |
| GET | `/user/details` | Get current user profile |
| POST | `/user/forgot-password` | Send password reset email |
| POST | `/reset-password/change` | Reset password with token |
| GET | `/user/list` | List users for a tenant (admin) |
| DELETE | `/user/delete/:id` | Delete user |

### Bots — New API (`/custom_bot_new`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/custom_bot_new/` | List bots (paginated; `?page`, `?per_page`, `?bot_status`, `?channel`, `?date_from`, `?date_to`) |
| GET | `/custom_bot_new/dashboard/analytics` | Dashboard analytics (total bots, live bots, messages, users) |
| PUT | `/custom_bot_new/:bot_id` | Update bot config |
| DELETE | `/custom_bot_new/delete/:bot_id` | Soft-delete bot |

### Bots — Classic API (`/custom_bot`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/custom_bot/create` | Create new bot (step 1: name, channel, avatar) |
| GET | `/custom_bot/` | List bots |
| PUT | `/custom_bot/update/:bot_id` | Update bot |
| PATCH | `/custom_bot/update-status/:bot_id` | Change bot status (`Draft`/`Created`/`Live`/`Paused`) |
| DELETE | `/custom_bot/delete/:bot_id` | Delete bot |
| GET | `/custom_bot/get_recent_bot_id` | Get last created bot ID |
| GET | `/custom_bot/bot-names` | Quick name list (for dropdowns) |
| PATCH | `/custom_bot/update-knowledge-base/:bot_id` | Assign KB(s) to bot |
| POST | `/custom_bot/update_features/:bot_id` | Toggle feature flags |
| POST | `/custom_bot/save-customize/:bot_id` | Save UI theme / colors |
| GET | `/custom_bot/get-customize/:instance_id` | Get chatbot theme config |
| POST | `/custom_bot/save-static-greeting/:bot_id` | Set greeting message |
| GET | `/custom_bot/recent-running-bots` | Recently active bots |
| GET | `/custom_bot/resolve-instance/:instance_id` | Resolve embed instance → bot config |
| GET | `/custom_bot/JnanicChatbotJs.js` | Serve chatbot embed JS |
| GET | `/custom_bot/JnanicChatbotCss.css` | Serve chatbot embed CSS |
| GET | `/custom_bot/dropdown-data` | Form dropdown data |

### Agents (`/agents`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/agents/` | List agents (paginated, filterable) |
| GET | `/agents/get-all` | List all agents (admin view) |
| POST | `/agents/create` | Create agent (wizard step 1) |
| GET | `/agents/:id` | Get agent detail |
| PATCH | `/agents/:id/overview` | Update name/description |
| PATCH | `/agents/:id/ai-config` | Set LLM provider/model |
| GET/PATCH | `/agents/:id/behaviour` | Behaviour & tone settings |
| GET/PATCH | `/agents/:id/guardrails` | Guardrail settings |
| GET/PATCH | `/agents/:id/knowledge-base` | Assign KBs |
| PATCH | `/agents/:id/publish` | Set agent Live |
| POST | `/agents/deploy/:id` | Deploy agent |
| POST | `/agents/rollback/:id/:version_id` | Roll back to previous version |
| POST | `/agents/chat/:id` | Chat with agent (sync) |
| POST | `/agents/stream/:key` | Chat with agent (SSE streaming) |
| GET | `/agents/info/:key` | Public agent info by API key |
| GET | `/agents/dashboard/analytics` | Agent dashboard stats |
| GET/POST | `/agents/agent_kb/:id` | KB management for agent |
| DELETE | `/agents/agent_kb/:id/:kb_id` | Remove KB from agent |
| DELETE | `/agents/delete/:id` | Delete agent |

### Knowledge Base (`/knowledge_base`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/knowledge_base/register` | Create KB (sync, small files) |
| GET | `/knowledge_base/` | List KBs for tenant |
| GET | `/knowledge_base/:kb_id` | Get single KB |
| POST | `/knowledge_base/update/:kb_id` | Update KB metadata |
| DELETE | `/knowledge_base/delete/:kb_id` | Delete KB |
| GET | `/knowledge_base/kb/:bot_id` | KBs for a specific bot |
| POST | `/knowledge_base/bulk-url-upload` | Crawl/upload multiple URLs |
| POST | `/knowledge_base/test-url` | Test URL crawl before saving |

### KB Build Jobs (`/builds`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/builds/register-async` | Start async KB build (returns `task_id`) |
| GET | `/builds/:task_id` | Poll build status (`pending`→`running`→`completed`/`failed`) |
| GET | `/builds/:task_id/chunks` | View indexed chunks |
| POST | `/builds/:task_id/cancel` | Cancel running build |
| POST | `/builds/:task_id/retry` | Retry failed build |
| POST | `/builds/update-async/:kb_id` | Async update existing KB |
| DELETE | `/builds/delete-async/:kb_id` | Async delete (with Qdrant cleanup) |
| DELETE | `/builds/delete-all` | Delete all KBs for tenant |

### Workflow Execution (`/workflow`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/workflow/execute` | Execute a workflow JSON (sync) |
| GET | `/workflow/runs` | List workflow run history |
| GET | `/workflow/runs/:run_id/logs` | Logs for a run |
| GET | `/workflow/runs/latest` | Latest run for a diagram |
| GET | `/workflow/logs` | Filterable workflow logs |
| GET | `/workflow/logs/node` | Per-node log entries |
| GET | `/workflow/logs/agent_node` | Agent node I/O logs |
| POST | `/workflow/agent-logs` | Query agent logs |
| POST | `/workflow/test/agent_node` | Test an agent node directly |
| POST | `/workflow/test/decision_router` | Test decision routing |
| POST | `/workflow/test/set_node` | Test set/variable nodes |
| POST | `/workflow/test/gmail_trigger` | Test Gmail trigger |
| GET | `/workflow/agents/:agent_id/input` | Get agent input schema |

### Workflow Diagrams (`/bot_diagram`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/bot_diagram/get_diagram/:bot_id` | Get diagram for a bot |
| POST | `bot_diagram/save_diagram` | Save/update diagram JSON |
| GET | `/bot_diagram/diagrams` | List all diagrams (paginated) |
| GET | `/bot_diagram/diagram/:id` | Get diagram by ID |
| PUT | `/bot_diagram/diagram/:id/status` | Update diagram status |
| POST | `/bot_diagram/diagram/:id/live` | Make diagram live |
| DELETE | `/bot_diagram/diagram/:id` | Delete diagram |
| PUT | `/bot_diagram/update_diagram_name/:id` | Rename diagram |
| POST | `/bot_diagram/:bot_id/initialize-workflow` | Initialize new workflow for bot |
| GET | `/bot_diagram/node-logs` | Node-level logs |

### LangGraph Proxy (`/agent`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/agent/decision_agent` | Proxy to AF_langgraph_service decision agent |
| POST | `/agent/create_agent` | Proxy to AF_langgraph_service create agent |
| POST | `/agent/execute` | Proxy generic agent execution |
| GET | `/agent/health` | Health check |

### Tools (`/tools`, `/tool`, `/auth_tools`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/tools/` | List local tools (with optional search) |
| GET | `/tool/:tool_name/credentials` | Fetch stored OAuth credentials for tool |
| PUT/POST | `/tool/:tool_name/credentials` | Save/update tool credentials |
| GET | `/auth_tools/user/tools` | List user's connected tools |
| POST | `/auth_tools/tool_type` | Save tool type |
| GET | `/multi_agents/oauth2callback/hubspot` | HubSpot OAuth callback |
| GET | `/multi_agents/oauth2callback/google` | Google OAuth callback |
| GET | `/multi_agents/mcp/oauth2callback/google` | Google OAuth callback for MCP |

### MCP Tools (`/mcp_tools`, `/mcp_agent_tools`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/mcp_tools/` | List MCP tool configs |
| POST | `/mcp_tools/connect` | Connect MCP server |
| POST | `/mcp_tools/connect_external` | Connect external MCP server |
| GET | `/mcp_tools/tools` | List tools from connected MCP |
| POST | `/mcp_agent_tools/` | Create MCP tool binding for agent |
| GET | `/mcp_agent_tools/:agent_id` | List MCP tools for an agent |
| DELETE | `/mcp_agent_tools/:agent_id` | Remove MCP tool from agent |

### Webhooks (`/webhook`, `/webhooks`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/webhook/:trigger_node_id` | Generic webhook — resumes paused workflow |
| GET/POST | `/webhook/whatsapp/:trigger_node_id` | WhatsApp Business webhook |
| GET/POST | `/webhook/slack/:trigger_node_id` | Slack webhook |
| GET | `/webhook/:trigger_node_id/info` | Webhook registration info |
| GET | `/webhooks/:bot_id` | List webhooks for a bot |

### Subscriptions & Billing

| Method | Path | Description |
|--------|------|-------------|
| POST | `/subscription/register` | Create tenant subscription |
| PUT | `/subscription/update/:id` | Update subscription |
| GET | `/subscription/:tenant_id` | Get subscription |
| DELETE | `/subscription/delete/:id` | Delete subscription |
| GET | `/subscription/check_limit/agent` | Check agent creation limit |
| GET | `/subscription/check_limit/bot` | Check bot creation limit |
| GET | `/bot-plan/` | List plans |
| POST | `/bot-plan/register` | Create plan |
| PUT | `/bot-plan/update` | Update plan |
| DELETE | `/bot-plan` | Delete plan |
| PUT | `/bot-plan/update-status` | Toggle plan status |
| GET | `/billing/all-invoices` | All invoices (superadmin) |
| GET | `/plans/` | List subscription plans for checkout |

### Bot Templates (`/bot_template`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/bot_template/` | List all templates |
| POST | `/bot_template/` | Create template from a bot |
| GET | `/bot_template/:id` | Template detail |
| DELETE | `/bot_template/:id` | Delete template |
| PUT | `/bot_template/status/:id` | Toggle active/inactive |
| GET | `/bot_template/superadmin/bots` | List superadmin bots usable as templates |

### Dashboard (`/dashboard`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/dashboard/` | Dashboard stats (bots, agents, messages, users) |

### Tenant (`/tenant`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/tenant/` | List tenants (superadmin) |
| POST | `/tenant/create` | Create tenant |
| PUT | `/tenant/update/:id` | Update tenant |
| DELETE | `/tenant/delete/:id` | Delete tenant |

### Base Agents (`/base_agent`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/base_agent/greeting-agent` | Get greeting agent config |
| POST | `/base_agent/create` | Create base agent |
| GET | `/base_agent/` | List base agents |

### Standalone Routes (`/`)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Health check |
| GET | `/` | Root |
| GET | `/authorize` | Google OAuth authorize redirect |
| GET | `/oauth2callback` | Google OAuth callback |
| GET | `/media/:filename` | Serve uploaded media files |
| POST | `/webhook/receive` | Generic webhook receiver |

---

## Workflow Engine (`engine/`)

### WorkflowExecutor (`engine/workflow_executor.py`)

The core execution engine for visual workflow diagrams.

**Execution Modes:**
- **Sequential:** Topological BFS — nodes run one at a time in dependency order
- **Parallel (default):** `ThreadPoolExecutor` (up to 10 workers) — nodes run concurrently where dependencies allow

**Execution Flow:**
1. Load workflow JSON (`{nodes: [], edges: []}`)
2. Build directed graph with `build_dag()`
3. Find trigger node(s)
4. Run `execute_workflow()` in sequential or parallel mode
5. For each node: call `node.execute(inputs)` with retry (exponential backoff, max 3 retries)
6. Store results in `WorkflowRun` DB record
7. On completion: emit run summary with per-node results

**Cache:** `HybridCacheService` skips deterministic nodes that already ran with the same inputs (in-memory + DB layer).

**Retry Policy:**
- Default: up to 3 retries, 2s initial backoff, 2x multiplier
- WaitNode and agent nodes: NOT retried

**WaitNode Resume Pattern:**
1. Workflow hits a `WaitNode` → saves state to `WorkflowWaitState` table (status: `waiting`)
2. External event arrives at `POST /webhook/<trigger_node_id>`
3. AF_service atomically claims wait state (`waiting` → `resuming`)
4. Restores execution context from DB and resumes downstream nodes

### Node Registry (`engine/load_nodes.py`, `engine/registry.py`)

Nodes are auto-discovered on startup:
```python
load_all_nodes()  # scans nodes/ package, runs @register_node decorators
```
All nodes are available in `NODE_REGISTRY` singleton dict: `{node_type: NodeClass}`.

### Available Node Types

| Node | Type | Description |
|------|------|-------------|
| `ChatTriggerNode` | trigger | Triggered by chat message |
| `ManualTriggerNode` | trigger | Manual/API trigger |
| `GmailTriggerNode` | trigger | Triggered by new Gmail |
| `WhatsAppTriggerNode` | trigger | WhatsApp Business message |
| `SlackTriggerNode` | trigger | Slack message |
| `GenericAgentNode` | ai | Calls AF_langgraph_service to run AI |
| `DecisionAgentNode` | ai | AI-powered routing decision |
| `DecisionRouterNode` | control | Rule-based routing |
| `SwitchNode` | control | Multi-branch switch |
| `ConditionNode` | control | Boolean condition gate |
| `SetNode` | data | Set/transform variables |
| `LoopNode` | control | Iterate over list |
| `IteratorStartNode` | control | Start of iterator block |
| `IteratorEndNode` | control | End of iterator block |
| `WaitNode` | control | Pause workflow; resume via webhook |
| `PdfExtractorNode` | data | Extract text from PDF |
| `TextSplitterNode` | data | Split text into chunks |
| `ExportNode` | data | Export data (CSV/JSON) |
| `WhatsAppSendMessageNode` | action | Send WhatsApp message |
| `WhatsAppSendAndWaitNode` | action | Send WhatsApp + wait reply |
| `WhatsAppSendTemplateNode` | action | Send WhatsApp template |
| `SlackSendMessageNode` | action | Send Slack message |
| `SlackSendAndWaitNode` | action | Send Slack + wait reply |

### Inter-Service URLs (`engine/langgraph_urls.py`)

| Variable | URL | Purpose |
|----------|-----|---------|
| `LANGGRAPH_ANALYZE_URL` | `{LANGGRAPH_SERVICE_URL}/analyze_task_parameters` | Analyze agent task parameters |
| `CREATE_AGENT_URL` | `{LANGGRAPH_SERVICE_URL}/create_agent` | Create LangGraph agent |
| `DECISION_AGENT_URL` | `{LANGGRAPH_SERVICE_URL}/decision_agent` | Run decision agent |
| `GMAIL_CREDENTIALS_URL` | `{AF_SERVICE_URL}/tool/Gmail/credentials` | Fetch Gmail tokens |

---

## Knowledge Base Processing

### Supported Content Types
- **PDF:** PyMuPDF (`fitz`)
- **DOCX:** python-docx
- **URLs:** Recursive crawl with dedup (`urlsplit` normalization)
- **CSV/Excel:** pandas
- **Bulk URLs:** `POST /knowledge_base/bulk-url-upload`

### Vector Store
- **Engine:** Qdrant at `QDRANT_URL`
- **Collection naming:** one collection per KB (`kb_{kb_id}`)
- **Embedding model:** `text-embedding-3-large` (OpenAI default)
- Custom embedding model configurable per tenant (`tbl_embedding_model`)

### Build Pipeline (Async)
1. `POST /builds/register-async` → creates `KbBuildTask` record (`status: pending`)
2. Background thread picks up task
3. Fetches content (file read or URL crawl)
4. Splits into chunks (RecursiveCharacterTextSplitter)
5. Embeds chunks via OpenAI API
6. Upserts into Qdrant collection
7. Updates task status to `completed` or `failed`
8. Frontend polls `GET /builds/:task_id` for status

---

## Running the Service

```bash
# Install dependencies
pip install -r requirements.txt

# Run development server
python run.py

# Run with gunicorn (production)
gunicorn -w 4 -b 0.0.0.0:5000 run:app

# Docker
docker-compose up AF_service
```

### Database Setup
```bash
# Apply migrations
flask db upgrade

# Or run SQL migrations directly
psql db_botbuilder < migrations/*.sql

# Seed initial data
psql db_botbuilder < seed_data.sql
```

---

## Logging

Each node type writes its own rotating log file in `logs/`:
- `logs/workflow_executor.log` — execution engine
- `logs/custom-bot.log` — bot API
- `logs/knowledge-base-routes.log` — KB operations
- `logs/<NodeType>.log` — per-node logs (e.g. `logs/ChatTriggerNode.log`)
- `logs/agent_node_io/diagram_<id>.log` — JSONL per-diagram agent I/O

---

## Testing

```bash
# Run tests
pytest tests/

# Test files:
# tests/test_routes.py        - API endpoint integration tests
# tests/test_models.py        - DB model unit tests
# tests/test_business_logic.py - Business logic tests
# tests/test_helpers.py       - Utility function tests
```

