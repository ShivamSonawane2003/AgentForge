# AF_service Diagram

```mermaid
flowchart TB
  subgraph AF_service
    Orchestrator[Agent Orchestrator]
    WorkerQueue[Worker Queue / Redis]
    Tools[Tools Registry]
    PDF[PDF Extractor]
    Scheduler[Trigger Worker]
    DB[(DB)]
  end

  Orchestrator --> WorkerQueue
  WorkerQueue --> Tools
  Orchestrator --> PDF
  Scheduler --> Orchestrator
  Tools --> External[External APIs]
  Orchestrator --> DB
```
