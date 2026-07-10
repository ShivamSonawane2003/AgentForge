"""
monorepo/callback_sender.py

Sends agent execution results back to the partner's callback endpoint.

After our agent finishes, we POST the result back to partner so their
system can display it to the user or process it further.
"""

import requests
import config
from utils.logger import setup_logging

logger = setup_logging(
    name="callback_sender",
    group="callback_sender",
    use_date_folder=True
)


def send_result_to_partner(
    prebuilt_agent_id: int,
    execution_result: dict,
    partner_callback_url: str = None,
    partner_api_key: str = None,
) -> dict:
    """
    POST agent result back to partner's callback URL.

    Args:
        prebuilt_agent_id:   Which agent produced this result
        execution_result:    Full result dict from agent_executor
        partner_callback_url: Override callback URL (if partner sent it in request)
        partner_api_key:     Partner's API key (echoed back for their auth)

    Returns:
        {"sent": bool, "status_code": int | None, "error": str | None}
    """
    # Determine callback URL
    callback_url = partner_callback_url or (
        config.PARTNER_BASE_URL.rstrip("/") +
        config.PARTNER_CALLBACK_ENDPOINT
    )

    # Build callback payload
    payload = {
        "agent_id":  f"agent_{prebuilt_agent_id}",
        "status":    execution_result.get("status", "error"),
        "result":    execution_result.get("result", {}),
        "tool_outputs": execution_result.get("tool_output_parameters", []),
        "error":     execution_result.get("error"),
    }

    headers = {"Content-Type": "application/json"}
    if partner_api_key:
        headers["X-Partner-Key"] = partner_api_key

    try:
        logger.info("→ Sending result callback to %s", callback_url)
        resp = requests.post(
            callback_url,
            json=payload,
            headers=headers,
            timeout=config.CALLBACK_TIMEOUT
        )
        success = resp.status_code in (200, 201, 204)
        if success:
            logger.info("✅ Callback delivered (%d)", resp.status_code)
        else:
            logger.warning("⚠️ Callback rejected: %d — %s", resp.status_code, resp.text[:200])

        return {"sent": success, "status_code": resp.status_code, "error": None}

    except requests.exceptions.ConnectionError:
        msg = f"Cannot connect to partner callback at {callback_url}"
        logger.error("❌ %s", msg)
        return {"sent": False, "status_code": None, "error": msg}

    except requests.exceptions.Timeout:
        msg = f"Callback timed out after {config.CALLBACK_TIMEOUT}s"
        logger.error("❌ %s", msg)
        return {"sent": False, "status_code": None, "error": msg}

    except Exception as e:
        logger.exception("❌ Unexpected error during callback")
        return {"sent": False, "status_code": None, "error": str(e)}

