# AF_langgraph_service Diagram

```mermaid
flowchart TB
  subgraph LangGraph Service
    API[REST / GRPC API]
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
