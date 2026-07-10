"""
monorepo/partner_sync.py

Handles pushing agent manifests to the partner's endpoint.

Partner endpoints (from Postman collection):
  POST   http://31.97.224.212:3060/agents          → register/create agent
  PATCH  http://31.97.224.212:3060/agents/<id>     → update agent
  GET    http://31.97.224.212:3060/agents           → list agents
  GET    http://31.97.224.212:3060/health           → health check
"""

from typing import Optional
import json

import requests
import config
from manifest_builder import build_agent_manifest
from utils.logger import setup_logging

logger = setup_logging(
    name="partner_sync",
    group="partner_sync",
    use_date_folder=True
)


def _log_partner_payload_summary(action: str, agent_id: str, body: dict) -> None:
    """Log a compact, safe summary of outbound payload."""
    if not isinstance(body, dict):
        logger.info(
            "PARTNER_SYNC outbound summary | action=%s agent=%s non-dict body type=%s",
            action,
            agent_id,
            type(body).__name__,
        )
        return

    execution = body.get("execution") if isinstance(body.get("execution"), dict) else {}
    body_template = execution.get("bodyTemplate") if isinstance(execution.get("bodyTemplate"), dict) else {}
    credentials = body_template.get("credentials") if isinstance(body_template.get("credentials"), dict) else {}

    logger.info(
        (
            "PARTNER_SYNC outbound summary | action=%s agent=%s keys=%s "
            "has_authenticator=%s config_fields=%d default_values=%d credential_tools=%s"
        ),
        action,
        agent_id,
        sorted(list(body.keys())),
        bool(body.get("authenticator")),
        len(body.get("configFields", []) if isinstance(body.get("configFields"), list) else []),
        len(body.get("defaultValues", {}) if isinstance(body.get("defaultValues"), dict) else {}),
        sorted(list(credentials.keys())),
    )

    try:
        logger.debug(
            "PARTNER_SYNC outbound payload json | action=%s agent=%s payload=%s",
            action,
            agent_id,
            json.dumps(body, ensure_ascii=True),
        )
    except Exception:
        logger.debug(
            "PARTNER_SYNC outbound payload repr | action=%s agent=%s payload=%r",
            action,
            agent_id,
            body,
        )


def push_agent_to_partner(
    prebuilt_agent: dict,
    action: str = "create",
    partner_base_url: Optional[str] = None,
) -> dict:
    """
    Push an agent manifest to the partner's API.

    Args:
        prebuilt_agent: dict from PrebuiltAgent.to_dict()
        action: "create" → POST /agents
                "update" → PATCH /agents/<id>
                "delete" → PATCH /agents/<id> with status=inactive
        partner_base_url: Optional runtime override for partner base URL

    Returns:
        {"success": bool, "status_code": int, "response": dict, "error": str|None}
    """
    manifest = build_agent_manifest(prebuilt_agent)
    agent_id  = manifest["id"]   # e.g. "agent_3"

    base_url = (partner_base_url or config.PARTNER_BASE_URL).rstrip("/")
    agents_path = config.PARTNER_AGENTS_ENDPOINT.lstrip("/")

    if action == "create":
        url    = f"{base_url}/{agents_path}"
        method = "POST"
        body   = manifest

    elif action == "update":
        url    = f"{base_url}/{agents_path}/{agent_id}"
        method = "PATCH"
        body = {
            "title":       manifest["title"],
            "status":      manifest["status"],
            "description": manifest["description"],
            "configFields": manifest.get("configFields", []),
            "defaultValues": manifest.get("defaultValues", {}),
            "execution":   manifest["execution"],
        }
        if manifest.get("authenticator"):
            body["authenticator"] = manifest["authenticator"]

    elif action == "delete":
        url    = f"{base_url}/{agents_path}/{agent_id}"
        method = "PATCH"
        body   = {"status": "inactive"}

    else:
        return {"success": False, "error": f"Unknown action: {action}"}

    try:
        _log_partner_payload_summary(action=action, agent_id=agent_id, body=body)
        logger.info("→ %s %s (agent=%s)", method, url, agent_id)

        resp = requests.request(
            method=method,
            url=url,
            json=body,
            timeout=config.PARTNER_PUSH_TIMEOUT,
            headers={"Content-Type": "application/json"}
        )

        success = resp.status_code in (200, 201, 204)
        if success:
            logger.info("✅ Partner accepted agent '%s' (%d)", agent_id, resp.status_code)
        else:
            logger.warning("⚠️ Partner rejected '%s': %d — %s", agent_id, resp.status_code, resp.text[:200])

        logger.info(
            "PARTNER_SYNC response summary | action=%s agent=%s status=%s body=%s",
            action,
            agent_id,
            resp.status_code,
            (resp.text or "")[:1200],
        )

        try:
            resp_body = resp.json()
        except Exception:
            resp_body = {"raw": resp.text}

        return {
            "success":     success,
            "status_code": resp.status_code,
            "response":    resp_body,
            "error":       None if success else resp.text[:500],
        }

    except requests.exceptions.ConnectionError:
        msg = f"Cannot connect to partner at {url}"
        logger.error("❌ %s", msg)
        return {"success": False, "status_code": None, "response": {}, "error": msg}

    except requests.exceptions.Timeout:
        msg = f"Partner request timed out after {config.PARTNER_PUSH_TIMEOUT}s"
        logger.error("❌ %s", msg)
        return {"success": False, "status_code": None, "response": {}, "error": msg}

    except Exception as e:
        logger.exception("❌ Unexpected error pushing to partner")
        return {"success": False, "status_code": None, "response": {}, "error": str(e)}


def check_partner_health() -> bool:
    """
    Ping partner's /health endpoint.
    Returns True if partner is reachable.
    """
    url = f"{config.PARTNER_BASE_URL.rstrip('/')}/health"
    try:
        resp = requests.get(url, timeout=5)
        return resp.status_code == 200
    except Exception:
        return False

