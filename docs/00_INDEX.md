# Bot Builder Platform — Developer Handover Documentation

## Document Index

This folder contains comprehensive technical documentation for the Bot Builder platform. Use this as your starting point for understanding the system.

---

## Documents

| # | Document | What It Covers |
|---|----------|---------------|
| 1 | [Frontend — jnanic](01_FRONTEND_JNANIC.md) | React admin dashboard: directory structure, auth, API layer, navigation (all sidebar items), page routes, all API functions with endpoints, components, env vars |
| 2 | [Backend — AF_service](02_BACKEND_AF_SERVICE.md) | Main Flask API: all routes grouped by blueprint, database models, workflow engine internals, node types, KB processing pipeline, inter-service URLs |
| 3 | [Backend — AF_langgraph_service](03_BACKEND_LANGGRAPH_SERVICE.md) | AI agent engine: FastAPI routes, agent architecture (ReAct/Planner/Reflex/Decision), RAG pipeline, tool routing, data models, multi-agent orchestration |
| 4 | [Backend — AF_mcp_service](04_BACKEND_MCP_SERVICE.md) | MCP tool gateway: all routes, supported integrations (Gmail/Calendar/HubSpot/ERPNext/Sheets), OAuth flows, token management, stdio vs remote clients |
| 5 | [Bot, Agent & Workflow Flows](05_BOT_AGENT_WORKFLOW_FLOWS.md) | Step-by-step API call sequences for: Bot creation (6 steps), Agent creation (7 steps), Workflow building, KB creation, Tools connection, Deploy & Publish |
| 6 | [Deployment Guide](DEPLOYMENT_GUIDE.md) | Docker Compose setup, Nginx reverse proxy config, SSL/HTTPS, env vars, DB restore, firewall, backups, production checklist for jnanic + AF_master |

---

## System Architecture (Quick Reference)

```
User (Browser)
    │
    ▼ HTTPS + JWT Bearer + X-Tenant-Id header
[jnanic — React SPA]                          port 3000
    │
    ▼ REST API
[AF_service — Flask]                          port 5000
    │  ├── PostgreSQL (db_botbuilder)          relational data
    │  └── Qdrant                             vector embeddings
    │
    ▼ HTTP POST (internal)
[AF_langgraph_service — FastAPI]              port 8001
    │  LangGraph AI agents (ReAct, Planner, Reflex, Decision)
    │
    ▼ HTTP POST /call_tool (internal)
[AF_mcp_service — FastAPI]                   port 5006
       ├── stdio → Gmail, Calendar, Sheets, HubSpot, ERPNext
       ├── SSE/HTTP → External MCP servers
       └── built-in → DemoBanking (MongoDB)
```

---

## Tenant Dashboard Sidebar

| Section | Items |
|---------|-------|
| BUILD & ORCHESTRATE | My Bots, Workflows, Agents, Knowledge Base, Tools & Connectors, Models (LLM) |
| DEPLOY & MONITOR | Collaborator, Channels, Analytics, Build Status |
| ACCOUNT | Subscription & Billing, Logout |

## Superadmin Dashboard Sidebar

| Items |
|-------|
| Dashboards, All Invoice, Subscription Plans, Tenant Management, Bot Templates, Prebuilt Agents, Logout |

---

## Key File Locations

| What | Where |
|------|-------|
| Frontend source | `jnanic/src/` |
| All API endpoint map | `jnanic/src/utils/axios.js` (endpoints object) |
| Sidebar nav config | `jnanic/src/layouts/dashboard/config-navigation.js` |
| Route paths | `jnanic/src/routes/paths.js` |
| Main Flask app | `AF_master/AF_service/run.py` |
| All Flask blueprints | `AF_master/AF_service/app/routes/__init__.py` |
| DB models | `AF_master/AF_service/app/models.py` |
| Workflow engine | `AF_master/AF_service/engine/workflow_executor.py` |
| Workflow nodes | `AF_master/AF_service/nodes/` |
| LangGraph AI service | `AF_master/AF_langgraph_service/app.py` |
| Agent models | `AF_master/AF_langgraph_service/models.py` |
| Tool router | `AF_master/AF_langgraph_service/tool_router.py` |
| MCP gateway | `AF_master/AF_mcp_service/mcp_routes.py` |
| Docker compose | `AF_master/docker-compose.yml` |
| DB dump | `AF_master/db_botbuilder.dump` |
| Seed data | `AF_master/seed_data.sql` |

---

## Getting Started (New Developer)

1. **Read** [01_FRONTEND_JNANIC.md](01_FRONTEND_JNANIC.md) — understand the UI and all API calls it makes
2. **Read** [02_BACKEND_AF_SERVICE.md](02_BACKEND_AF_SERVICE.md) — understand the main API server
3. **Read** [05_BOT_AGENT_WORKFLOW_FLOWS.md](05_BOT_AGENT_WORKFLOW_FLOWS.md) — trace through the full creation flow for any feature
4. **Read** [03_BACKEND_LANGGRAPH_SERVICE.md](03_BACKEND_LANGGRAPH_SERVICE.md) — only if working on AI/agent logic
5. **Read** [04_BACKEND_MCP_SERVICE.md](04_BACKEND_MCP_SERVICE.md) — only if working on tool integrations

### Quick Setup

```bash
# 1. Copy env files
cp AF_service/.env.example AF_service/.env
cp AF_langgraph_service/.env.example AF_langgraph_service/.env
cp AF_mcp_service/.env.example AF_mcp_service/.env

# 2. Start all services
docker-compose up -d

# 3. Setup database
psql db_botbuilder < seed_data.sql

# 4. Frontend
cd jnanic && npm install && npm start
```

---

*Documentation created: June 2026*

