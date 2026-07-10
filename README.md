# AF Master — Backend Services

[![Status](https://img.shields.io/badge/status-active-brightgreen.svg)](https://github.com/)
[![Docker](https://img.shields.io/badge/docker-ready-blue.svg)](https://www.docker.com/)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-ADD--LICENSE-lightgrey.svg)](#license)

An opinionated, Docker-first backend for the BB (Bot Builder) platform — a modular collection of services for building language-aware agents, integrating with MCP (Model Control Plane) and orchestrating bots and tools.

This README is designed to be both a quick-start for getting the project running and a concise reference for contributors and maintainers.

---

## Quick links
- Features & highlights
- Architecture & embedded diagrams
- Quick start (Docker / Local)
- Services & responsibilities
- Development, testing, and contribution
- Troubleshooting & FAQs

## Table of contents
1. [Highlights](#highlights)
2. [Repository layout](#repository-layout)
3. [Quick start — Docker (recommended)](#quick-start--docker-recommended)
4. [Quick start — Local Python](#quick-start--local-python)
5. [Seed data & databases](#seed-data--db)
6. [Architecture & diagrams](#architecture--diagrams)
7. [Services overview](#services-overview)
8. [Development & testing](#development--testing)
9. [Configuration & env variables](#configuration--env-variables)
10. [Troubleshooting & FAQs](#troubleshooting--faqs)
11. [Contributing](#contributing)
12. [License](#license)

---

## Highlights
- Modular microservice-style backend with a clear separation: language graph (KB + RAG), MCP integration, and core bot runtime
- Docker-first with specialized compose files for development and GPU-accelerated runs
- Example seed data, DB dumps, and helper scripts to quickly spin up demos

## Repository layout
- `AF_langgraph_service/` — language-graph agent service (entry: `app.py`)
- `AF_mcp_service/` — MCP client/server, connectors to external APIs (entry: `mcp_server.py`)
- `AF_service/` — core bot runtime, orchestrator, worker triggers (entry: `run.py`, `run_trigger_worker.py`)
- `custom_agents/`, `multiagents/`, `services/` — agent definitions & utilities
- `docs/`, `DOCKER.md` — project docs and Docker-specific guidance
- `env.example` — copy to `.env` and fill in secrets
- `docker-compose.yml`, `docker-compose.dev.yml`, `docker-compose.gpu.yml` — multi-service stacks
- `requirements.txt` — global / convenience deps (service-level requirements may exist)

## Quick start — Docker (recommended)
1. Copy environment template and edit secrets:

```powershell
copy .\env.example .\.env
# Edit .env with credentials, API keys, and secrets
```

2. Build and start the stack (default):

```bash
docker-compose up --build -d
```

3. Watch logs (tail all):

```bash
docker-compose logs -f
```

4. Development compose (hot-reload / local mounts):

```bash
docker-compose -f docker-compose.dev.yml up --build
```

5. GPU-enabled services (if you have an NVIDIA GPU + drivers + nvidia-docker):

```bash
docker-compose -f docker-compose.gpu.yml up --build
```

Tip: remove `-d` when first starting to watch startup logs in the console.

## Quick start — Local Python (Windows example)
1. Create and activate a venv, then install dependencies:

```powershell
python -m venv .venv
. .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

2. Copy env and edit values:

```powershell
copy .\env.example .\.env
# edit .env with API keys, DB URLs, etc.
```

3. Run individual services during development (examples):

```powershell
# Language graph service
cd AF_langgraph_service
python app.py

# MCP server
cd ../AF_mcp_service
python mcp_server.py

# Core bot runtime
cd ../AF_service
python run.py
```

Notes:
- Some services keep their own `requirements.txt` — install inside that folder if you work service-locally.
- Use PowerShell on Windows to avoid shell-specific script issues.

## Seed data & DB
- `seed_data.sql` and `db_botbuilder.dump` are provided to populate demo data in SQL/Postgres. Import them into your DB instance before running demo scenarios.
- Service-level seed helpers exist (e.g., `AF_mcp_service/seed_demo_mongo.py`) — inspect and run those as needed.

## Architecture & diagrams
Embedded below are the high-level diagrams for quick comprehension. Use these to explain the architecture in PRs or onboarding docs.

### Overall architecture

```mermaid
flowchart LR
  subgraph LB[Load Balancer]
    LB1[API Gateway]
  end

  LB1 --> A[AF_langgraph_service]
  LB1 --> M[AF_mcp_service]
  LB1 --> B[AF_service]

  subgraph LangGraph[AF_langgraph_service]
    LG1[API endpoints]
    LG2[KB / Vector DB]
    LG3[Agent Runner]
    LG4[Retrieval + RAG]
  end

  subgraph MCP[AF_mcp_service]
    M1[MCP Server]
    M2[Third-party Connectors]
    M3[Auth & Tokens]
  end

  subgraph Core[AF_service]
    B1[Agent Orchestrator]
    B2[Tools Registry]
    B3[Worker Queue]
    B4[PDF / Extraction]
  end

  A --> LG2
  A --> LG3
  M --> M2
  M --> M3
  B --> B3
  B --> B1
  B --> B2

  LG3 --> B1
  M1 --> B1
  B1 --> M2

  DB[(Databases - SQL / Mongo / Vector DB)]
  LG2 --> DB
  M3 --> DB
  B3 --> DB
```

### AF_langgraph_service

```mermaid
flowchart TB
  subgraph LangGraph_Service[AF_langgraph_service]
    API[REST / gRPC API]
    AgentRunner[Agent Runner]
    Retriever[Retriever / RAG]
    VectorDB[Vector DB / Qdrant]
    KB[Knowledge Base]
    Cache[In-memory Cache]
  end

  API --> AgentRunner
  API --> Retriever
  Retriever --> VectorDB
  Retriever --> KB
  AgentRunner --> KB
  AgentRunner --> Cache
  VectorDB --> DB[(persistent storage)]
```

### AF_mcp_service

```mermaid
flowchart TB
  subgraph MCP_Service[AF_mcp_service]
    APIGW[MCP API Gateway]
    Server[MCP Server]
    Connectors[Third-party Connectors]
    Auth[Auth & Token Store]
    Scheduler[Scheduler / Webhooks]
  end

  APIGW --> Server
  Server --> Connectors
  Server --> Auth
  Server --> Scheduler
  Connectors --> External[Google / Gmail / HubSpot / Sheets]
  Auth --> DB[(token store)]
```

### AF_service

```mermaid
flowchart TB
  subgraph AF_service[AF_service]
    Orchestrator[Agent Orchestrator]
    WorkerQueue[Worker Queue / Redis]
    Tools[Tools Registry]
    PDF[PDF Extractor]
    Scheduler[Trigger Worker]
    DB[(Database)]
  end

  Orchestrator --> WorkerQueue
  WorkerQueue --> Tools
  Orchestrator --> PDF
  Scheduler --> Orchestrator
  Tools --> External[External APIs]
  Orchestrator --> DB
```

## Services overview
- AF_langgraph_service — KB storage, vector DB, retrieval, agent runner, and RAG pipelines.
- AF_mcp_service — MCP server/client, connectors for Google/Gmail/HubSpot/Sheets, auth and token management.
- AF_service — Orchestrator, worker queue, tools registry (PDF extraction, connectors, scheduled triggers).

Each service contains more detailed READMEs and `env.production` templates — check the service folders when working on a particular component.

## Development & testing
- Run tests with pytest (service-level `tests/`):

```bash
pytest ./AF_langgraph_service/tests
pytest ./AF_mcp_service/tests
```

- Static checks and linting (recommended): add your preferred tools (flake8, black, isort) to the development workflow.

## Configuration & env variables
- Copy `env.example` to `.env` and fill in credentials and endpoints. Many services also provide `env.production` as deployment references.
- Keep secrets out of the repo. Use CI/CD secret stores or vaults in production.

## Troubleshooting & FAQs
- Service won't start: ensure `.env` exists and required keys are present. Check `logs/` inside each service folder.
- Docker permission / networking issues: restart Docker Desktop, ensure ports in compose files are free.
- Windows: prefer PowerShell for scripts; see `DOCKER.md` for platform-specific tips.

If you hit a runtime error, collect logs and raise an issue with the service name and stack trace.

## Contributing
1. Fork → create a feature branch → run tests.
2. Keep PRs small and focused. Include testing steps and examples.
3. Maintain clear CHANGELOG entries for public changes.

Developer checklist:
- Run unit tests for the changed service
- Add or update README sections if behavior or configuration changed
- Avoid committing secrets



