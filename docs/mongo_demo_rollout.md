# Mongo Demo Rollout

This document captures the MongoDB demo-data changes added to support the banking use cases without disturbing the existing Postgres, Qdrant, Google, or OBP flows.

## What Changed

### `docker-compose.yml`
- Added a new `mongo` service for demo/dummy banking data.
- Added `MONGO_URI` and `MONGO_DB_NAME` to the MCP service environment.
- Added a dependency so `mcp-service` starts after MongoDB is available.
- Added the `mongo_data` named volume.

### `env.example`
- Added MongoDB demo configuration values:
  - `MONGO_DB_NAME`
  - `MONGO_INITDB_ROOT_USERNAME`
  - `MONGO_INITDB_ROOT_PASSWORD`
  - `MONGO_URI`

### `AF_mcp_service/env.production`
- Added MongoDB demo configuration placeholders for production-style deployments.

### `AF_mcp_service/.env.example`
- Added a local MCP example file with the MongoDB demo configuration and OBP placeholders.

### `AF_mcp_service/mcp_config.py`
- Added shared Mongo configuration variables:
  - `MONGO_URI`
  - `MONGO_DB_NAME`

### `AF_mcp_service/requirements.txt`
- Added `pymongo` so the MCP service can talk to MongoDB.

### `AF_mcp_service/mcp_tools/demo_banking_service.py`
- Added a Mongo-backed demo banking service with read/write helpers for:
  - top banks
  - transaction history
  - card blocking
  - account applications
  - support requests
  - reminders
  - product lookup
  - fixed deposits
  - ATM lookup

### `AF_mcp_service/seed_demo_mongo.py`
- Added a seed script that can populate the demo database with dummy records.
- Seeded collections:
  - `banks`
  - `customers`
  - `customer_links`
  - `accounts`
  - `cards`
  - `transactions`
  - `products`
  - `fees_rates`
  - `fixed_deposits`
  - `support_requests`
  - `reminders`
  - `audit_events`
  - `account_applications`
  - `atm_locations`
  - `branches`

### `AF_mcp_service/mcp_server.py`
- Registered Mongo-backed demo tools under the `DemoBanking.*` namespace.
- Kept all existing OBP, Google Maps, Gmail, Sheets, Calendar, Hospital, HubSpot, and PostgreSQL tools unchanged.
- Added startup logs so Mongo demo availability is visible at boot time.

## Seed Scope

The demo seed is intentionally larger than a minimal proof-of-concept so it can answer:
- “Show top 5 banks”
- “Show last 5 transactions for account X”
- “Block my debit card”
- “What are the fees/rates?”
- “Where is the nearest ATM?”
- “Open a savings account” as a demo application flow
- “Connect me to a representative” as a support request flow

## Operational Notes

- MongoDB is used only as a **demo/dummy store**.
- Existing Postgres tables and Qdrant knowledge base flows are left intact.
- If `MONGO_URI` is missing, the new demo tools stay disabled and the rest of the system continues normally.
- Run the seed script after Mongo starts to populate the demo collections:
  - `python AF_mcp_service/seed_demo_mongo.py`

## Non-Breaking Design Choice

The new Mongo path is isolated from the live OBP integration:
- live OBP tools remain under `Banking.*`
- demo Mongo tools are under `DemoBanking.*`
- KB FAQ handling remains in Qdrant-backed knowledge bases

That keeps the rollout additive instead of invasive.

