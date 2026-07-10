
"""
monorepo/app.py  — Monorepo Bridge Service
No auth keys required on any endpoint.
"""

import logging
from datetime import datetime
from functools import wraps

import requests
from flask import Flask, request, jsonify
import os

import config
from models import db, AgentSyncLog, ExecutionLog
from manifest_builder import build_agent_manifest
from partner_sync import push_agent_to_partner, check_partner_health
from credential_validator import validate_credentials
from agent_executor import execute_prebuilt_agent
from callback_sender import send_result_to_partner

# ── Logging ──────────────────────────────────────────────────────────────────
from utils.logger import setup_logging
import time
import json

logger = setup_logging(
    name="app",
    group="app",
    use_date_folder=True
)
# ── App ───────────────────────────────────────────────────────────────────────
# app = Flask(__name__)
# app.config["SQLALCHEMY_DATABASE_URI"] = config.DATABASE_URL
# app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
# db.init_app(app)



app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = config.DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# ✅ ADD THIS BLOCK (CRITICAL FIX)
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
}

db.init_app(app)

with app.app_context():
    db.create_all()

# ── Auth decorators (AUTH REMOVED — open access) ──────────────────────────────

def require_admin_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        return f(*args, **kwargs)  # 🔓 No key required
    return decorated


def require_partner_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        request.partner_key = None  # 🔓 No key required
        return f(*args, **kwargs)
    return decorated

# ═══════════════════════════════════════════════════════════════════════════════
# HEALTH
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/health", methods=["GET"])
def health():
    partner_ok = check_partner_health()
    return jsonify({
        "status":         "ok",
        "service":        "monorepo-bridge",
        "partner_online": partner_ok,
        "timestamp":      datetime.utcnow().isoformat(),
    })


# ═══════════════════════════════════════════════════════════════════════════════
# SYNC — Push agent manifests to partner
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/sync/agent/<int:prebuilt_agent_id>", methods=["POST"])
@require_admin_key
def sync_single_agent(prebuilt_agent_id):
    """
    Push a single prebuilt agent manifest to the partner.
    POST /sync/agent/<id>
    Body (optional):
      {
        "action": "create"|"update"|"delete",
        "prebuilt_agent": {...},             # optional direct payload
        "partner_base_url": "http://..."     # optional runtime override
      }
    Called automatically when super admin imports/updates/deletes a prebuilt agent.
    """
    body = request.get_json(silent=True) or {}
    action = body.get("action", "create")
    partner_base_url = (
        body.get("partner_base_url")
        or body.get("parent_url")
        or body.get("partner_url")
    )
    direct_agent_payload = body.get("prebuilt_agent")
    logger.info(
        "SYNC_SINGLE start | prebuilt_agent_id=%s action=%s partner_base_url=%s body=%s",
        prebuilt_agent_id,
        action,
        partner_base_url or "default",
        body,
    )

    if isinstance(direct_agent_payload, dict) and direct_agent_payload:
        prebuilt_agent = dict(direct_agent_payload)
        prebuilt_agent["prebuilt_agent_id"] = (
            prebuilt_agent.get("prebuilt_agent_id") or prebuilt_agent_id
        )
        logger.info(
            "SYNC_SINGLE using direct prebuilt_agent payload | prebuilt_agent_id=%s",
            prebuilt_agent_id,
        )
    else:
        # Fetch agent from AF_service
        try:
            resp = requests.get(
                f"{config.AF_SERVICE_URL}/superadmin/prebuilt/{prebuilt_agent_id}",
                timeout=10
            )
            logger.info(
                "SYNC_SINGLE fetched agent | prebuilt_agent_id=%s status_code=%s",
                prebuilt_agent_id,
                resp.status_code,
            )
            if resp.status_code != 200:
                logger.warning(
                    "SYNC_SINGLE fetch failed | prebuilt_agent_id=%s status_code=%s body=%s",
                    prebuilt_agent_id,
                    resp.status_code,
                    resp.text[:300],
                )
                return jsonify({
                    "error": f"Prebuilt agent {prebuilt_agent_id} not found in AF_service"
                }), 404
            prebuilt_agent = resp.json().get("agent")
        except Exception as e:
            logger.exception(
                "SYNC_SINGLE AF_service fetch error | prebuilt_agent_id=%s",
                prebuilt_agent_id,
            )
            return jsonify({"error": f"Could not reach AF_service: {str(e)}"}), 502

    # Push to partner
    result = push_agent_to_partner(
        prebuilt_agent,
        action=action,
        partner_base_url=partner_base_url,
    )
    logger.info(
        "SYNC_SINGLE partner push result | prebuilt_agent_id=%s action=%s success=%s status_code=%s partner_base_url=%s",
        prebuilt_agent_id,
        action,
        result.get("success"),
        result.get("status_code"),
        partner_base_url or "default",
    )

    # Log sync
    log = AgentSyncLog(
        prebuilt_agent_id=prebuilt_agent_id,
        action=action,
        status="success" if result["success"] else "failed",
        response_code=result.get("status_code"),
        error_message=result.get("error"),
    )
    db.session.add(log)
    db.session.commit()
    logger.info(
        "SYNC_SINGLE db log saved | prebuilt_agent_id=%s action=%s status=%s",
        prebuilt_agent_id,
        action,
        log.status,
    )

    if result["success"]:
        logger.info(
            "SYNC_SINGLE success response | prebuilt_agent_id=%s action=%s",
            prebuilt_agent_id,
            action,
        )
        return jsonify({
            "status":            "success",
            "prebuilt_agent_id": prebuilt_agent_id,
            "action":            action,
            "partner_base_url":  partner_base_url or config.PARTNER_BASE_URL,
            "partner_response":  result["response"],
            "manifest":          build_agent_manifest(prebuilt_agent),
        }), 200
    else:
        logger.warning(
            "SYNC_SINGLE failure response | prebuilt_agent_id=%s action=%s error=%s",
            prebuilt_agent_id,
            action,
            result.get("error"),
        )
        return jsonify({
            "status": "error",
            "error":  result["error"],
        }), 502


@app.route("/sync/all", methods=["POST"])
@require_admin_key
def sync_all_agents():
    """
    Push ALL active prebuilt agents to partner.
    POST /sync/all
    """
    logger.info("SYNC_ALL start")
    try:
        resp = requests.get(
            f"{config.AF_SERVICE_URL}/superadmin/prebuilt/list",
            timeout=10
        )
        agents = resp.json().get("agents", [])
        logger.info("SYNC_ALL fetched agents | total=%s", len(agents))
    except Exception as e:
        logger.exception("SYNC_ALL fetch error from AF_service")
        return jsonify({"error": f"Could not reach AF_service: {str(e)}"}), 502

    results = []
    for agent in agents:
        if not agent.get("is_active", False):
            continue
        r = push_agent_to_partner(agent, action="create")
        logger.info(
            "SYNC_ALL push result | prebuilt_agent_id=%s success=%s status_code=%s",
            agent.get("prebuilt_agent_id"),
            r.get("success"),
            r.get("status_code"),
        )
        results.append({
            "prebuilt_agent_id": agent["prebuilt_agent_id"],
            "agent_name":        agent["agent_name"],
            "success":           r["success"],
            "error":             r.get("error"),
        })

    success_count = sum(1 for r in results if r["success"])
    logger.info(
        "SYNC_ALL done | pushed=%s success=%s failed=%s",
        len(results),
        success_count,
        len(results) - success_count,
    )
    return jsonify({
        "status":        "done",
        "total":         len(results),
        "success_count": success_count,
        "failed_count":  len(results) - success_count,
        "results":       results,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# EXECUTE — Partner calls this with user task + credentials
# ═══════════════════════════════════════════════════════════════════════════════

import traceback

@app.route("/api/v1/agent/execute", methods=["POST"])
@require_partner_key
def execute_agent():

    logger.info("🚀 /agent/execute API HIT")

    try:
        # ───────────────────────────────
        # Step 0: Parse Request
        # ───────────────────────────────
        data = request.get_json(silent=True)

        logger.debug(f"📥 Raw request data: {data}")

        if not data:
            logger.error("❌ No JSON body received")
            return jsonify({"error": "No JSON body received"}), 400

        prebuilt_agent_id = data.get("prebuilt_agent_id")
        user_query = data.get("user_query", "").strip()
        # Accept both payload shapes:
        # 1) {"tool_tokens": {...}} from some partner clients
        # 2) {"credentials": {...}} from generated manifest bodyTemplate
        raw_tokens = data.get("tool_tokens")
        raw_credentials = data.get("credentials")
        token_payload = raw_tokens if isinstance(raw_tokens, dict) else raw_credentials
        tool_tokens = token_payload if isinstance(token_payload, dict) else {}

        credentials = {}

        for tool, token_data in tool_tokens.items():
            if isinstance(token_data, dict):
                access_token = token_data.get("access_token")
                if access_token:
                    credentials[tool] = access_token
            elif isinstance(token_data, str):
                credentials[tool] = token_data

        logger.info(
            "🔥 token payload source=%s raw=%s",
            "tool_tokens" if isinstance(raw_tokens, dict) else "credentials",
            tool_tokens
        )
        logger.info(f"🔥 credentials AFTER MAP: {credentials}")
        config_data       = data.get("config_data", {})
        callback_url      = data.get("callback_url")

        logger.info(
            "📌 Parsed Input | agent_id=%s | query='%s' | credentials=%s | config=%s",
            prebuilt_agent_id,
            user_query[:50],
            credentials,
            config_data
        )

        # ───────────────────────────────
        # Step 1: Validate Inputs
        # ───────────────────────────────
        if not prebuilt_agent_id:
            logger.error("❌ Missing prebuilt_agent_id")
            return jsonify({"error": "prebuilt_agent_id is required"}), 422

        if not user_query:
            logger.error("❌ Missing user_query")
            return jsonify({"error": "user_query is required"}), 422

        # ───────────────────────────────
        # Step 2: Validate Credentials
        # ───────────────────────────────
        logger.info("🔐 Validating credentials...")

        validation = validate_credentials(prebuilt_agent_id, credentials)

        logger.debug(f"🔐 Validation response: {validation}")

        if not validation["valid"]:
            logger.error(f"❌ Credential validation failed: {validation}")

            log = ExecutionLog(
                prebuilt_agent_id=prebuilt_agent_id,
                user_query=user_query,
                config_data=config_data,
                credentials={k: "***" for k in credentials},
                status="auth_error",
                error_message=validation["error"],
                callback_sent=False,
            )
            db.session.add(log)
            db.session.commit()

            return jsonify({
                "status":  "error",
                "error":   validation["error"],
                "missing": validation.get("missing", []),
                "hint":    "Please provide valid credentials for all required tools",
            }), 401

        logger.info("✅ Credentials validated successfully")

        # ───────────────────────────────
        # Step 3: Execute Agent
        # ───────────────────────────────
        logger.info("🤖 Executing agent...")

        try:
            exec_result = execute_prebuilt_agent(
                prebuilt_agent_id=prebuilt_agent_id,
                user_query=user_query,
                credentials=validation["injected"],
                config_data=config_data,
            )

            logger.debug(f"🤖 Agent raw result: {exec_result}")

        except Exception as e:
            logger.error("💥 Agent execution crashed!")
            logger.error(str(e))
            logger.error(traceback.format_exc())

            return jsonify({
                "status": "error",
                "error": str(e),
                "agent_id": f"agent_{prebuilt_agent_id}",
                "callback_sent": False
            }), 500

        # ───────────────────────────────
        # Step 4: Send Callback
        # ───────────────────────────────
        logger.info("📡 Sending callback to partner...")

        try:
            callback_info = send_result_to_partner(
                prebuilt_agent_id=prebuilt_agent_id,
                execution_result=exec_result,
                partner_callback_url=callback_url,
                partner_api_key=getattr(request, "partner_key", None),
            )

            logger.debug(f"📡 Callback response: {callback_info}")

        except Exception as e:
            logger.error("⚠️ Callback failed!")
            logger.error(str(e))
            logger.error(traceback.format_exc())

            callback_info = {
                "sent": False,
                "status_code": None
            }

        # ───────────────────────────────
        # Step 5: Log Execution
        # ───────────────────────────────
        logger.info("📝 Saving execution log...")

        try:
            result_preview = str(exec_result.get("result", ""))[:500]

            log = ExecutionLog(
                prebuilt_agent_id=prebuilt_agent_id,
                user_query=user_query,
                config_data=config_data,
                credentials={k: "***" for k in credentials},
                status=exec_result["status"],
                error_message=exec_result.get("error"),
                result_preview=result_preview,
                callback_sent=callback_info["sent"],
                callback_status=callback_info.get("status_code"),
            )

            db.session.add(log)
            db.session.commit()

            logger.info("✅ Execution log saved")

        except Exception as e:
            logger.error("❌ Failed to save execution log")
            logger.error(str(e))
            logger.error(traceback.format_exc())

        # ───────────────────────────────
        # Step 6: Final Response
        # ───────────────────────────────
        logger.info(f"📤 Returning response | status={exec_result['status']}")

        if exec_result["status"] == "success":
            return jsonify({
                "status":        "success",
                "agent_id":      f"agent_{prebuilt_agent_id}",
                "result":        exec_result["result"],
                "tool_outputs":  exec_result.get("tool_output_parameters", []),
                "callback_sent": callback_info["sent"],
            }), 200
        else:
            return jsonify({
                "status":        "error",
                "agent_id":      f"agent_{prebuilt_agent_id}",
                "error":         exec_result.get("error", "Agent execution failed"),
                "callback_sent": callback_info["sent"],
            }), 500

    except Exception as e:
        logger.critical("🔥 UNHANDLED ERROR in /agent/execute")
        logger.critical(str(e))
        logger.critical(traceback.format_exc())

        return jsonify({
            "status": "error",
            "error": "Internal server error"
        }), 500
# ═══════════════════════════════════════════════════════════════════════════════
# LIST — Partner can see which agents are available
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/v1/agents", methods=["GET"])
@require_partner_key
def list_agents():
    """
    List all active prebuilt agents with their manifests.
    GET /api/v1/agents
    """
    try:
        resp = requests.get(
            f"{config.AF_SERVICE_URL}/superadmin/prebuilt/list",
            timeout=10
        )
        agents = resp.json().get("agents", [])
    except Exception as e:
        return jsonify({"error": f"Could not fetch agents: {str(e)}"}), 502

    manifests = [
        build_agent_manifest(a)
        for a in agents
        if a.get("is_active")
    ]

    return jsonify({
        "status": "success",
        "count":  len(manifests),
        "agents": manifests,
    })


# ═══════════════════════════════════════════════════════════════════════════════
# LOGS — Check what was received and what executed
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/admin/logs", methods=["GET"])
@require_admin_key
def get_logs():
    """Original combined logs endpoint."""
    limit = int(request.args.get("limit", 50))
    logs  = ExecutionLog.query.order_by(ExecutionLog.executed_at.desc()).limit(limit).all()
    return jsonify({
        "logs": [
            {
                "id":                l.id,
                "prebuilt_agent_id": l.prebuilt_agent_id,
                "user_query":        l.user_query,
                "status":            l.status,
                "error":             l.error_message,
                "callback_sent":     l.callback_sent,
                "callback_status":   l.callback_status,
                "executed_at":       l.executed_at.isoformat(),
            }
            for l in logs
        ]
    })


@app.route("/admin/execution-logs", methods=["GET"])
def execution_logs():
    """
    Check: did we receive data from user? did the task execute?
    GET /admin/execution-logs?limit=20

    status values:
      success    → task ran OK
      error      → task failed (LangGraph error etc)
      auth_error → missing credentials from user
    """
    limit = int(request.args.get("limit", 20))
    logs  = ExecutionLog.query.order_by(ExecutionLog.executed_at.desc()).limit(limit).all()

    result = []
    for l in logs:
        result.append({
            "id":                l.id,
            "prebuilt_agent_id": l.prebuilt_agent_id,
            "user_query":        l.user_query,
            "status":            l.status,           # success / error / auth_error
            "error_message":     l.error_message,    # None if success
            "callback_sent":     l.callback_sent,    # True = result sent back to partner
            "callback_status":   l.callback_status,  # HTTP code partner returned on callback
            "executed_at":       l.executed_at.isoformat(),
        })

    total       = ExecutionLog.query.count()
    success     = ExecutionLog.query.filter_by(status="success").count()
    failed      = ExecutionLog.query.filter_by(status="error").count()
    auth_errors = ExecutionLog.query.filter_by(status="auth_error").count()

    return jsonify({
        "summary": {
            "total_executions": total,
            "success":          success,
            "failed":           failed,
            "auth_errors":      auth_errors,
        },
        "recent_logs": result,
    })


@app.route("/admin/sync-logs", methods=["GET"])
def sync_logs():
    """
    Check: when was each agent pushed to partner endpoint?
    GET /admin/sync-logs?limit=20

    status values:
      success → manifest reached partner
      failed  → partner rejected or unreachable
    """
    limit = int(request.args.get("limit", 20))
    logs  = AgentSyncLog.query.order_by(AgentSyncLog.synced_at.desc()).limit(limit).all()

    result = []
    for l in logs:
        result.append({
            "id":                l.id,
            "prebuilt_agent_id": l.prebuilt_agent_id,
            "action":            l.action,          # create / update / delete
            "status":            l.status,          # success / failed
            "response_code":     l.response_code,   # HTTP code from partner (200, 404, 500...)
            "error_message":     l.error_message,
            "synced_at":         l.synced_at.isoformat(),
        })

    return jsonify({
        "summary": {
            "total_syncs": AgentSyncLog.query.count(),
            "success":     AgentSyncLog.query.filter_by(status="success").count(),
            "failed":      AgentSyncLog.query.filter_by(status="failed").count(),
        },
        "recent_logs": result,
    })


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, debug=True)

