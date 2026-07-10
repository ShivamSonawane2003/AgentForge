# Frontend Documentation — jnanic (React Admin Dashboard)

## Overview

**jnanic** is the React-based admin dashboard for the Bot Builder platform. It is a single-page application (SPA) built on top of Material UI (MUI) v5 with React Router v6.

- **Framework:** React 18, CRA with CRACO override
- **UI Library:** Material UI v5 + Tailwind CSS
- **State Management:** Redux Toolkit + SWR (server-state)
- **Auth:** JWT — token stored in `localStorage` as `accessToken`
- **HTTP Client:** Axios (with request interceptors for auth + tenant headers)
- **Build:** `craco build` / `npm run build`

---

## Directory Structure

```
jnanic/
├── src/
│   ├── api/                   # API call functions (one file per domain)
│   ├── auth/                  # JWT auth context, guard, hooks
│   ├── components/            # Shared/reusable UI components
│   ├── hooks/                 # Custom React hooks
│   ├── layouts/
│   │   └── dashboard/         # Dashboard shell (sidebar nav, header)
│   ├── pages/                 # Page entry points (thin, import sections)
│   ├── redux/                 # Redux store + slices
│   ├── routes/
│   │   ├── paths.js           # All route path constants
│   │   └── sections/          # Route definitions per role
│   ├── sections/
│   │   ├── overview/          # Tenant-side features (bot, agent, workflow…)
│   │   └── superadmin/        # Superadmin-only pages
│   ├── theme/                 # MUI theme overrides, palette, typography
│   └── utils/
│       ├── axios.js           # Axios instance + endpoint map
│       └── tenant.js          # Tenant ID resolution from subdomain
└── public/                    # Static assets, embed JS/CSS
```

---

## Authentication

| Flow | Description |
|------|-------------|
| Login | `POST /user/login` → returns `access_token` → stored in `localStorage.accessToken` |
| Register | `POST /user/register` |
| Forgot password | `POST /user/forgot-password` |
| Reset password | `POST /reset-password/change` |
| Token refresh | JWT is 1-day lived; on expiry user is redirected to login |
| Superadmin login | `POST /superAdmin/login` — separate flow, separate session |

**Auth Context:** `src/auth/context/jwt/auth-context.js`  
**Auth Guard:** `src/auth/guard/auth-guard.js` — wraps all dashboard routes  
**Hooks:** `useAuthContext()` returns `{ user, login, logout, register }`

### Request Headers (auto-injected by Axios interceptor)
```
Authorization: Bearer <accessToken>
X-Tenant-Id: <tenantId>
tenant_id: <tenantId>
```
Tenant ID is resolved from the subdomain via `getTenantId()` in `src/utils/tenant.js`.

---

## API Layer (`src/utils/axios.js`)

All HTTP calls use the shared `axiosInstance` with `HOST_API` (from `REACT_APP_HOST_API` env var) as base URL.

### Helper Functions
| Function | Description |
|----------|-------------|
| `getApi(url, config)` | Axios GET, returns `res.data` |
| `postApi(url, data, config)` | Axios POST |
| `putApi(url, data, config)` | Axios PUT |
| `deleteApi(url, config)` | Axios DELETE |
| `fetcher(args)` | SWR-compatible fetcher |

### Endpoint Map (from `src/utils/axios.js`)
```js
customBot:   { list, analytics, delate }
auth:        { me, login, register }
admin:       { agents }
dashboard:   { home }
workflow:    { nodeLogs, getDiagram, saveDiagram, getDiagramById,
               getAllDiagrams, updateStatus, deleteDiagram, makeLive, updateDiagramName }
tenant:      { list }
botTemplate: { list, create, delete, updateStatus, detail, superAdminBots }
subscription:{ list, create, update, delete, status }
prebuilt:    { list, agents, agentDetail }
invoice:     { list }
mcp:         { list, connect, connectExternal }
tools:       { saveType }
```

---

## Dashboard Layout & Navigation

### Layout Files
| File | Purpose |
|------|---------|
| `layouts/dashboard/layout.js` | Main shell — nav + header + outlet |
| `layouts/dashboard/nav-vertical.js` | Sidebar nav (vertical) |
| `layouts/dashboard/config-navigation.js` | Tenant-user nav config |
| `layouts/dashboard/superadmin-nav-config.js` | Superadmin nav config |
| `layouts/dashboard/header.js` | Top header bar |

### Tenant User Sidebar Sections

#### BUILD & ORCHESTRATE
| Label | Path | Description |
|-------|------|-------------|
| My Bots | `/bot` | List, create, manage chatbots |
| Workflows | `/workflows` | Visual workflow builder |
| Agents | `/agents` | Create & manage AI agents |
| Knowledge Base | `/knowledgebase` | Upload/manage KB documents |
| Tools & Connectors | `/tools` | Connect 3rd-party tools / MCP |
| Models (LLM) | `/llm` | Configure LLM providers |

#### DEPLOY & MONITOR
| Label | Path | Description |
|-------|------|-------------|
| Collaborator | `/collaborator` | Add team members |
| Channels | `#` (coming soon) | Channel deployment config |
| Analytics | `#` (coming soon) | Usage analytics |
| Build Status | `/build-status` | Knowledge Base build job status |

#### ACCOUNT
| Label | Path | Description |
|-------|------|-------------|
| Subscription & Billing | `/dashboard/subscription` | Plan management |
| Logout | — | Clears session |

> **Plan Limits:** A `LockBadge` (red padlock icon) appears next to "My Bots" and "Agents" when the tenant has reached their plan limit. The limit is fetched via `use-plan-limits.js` hook.

### Superadmin Sidebar
| Label | Path | Description |
|-------|------|-------------|
| Dashboards | `/superAdmin/dashboard` | Platform-wide stats |
| All Invoice | `/superAdmin/invoices` | All tenant billing |
| Subscription Plans | `/superAdmin/subscription` | Plan management |
| Tenant Management | `/superAdmin/tenants` | Create/manage tenants |
| Bot Templates | `/superAdmin/bot-templates` | Manage bot templates |
| Prebuilt Agents | `/superAdmin/prebuild` | Import/manage prebuilt agents |
| Logout | `/superAdmin/login` | End session |

---

## Page Map

### Tenant Dashboard Routes (`src/routes/sections/dashboard.js`)
| Path | Section File | Description |
|------|-------------|-------------|
| `/bot` | `sections/overview/bot/view/overview-app-view.js` | Bot list + analytics |
| `/bot/guided-approach-start` | `sections/overview/bot/guided-approach-start.js` | Bot wizard step 1 |
| `/bot/guided-approach-second` | `guided-approach-second.js` | Bot wizard step 2 |
| `/bot/guided-approach-three` | `guided-approach-three.js` | Bot wizard step 3 (Workflow) |
| `/bot/guided-approach-kb` | `guided-approach-kb.js` | Bot wizard step 4 (KB) |
| `/bot/guided-approach-ai-config` | `guided-approach-ai-config.js` | Bot wizard step 5 (AI Config) |
| `/bot/guided-approach-sixth` | `guided-approach-sixth.js` | Bot wizard step 6 (Deploy) |
| `/workflows` | `sections/overview/workflow/view/` | Workflow list |
| `/workflows/:id` | `sections/overview/botWorkFlow/view/` | Workflow canvas editor |
| `/agents` | `sections/overview/agents/view/` | Agent list |
| `/agents/create` | `sections/overview/agents/Components/` | Agent wizard |
| `/knowledgebase` | `sections/overview/knowledgebase/` | KB list |
| `/tools` | `sections/overview/tools/view/` | Tools & connectors |
| `/llm` | `sections/overview/llm/` | LLM model config |
| `/collaborator` | `sections/overview/collaborator/` | Team management |
| `/build-status` | `sections/overview/KBBuildStatus/` | KB build job status |
| `/dashboard/subscription` | `sections/overview/subscription/view/` | Subscription page |

### Superadmin Routes (`src/routes/sections/superAdmin.js`)
| Path | Description |
|------|-------------|
| `/superAdmin/dashboard` | Platform overview dashboard |
| `/superAdmin/tenants` | Tenant CRUD |
| `/superAdmin/subscription` | Plan CRUD |
| `/superAdmin/invoices` | Billing history |
| `/superAdmin/bot-templates` | Bot template management |
| `/superAdmin/prebuild` | Prebuilt agent management |

---

## Key API Files

### `src/api/mybot.js` — Bot APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `getMyBots(params)` | GET | `/custom_bot_new/` | List bots with pagination & filters |
| `deleteBot(id)` | DELETE | `/custom_bot_new/delete/:id` | Delete a bot |
| `updateBot(id, data)` | PUT | `/custom_bot_new/:id` | Update bot config |
| `getBotAnalytics()` | GET | `/custom_bot_new/dashboard/analytics` | Dashboard stat cards |

### `src/api/agent.js` — Agent APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `useGetAdminAgents(params)` | GET (SWR) | `/agents/get-all` | List all agents |
| `sendAgentChatMessage({agentId, message})` | POST | `/agents/chat/:agentId` | Chat with agent |

### `src/api/workflow.js` — Workflow APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `useGetWorkflows(page, limit, filters)` | GET (SWR) | `/bot_diagram/diagrams` | List workflows |
| `useGetDiagramById(id)` | GET (SWR) | `/bot_diagram/diagram/:id` | Fetch single diagram |
| `createWorkflow(payload)` | POST | `bot_diagram/save_diagram` | Save diagram JSON |
| `deleteWorkflow(id)` | DELETE | `/bot_diagram/diagram/:id` | Delete diagram |
| `initializeWorkflow(payload)` | POST | `/bot_diagram/:botId/initialize-workflow` | Create new workflow for a bot |
| `updateWorkflowName(id, name)` | PUT | `/bot_diagram/update_diagram_name/:id` | Rename workflow |
| `getDiagramByBotId(botId)` | GET | `/bot_diagram/get_diagram/:botId` | Get diagram by bot |
| `executeWorkflowNode(payload)` | POST | `/workflow/execute` | Run workflow |
| `useGetNodeLogs(params)` | GET (SWR) | `/workflow/logs/node` | Per-node execution logs |
| `getGreetingAgent()` | GET | `/base_agent/greeting-agent` | Get greeting agent config |

### `src/api/kb.js` — Knowledge Base APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `getKb()` | GET | `/knowledge_base/` | List all KBs |
| `createkb(formData)` | POST | `/builds/register-async` | Create KB (async) |
| `getKbById(id)` | GET | `/knowledge_base/:id` | Get single KB |
| `updateKb(id, payload)` | POST | `/builds/update-async/:id` | Update KB (async) |
| `deleteKb(id)` | DELETE | `/builds/delete-async/:id` | Delete KB (async) |

### `src/api/tools.js` — Tools & Connectors APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `GetTools(params)` | GET | `/tools/` | List local tools |
| `mcpTools(params)` | GET | `/mcp_tools/tools` | List MCP tools |
| `GetConnectedTools()` | GET | `/auth_tools/user/tools` | List user's connected tools |
| `GetToolCredentials(toolName)` | GET | `/tool/:toolName/credentials` | Get tool OAuth creds |
| `UpdateToolCredentials(toolName, payload)` | PUT | `/tool/:toolName/credentials` | Save tool credentials |
| `HubspotOAuthCallback(code, state)` | GET | `/multi_agents/oauth2callback/hubspot` | HubSpot OAuth |
| `GoogleOAuthCallback(code, scope, ctx)` | GET | `/multi_agents/oauth2callback/google` | Google OAuth |

### `src/api/mcpApi.js` — MCP APIs
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `connectMCP(payload)` | POST | `/mcp_tools/connect` | Connect MCP server |
| `connectExternalMCP(payload)` | POST | `/mcp_tools/connect_external` | Connect external MCP |
| `getMCP()` | GET | `/mcp_tools/list` | Get connected MCP configs |
| `saveMCP(data)` | POST | `/mcp_tools/list` | Save MCP config for agent |

### `src/api/botTemplate.js` — Bot Templates
| Function | Method | Endpoint | Description |
|----------|--------|----------|-------------|
| `getBotTemplates()` | GET | `/bot_template/` | List bot templates (shown in wizard step 1) |
| `getBotTemplateById(id)` | GET | `/bot_template/:id` | Template detail |
| `createBotTemplate(data)` | POST | `/bot_template/` | Create template (superadmin) |
| `deleteBotTemplate(id)` | DELETE | `/bot_template/:id` | Delete template |
| `updateTemplateStatus(id, status)` | PUT | `/bot_template/status/:id` | Toggle active/inactive |

---

## Key Components

### `src/components/workflow/`
The visual workflow canvas. Built on React Flow. Nodes are rendered as custom React components. The canvas allows drag-and-drop node placement and edge connection.

### `src/sections/overview/botWorkFlow/`
The full workflow editor page — canvas + sidebar node palette + node config panels.

### `src/sections/overview/bot/launchBot/`
The embedded chatbot preview widget. `PopupLaunchBotTheme1.js` and `PopupLaunchBotTheme2.js` are two theme variants of the chat popup.

### `src/sections/overview/knowledgebase/`
KB management — file upload, URL crawl, status tracking.

### `src/sections/overview/tools/`
Split into two sub-tabs:
- **Local Tools:** Tools managed by AF_service directly (Calendar, Gmail via native OAuth)
- **MCP Tools:** Tools exposed via Model Context Protocol servers

---

## Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `REACT_APP_HOST_API` | Backend API base URL | `https://api.jnanic.com` |
| `REACT_APP_MAPBOX_API` | Mapbox token (maps) | `pk.eyJ1...` |

Config loaded in `src/config-global.js`:
```js
export const HOST_API = process.env.REACT_APP_HOST_API;
```

---

## Build & Run

```bash
# Install dependencies
npm install

# Development server (port 3000)
npm start

# Production build
npm run build

# Build output → /build folder
```

For Docker:
```bash
docker-compose up AF_frontend
```

---

## Redux Store

`src/redux/store.js` + `src/redux/root-reducer.js`

Slices:
- `src/redux/slices/` — feature-specific state (calendar, kanban, chat, etc.)

Most server state is handled by **SWR** hooks (not Redux) for fresh data on every page load.

---

## Multi-Tenancy

Every API request includes:
- `X-Tenant-Id` header (resolved from subdomain)
- `tenant_id` header (same value, legacy support)

Subdomain resolution: `app.jnanic.com` → tenant ID from DNS, stored in `localStorage.tenantId`.

The `getTenantId()` utility in `src/utils/tenant.js` extracts this and injects it on every request.

