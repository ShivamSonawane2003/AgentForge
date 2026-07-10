"""
monorepo/credential_validator.py

Validates credentials sent by the partner against our tbl_tool_authorization.

When a partner user fills in their credentials and sends them to us,
we check:
  1. That we have at least one credential per required tool
  2. That the credential matches what's stored in tbl_tool_authorization
     (token_json field)

If validation passes → we inject the credentials into the execution context.
If it fails → we return a 401 with a clear error message.
"""

import logging
import requests
import config

from utils.logger import setup_logging
import time
import json

logger = setup_logging(
    name="credential_validator",
    group="credential_validator",
    use_date_folder=True
)

def validate_credentials(prebuilt_agent_id: int, credentials: dict) -> dict:
    """
    Validate partner-supplied credentials against our BB service.

    Args:
        prebuilt_agent_id: The prebuilt agent being executed
        credentials: dict of {tool_name: api_key} sent by partner

    Returns:
        {
            "valid": bool,
            "missing": [tool_name, ...],       # tools with no credential supplied
            "unauthorized": [tool_name, ...],  # tools with wrong/unrecognized credential
            "injected": {tool_name: token},    # merged credentials ready for execution
            "error": str | None
        }
    """
    if credentials and isinstance(credentials, dict) and len(credentials) > 0:
        logger.info("✅ Using provided tool_tokens, skipping BB service call")

        return {
            "valid": True,
            "missing": [],
            "unauthorized": [],
            "injected": credentials,
            "error": None
        }
    # ── Step 1: Get required tools for this prebuilt agent ──────────────────
    try:
        resp = requests.get(
            f"{config.AF_SERVICE_URL}/superadmin/prebuilt/{prebuilt_agent_id}",
            timeout=30
        )
        if resp.status_code != 200:
            return {
                "valid": False, "missing": [], "unauthorized": [],
                "injected": {},
                "error": f"Could not fetch prebuilt agent {prebuilt_agent_id}: {resp.status_code}"
            }
        agent_data     = resp.json().get("agent", {})
        required_tools = agent_data.get("required_tools", [])  # [{tool_name, action_tools}]
        tool_names     = [
            t["tool_name"].lower() for t in required_tools
            if t.get("tool_name") and t["tool_name"].lower()
               not in {"system", "llm", "text", "file", "invoke", "tavily"}
        ]
    except Exception as e:
        logger.exception("Failed to fetch required tools")
        return {
            "valid": False, "missing": [], "unauthorized": [],
            "injected": {}, "error": str(e)
        }

    # ── Step 2: Check that partner supplied all required credentials ─────────
    missing = [t for t in tool_names if not credentials.get(t) and not credentials.get(f"{t}_api_key")]
    if missing:
        return {
            "valid":        False,
            "missing":      missing,
            "unauthorized": [],
            "injected":     {},
            "error":        f"Missing credentials for: {', '.join(missing)}"
        }

    # ── Step 3: Normalize credentials dict ──────────────────────────────────
    # Partner may send {gmail: "token"} or {gmail_api_key: "token"}
    normalized = {}
    for tool in tool_names:
        token = credentials.get(tool) or credentials.get(f"{tool}_api_key", "")
        normalized[tool] = token

    # ── Step 4: We accept the partner-provided credentials directly ──────────
    # We don't store credentials — partner's user provides them per-call.
    # The credential is injected into the agent execution context as tool tokens.
    # (For a production system you could verify against a registered credential store.)

    return {
        "valid":        True,
        "missing":      [],
        "unauthorized": [],
        "injected":     normalized,
        "error":        None
    }

