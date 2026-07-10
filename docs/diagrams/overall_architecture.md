# Overall Architecture

```mermaid
flowchart LR
  subgraph LB[Load Balancer]
    LB1[API Gateway]\n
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
    M2[Third-party Connectors\n(Google, Gmail, HubSpot)]
    M3[Auth & Tokens]
  end

  subgraph Core[AF_service]
    B1[Agent Orchestrator]
    B2[Tools Registry]
    B3[Worker Queue]\n    B4[PDF / Extraction]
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

  DB[(Databases\nSQL / Mongo / Vector DB)]
  LG2 --> DB
  M3 --> DB
  B3 --> DB
```
