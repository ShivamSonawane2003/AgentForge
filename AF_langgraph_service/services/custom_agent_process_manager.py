"""
custom_agent_process_manager.py

Lazy-start process registry for custom-code agents. Coordinates across
langgraph-service's 2 uvicorn workers (separate OS processes, no shared
memory) using the database as the shared source of truth — specifically
the custom_agent_port column on tbl_prebuilt_agents, guarded with
SELECT ... FOR UPDATE row locking so only one worker ever starts a given
agent's subprocess.

No new infrastructure (Redis, etc.) — reuses the column added for
exactly this purpose in the Custom Code Agent Import foundations plan.
"""

import os
import re
import socket
import subprocess
import sys
import time
import logging

import httpx
import psycopg2

logger = logging.getLogger("custom_agent_process_manager")

PORT_RANGE_START = 9000
PORT_RANGE_END = 9500
RUNNER_SCRIPT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "custom_agents",
    "_runner.py",
)
CALL_TIMEOUT_SECONDS = 100  # within the locked-in 90-120s range
STARTUP_TIMEOUT_SECONDS = 15

# Per-worker in-memory cache: avoids a DB round trip on every call once
# THIS worker already knows a healthy port for the agent. Never trusted
# on its own — always re-verified with a live health check before use.
_local_process_cache = {}


def _get_db_connection():
    dsn = os.environ["DATABASE_URL"]
    return psycopg2.connect(dsn)


def _find_free_port() -> int:
    for port in range(PORT_RANGE_START, PORT_RANGE_END):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError(
        f"No free port available in range {PORT_RANGE_START}-{PORT_RANGE_END}"
    )


def _is_process_alive(pid) -> bool:
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _health_check(port: int, timeout: float = 2.0) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def _resolve_prebuilt_agent_id(agent_file_path: str) -> int:
    """
    The registry (custom_agent_port on tbl_prebuilt_agents) is always
    keyed by the PREBUILT template's id — but callers of call_agent()
    don't always have that id handy. execute_prebuilt_agent() (partner/API
    path) calls with the prebuilt id directly, but a tenant's own workflow
    execution (base_agent_node.py) passes the TENANT's cloned tbl_agents
    id instead, since that's what agent_id means everywhere else in that
    path (memory/conversation tracking, etc.) — those are different id
    spaces. agent_file_path is the one thing that's always correct and
    consistent regardless of caller, since it's set once at import time
    and always points at .../custom_agents/agent_<prebuilt_id>/graph.py.
    """
    match = re.search(r"agent_(\d+)", agent_file_path)
    if not match:
        raise ValueError(
            f"Could not resolve prebuilt agent id from path: {agent_file_path}"
        )
    return int(match.group(1))


def ensure_process_running(agent_id: int, agent_file_path: str) -> int:
    """
    Ensures the custom agent's process is running and returns its port.

    Cross-worker safe: takes a DB row lock (SELECT ... FOR UPDATE) on the
    agent's PrebuiltAgent row before deciding whether to start a process,
    so two workers racing to handle the same agent's first call can never
    both start duplicate processes.

    `agent_id` is whatever the caller identifies this agent as (may be a
    tenant's cloned tbl_agents id, not the prebuilt template's id) — used
    only for logging/cache-key purposes. The actual registry lookup always
    uses the prebuilt template's id, resolved from agent_file_path, since
    that's the id space custom_agent_port actually lives in.
    """
    prebuilt_agent_id = _resolve_prebuilt_agent_id(agent_file_path)

    cached = _local_process_cache.get(prebuilt_agent_id)
    if cached and _is_process_alive(cached["pid"]) and _health_check(cached["port"]):
        return cached["port"]

    conn = _get_db_connection()
    try:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute(
                "SELECT custom_agent_port FROM tbl_prebuilt_agents "
                "WHERE prebuilt_agent_id = %s FOR UPDATE",
                (prebuilt_agent_id,),
            )
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                raise ValueError(f"No PrebuiltAgent found with id {prebuilt_agent_id}")

            existing_port = row[0]

            if existing_port and _health_check(existing_port):
                conn.commit()
                _local_process_cache[prebuilt_agent_id] = {
                    "pid": None,
                    "port": existing_port,
                }
                return existing_port

            port = _find_free_port()
            process = subprocess.Popen(
                [
                    sys.executable,
                    RUNNER_SCRIPT,
                    "--agent-file", agent_file_path,
                    "--port", str(port),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            deadline = time.time() + STARTUP_TIMEOUT_SECONDS
            started = False
            while time.time() < deadline:
                if _health_check(port, timeout=1.0):
                    started = True
                    break
                time.sleep(0.3)

            if not started:
                process.kill()
                conn.rollback()
                raise RuntimeError(
                    f"Custom agent {prebuilt_agent_id} (caller agent_id={agent_id}) "
                    f"process failed to start within {STARTUP_TIMEOUT_SECONDS}s on port {port}"
                )

            cur.execute(
                "UPDATE tbl_prebuilt_agents SET custom_agent_port = %s "
                "WHERE prebuilt_agent_id = %s",
                (port, prebuilt_agent_id),
            )
            conn.commit()

        _local_process_cache[prebuilt_agent_id] = {"pid": process.pid, "port": port}
        return port
    finally:
        conn.close()


def call_agent(
    agent_id: int,
    agent_file_path: str,
    task_input: dict,
    llm_config: dict,
    tools_config: dict,
    tool_tokens: dict = None,
    tenant_id: str = None,
) -> dict:
    """
    Ensures the agent's process is running, then calls it with a hard
    timeout. Always returns a dict with "response" and "error" keys —
    never raises — so callers can safely wrap this into the platform's
    standard Response shape even on failure.

    tools_config/tool_tokens/tenant_id are forwarded as-is to the runner
    subprocess, which uses them only to proxy tools.call(...) back into
    this service's /internal/tools/call — the actual MCP call always
    happens here, never inside the uploaded code's process.
    """
    try:
        port = ensure_process_running(agent_id, agent_file_path)
    except Exception as exc:
        logger.exception("Failed to start custom agent %s", agent_id)
        return {"response": "", "error": f"Failed to start custom agent process: {exc}"}

    try:
        r = httpx.post(
            f"http://127.0.0.1:{port}/run",
            json={
                "task_input": task_input,
                "llm_config": llm_config,
                "tools_config": tools_config,
                "tool_tokens": tool_tokens or {},
                "tenant_id": tenant_id,
            },
            timeout=CALL_TIMEOUT_SECONDS,
        )
        r.raise_for_status()
        return r.json()
    except httpx.TimeoutException:
        return {
            "response": "",
            "error": f"Custom agent {agent_id} timed out after {CALL_TIMEOUT_SECONDS}s",
        }
    except Exception as exc:
        logger.exception("Custom agent %s call failed", agent_id)
        return {"response": "", "error": f"Custom agent call failed: {exc}"}


def smoke_test_agent_code(agent_file_path: str, timeout: float = 30.0) -> dict:
    """
    One-off, throwaway verification that uploaded code actually runs —
    used during import, BEFORE any PrebuiltAgent DB row exists for it.

    Deliberately does NOT use ensure_process_running/the DB registry:
    at smoke-test time there is no agent_id to register against yet
    (the caller is deciding whether to create the row based on this
    result). Spins up a throwaway process on a free port, makes one
    call, always tears the process down afterward — win or lose.

    Returns {"response": ..., "error": ...} — same shape as call_agent.
    """
    try:
        port = _find_free_port()
    except Exception as exc:
        return {"response": "", "error": f"Could not allocate a port for smoke test: {exc}"}

    process = subprocess.Popen(
        [
            sys.executable,
            RUNNER_SCRIPT,
            "--agent-file", agent_file_path,
            "--port", str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        deadline = time.time() + STARTUP_TIMEOUT_SECONDS
        started = False
        while time.time() < deadline:
            if _health_check(port, timeout=1.0):
                started = True
                break
            time.sleep(0.3)

        if not started:
            return {"response": "", "error": "Smoke test process failed to start"}

        try:
            r = httpx.post(
                f"http://127.0.0.1:{port}/run",
                json={
                    "task_input": {"task": "smoke test — respond with any short confirmation"},
                    "llm_config": {},
                    "tools_config": {},
                },
                timeout=timeout,
            )
            r.raise_for_status()
            return r.json()
        except httpx.TimeoutException:
            return {"response": "", "error": f"Smoke test timed out after {timeout}s"}
        except Exception as exc:
            return {"response": "", "error": f"Smoke test call failed: {exc}"}
    finally:
        process.kill()
        process.wait(timeout=5)

