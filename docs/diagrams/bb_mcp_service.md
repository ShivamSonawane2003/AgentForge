# AF_mcp_service Diagram

```mermaid
flowchart TB
  subgraph MCP Service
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
  Connectors --> External[Google, Gmail, HubSpot, Sheets]
  Auth --> DB[(token store)]
```
