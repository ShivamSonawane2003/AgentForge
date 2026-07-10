"""
monorepo/config.py

Central configuration for the Monorepo Bridge Service.
All environment-driven settings live here.
"""

import os
from dotenv import load_dotenv

load_dotenv()

# ── Database ────────────────────────────────────────────────────────────────
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres123@bba-postgres:5432/db_botbuilder"
)

# ── Our own services ────────────────────────────────────────────────────────
AF_SERVICE_URL        = os.getenv("AF_SERVICE_URL",        "https://api.jnanic.com")
LANGGRAPH_SERVICE_URL = os.getenv("LANGGRAPH_SERVICE_URL", "https://langgraph.jnanic.com")
MCP_SERVICE_URL       = os.getenv("MCP_SERVICE_URL",       "https://mcp.jnanic.com")

# ── Partner / External ──────────────────────────────────────────────────────
# The partner's base API (from the Postman collection: http://31.97.224.212:3060)
PARTNER_BASE_URL    = os.getenv("PARTNER_BASE_URL",    "http://31.97.224.212:3060")

# Endpoint on partner's server where we POST agent manifests
PARTNER_AGENTS_ENDPOINT    = os.getenv("PARTNER_AGENTS_ENDPOINT",    "/agents")

# Endpoint on partner's server where we POST execution results (callback)
PARTNER_CALLBACK_ENDPOINT  = os.getenv("PARTNER_CALLBACK_ENDPOINT",  "/agent-result")

# ── This Monorepo service ────────────────────────────────────────────────────
# Our own public URL (used in manifests so partner knows where to call us back)
# MONOREPO_PUBLIC_URL  = os.getenv("MONOREPO_PUBLIC_URL",  "https://6c36-2401-4900-1c7e-5143-19f3-7f8-f2a3-304a.ngrok-free.app/api/v1/agent/execute")
MONOREPO_PUBLIC_URL  = os.getenv("MONOREPO_PUBLIC_URL",  "https://monorepo.jnanic.com")
MONOREPO_SECRET_KEY  = os.getenv("MONOREPO_SECRET_KEY",  "monorepo-super-secret-key-change-me")

# ── Timeouts ────────────────────────────────────────────────────────────────
PARTNER_PUSH_TIMEOUT   = int(os.getenv("PARTNER_PUSH_TIMEOUT",   "10"))   # seconds
AGENT_EXECUTE_TIMEOUT  = int(os.getenv("AGENT_EXECUTE_TIMEOUT",  "60"))   # seconds
CALLBACK_TIMEOUT       = int(os.getenv("CALLBACK_TIMEOUT",       "10"))   # seconds


GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.compose"
]

CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",        
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar",
]
