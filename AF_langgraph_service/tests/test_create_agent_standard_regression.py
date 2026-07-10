"""
Characterization test for /create_agent's behavior on STANDARD agent
requests — written BEFORE the execution_mode branch was added, so it
proves the branch introduces zero behavior change for existing callers
who never send execution_mode at all (or send "standard" explicitly).

Requires QDRANT_URL / OPENAI_API_KEY / ANTHROPIC_API_KEY set (dummy
values are fine — this test only exercises the deterministic, network-free
preflight validation path, never a real LLM call).
"""
import os
import sys

os.environ.setdefault("QDRANT_URL", "http://13.200.211.217:6333")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
sys.path.insert(0, "/root/botBuilder/AF_master/AF_langgraph_service")

from fastapi.testclient import TestClient
import app as app_module

client = TestClient(app_module.app)

EXPECTED_BASELINE_STATUS = 422
EXPECTED_BASELINE_BODY = {
    "detail": {
        "success": False,
        "error": "Knowledge base missing",
        "message": "Task explicitly requests KB usage, but config.knowledge_bases is empty.",
        "hint": "Attach knowledge_bases/default_kb_id in create_agent payload or remove KB-only instructions.",
    }
}


def _standard_agent_payload(execution_mode_field: dict) -> dict:
    return {
        "task": "Please summarize the answer using knowledge base data",
        "config": {
            "name": "Standard Test Agent",
            "description": "A regular standard agent",
            "llm_provider": "openai",
            "llm_model": "gpt-4-turbo",
            "tools_config": {},
            **execution_mode_field,
        },
        "parameters": {},
        "tenant_id": "test-tenant",
    }


def test_standard_agent_no_execution_mode_field_at_all():
    """
    Simulates an old-style caller who has never heard of execution_mode
    (e.g. a not-yet-updated version of monorepo/agent_executor.py).
    Must behave identically to before this feature existed.
    """
    payload = _standard_agent_payload({})
    r = client.post("/create_agent", json=payload)
    assert r.status_code == EXPECTED_BASELINE_STATUS, r.text
    assert r.json() == EXPECTED_BASELINE_BODY


def test_standard_agent_explicit_execution_mode_standard():
    """
    A caller that explicitly sends execution_mode="standard" must behave
    identically to a caller that omits it entirely.
    """
    payload = _standard_agent_payload({"execution_mode": "standard"})
    r = client.post("/create_agent", json=payload)
    assert r.status_code == EXPECTED_BASELINE_STATUS, r.text
    assert r.json() == EXPECTED_BASELINE_BODY


def test_agent_config_defaults_execution_mode_to_standard():
    """
    Direct pydantic-level check: AgentConfig must default execution_mode
    to "standard" when omitted, so old requests are never silently
    misrouted to the custom-code path.
    """
    config = app_module.AgentConfig(
        name="x", description="x", llm_provider="openai", llm_model="gpt-4-turbo"
    )
    assert config.execution_mode == "standard"
    assert config.custom_code_path is None


if __name__ == "__main__":
    test_standard_agent_no_execution_mode_field_at_all()
    print("PASS: no execution_mode field at all -> unchanged behavior")
    test_standard_agent_explicit_execution_mode_standard()
    print("PASS: explicit execution_mode=standard -> unchanged behavior")
    test_agent_config_defaults_execution_mode_to_standard()
    print("PASS: AgentConfig defaults execution_mode to standard")
    print()
    print("ALL CHARACTERIZATION TESTS PASSED")

