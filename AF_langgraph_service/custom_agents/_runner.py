"""
_runner.py

Platform-owned generic wrapper for custom-code agents. Uploaders never
write this file — it is the ONE reusable script that:

  1. Dynamically imports a given graph.py (pointed at via --agent-file)
  2. Finds its run_agent(task_input, llm, tools) function
  3. Serves it over a single internal HTTP route (POST /run)

Launched as its own OS subprocess by custom_agent_process_manager.py, so
a crash or hang here can never affect the main langgraph-service process.

Usage:
    python _runner.py --agent-file /path/to/agent_142/graph.py --port 9001
"""

import argparse
import importlib.util
import logging
import os
import sys
import traceback

import httpx
from fastapi import FastAPI
from pydantic import BaseModel
import uvicorn

logger = logging.getLogger("custom_agent_runner")

ENTRYPOINT_FUNCTION_NAME = "run_agent"

# Same container as the main langgraph-service (see docker-compose.yml /
# Dockerfile EXPOSE 8003) — this subprocess reaches back over loopback
# rather than duplicating any MCP-calling/auth logic here.
LANGGRAPH_INTERNAL_URL = os.environ.get("LANGGRAPH_INTERNAL_URL", "http://127.0.0.1:8003")
TOOL_CALL_TIMEOUT_SECONDS = 60


class RunRequest(BaseModel):
    task_input: dict
    llm_config: dict
    tools_config: dict
    tool_tokens: dict = {}
    tenant_id: str | None = None


class RunResponse(BaseModel):
    response: str = ""
    error: str | None = None


class ToolCallError(Exception):
    """Raised for infrastructure/config problems calling a platform tool —
    not for the tool's own business-logic errors, which come back as a
    normal result (matching how every other agent type already sees them)."""


class ToolCaller:
    """
    Handed to uploaded graph.py as the `tools` argument of run_agent().

    Uploaded code never gets network access or credentials directly (the
    import-time denylist still blocks socket/requests/etc.) — instead it
    calls back into the platform, which does the actual MCP HTTP call
    using the exact same tool-building logic (create_tools/connect_mcp)
    every standard React/Planner agent already uses.
    """

    def __init__(self, tools_config: dict, tool_tokens: dict, tenant_id: str | None):
        self._tools_config = tools_config or {}
        self._tool_tokens = tool_tokens or {}
        self._tenant_id = tenant_id

    def list(self) -> list[str]:
        """Return the callable tool names, e.g. ['Gmail.send_gmail', ...]."""
        names = []
        for category, actions in self._tools_config.items():
            for action_def in actions or []:
                action = (action_def or {}).get("action")
                if action:
                    names.append(f"{category}.{action}")
        return names

    def call(self, tool_name: str, **parameters):
        """
        Invoke a platform tool by name, e.g. tools.call("Gmail.send_gmail",
        to="a@b.com", subject="Hi", body="Hello").

        Returns whatever the tool produced on success. Raises ToolCallError
        only for setup problems (unknown tool name, internal service
        unreachable) — a failed tool call itself (bad credentials, remote
        API error, etc.) comes back as part of the return value instead of
        raising, same as it does for every other agent type today.
        """
        token = os.environ.get("INTERNAL_SERVICE_TOKEN")
        if not token:
            raise ToolCallError("INTERNAL_SERVICE_TOKEN is not configured for this service")

        try:
            r = httpx.post(
                f"{LANGGRAPH_INTERNAL_URL}/internal/tools/call",
                json={
                    "tenant_id": self._tenant_id,
                    "tool_name": tool_name,
                    "parameters": parameters,
                    "tools_config": self._tools_config,
                    "tool_tokens": self._tool_tokens,
                },
                headers={"X-Internal-Service-Token": token},
                timeout=TOOL_CALL_TIMEOUT_SECONDS,
            )
            r.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ToolCallError(f"Tool '{tool_name}' timed out") from exc
        except Exception as exc:
            raise ToolCallError(f"Could not reach tool-calling service: {exc}") from exc

        body = r.json()
        if body.get("error"):
            raise ToolCallError(body["error"])
        return body.get("result")


def load_agent_module(agent_file_path: str):
    """
    Dynamically import the uploaded graph.py (and any sibling files it
    imports) as a package, so relative/sibling imports between files in
    the same uploaded bundle resolve correctly.
    """
    import os

    agent_dir = os.path.dirname(os.path.abspath(agent_file_path))
    if agent_dir not in sys.path:
        # Sibling files in the same bundle (e.g. helpers.py) must be
        # importable by graph.py via plain `import helpers`.
        sys.path.insert(0, agent_dir)

    spec = importlib.util.spec_from_file_location("uploaded_graph", agent_file_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    if not hasattr(module, ENTRYPOINT_FUNCTION_NAME):
        raise AttributeError(
            f"{agent_file_path} does not define {ENTRYPOINT_FUNCTION_NAME}(...)"
        )
    return getattr(module, ENTRYPOINT_FUNCTION_NAME)


def build_llm(llm_config: dict):
    """
    Build a minimal, safe LLM handle from platform-supplied config.
    Uploaded code never sees raw provider credentials directly —
    it only ever receives whatever this function decides to hand it.
    """
    return llm_config


def build_tools(tools_config: dict, tool_tokens: dict, tenant_id: str | None):
    """
    Build a minimal, safe tools handle from platform-supplied config.
    Same principle as build_llm: uploaded code never manages its own
    tool credentials — it only ever gets a ToolCaller.call(name, **kwargs).
    """
    return ToolCaller(tools_config, tool_tokens, tenant_id)


def create_app(agent_file_path: str) -> FastAPI:
    app = FastAPI()
    run_agent_fn = load_agent_module(agent_file_path)

    @app.post("/run", response_model=RunResponse)
    async def run(req: RunRequest):
        llm = build_llm(req.llm_config)
        tools = build_tools(req.tools_config, req.tool_tokens, req.tenant_id)
        try:
            import inspect

            if inspect.iscoroutinefunction(run_agent_fn):
                result = await run_agent_fn(req.task_input, llm, tools)
            else:
                result = run_agent_fn(req.task_input, llm, tools)
        except Exception as exc:
            logger.exception("custom agent run_agent() raised")
            return RunResponse(response="", error=f"{type(exc).__name__}: {exc}")

        if isinstance(result, dict) and "response" in result:
            return RunResponse(response=str(result["response"]))
        return RunResponse(response="", error="run_agent() did not return {'response': ...}")

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent-file", required=True)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()

    try:
        app = create_app(args.agent_file)
    except Exception:
        traceback.print_exc()
        sys.exit(1)

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

