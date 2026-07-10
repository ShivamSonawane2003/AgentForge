# Custom Code Agent Import — Foundations (Plan 1 of 4) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the database columns and static (non-executing) code validators needed to accept a superadmin-uploaded "custom code agent" bundle (`agent.json` + `graph.py` + optional supporting `.py` files), before any execution or storage wiring exists.

**Architecture:** `PrebuiltAgent` gains three new columns (`execution_mode`, `custom_code_path`, `custom_agent_port`) via both a SQLAlchemy model change and an idempotent SQL migration (this repo's established convention for real schema changes — see Task 2's regression-safety note on why Alembic's `upgrade head` is unsafe here). A new `CustomAgentCodeValidator` service performs three purely static checks using Python's `ast` module — it never executes uploaded code: (1) confirms an entrypoint function `run_agent(task_input, llm, tools)` exists in the designated entry file, (2) scans every `.py` file in the bundle for denied imports, (3) scans every `.py` file for denied dangerous-builtin calls (`eval`, `exec`, `open`, etc.). This plan produces a working, independently testable validator with zero dependency on Flask, the database, or any other service — later plans (import pipeline wiring, execution engine, infra) build on top of it.

**Tech Stack:** Python 3.11, `ast` (stdlib, no new dependency), SQLAlchemy, raw SQL migrations (`psql`, not Alembic — see Task 2), `unittest` (matches this repo's existing test convention — see `AF_service/tests/test_business_logic.py` and `AF_service/tests/test_models.py`).

## Global Constraints

- Python version: 3.11 (matches `AF_service/Dockerfile` and `AF_langgraph_service/Dockerfile`, both `FROM python:3.11-slim`)
- No new pip dependencies — this plan only uses `ast`, already in the standard library
- This plan performs **zero code execution** of uploaded content — every check in this plan is static (AST parsing only). Smoke-testing (which does execute code) is out of scope for this plan and belongs in Plan 2 (import pipeline wiring)
- Test style: `unittest.TestCase`, matching `AF_service/tests/test_business_logic.py` and `AF_service/tests/test_models.py` — not `pytest`-style bare functions
- Model tests use `db.create_all()` against an in-memory SQLite DB (see `AF_service/tests/test_models.py:18-36`) — the SQL migration file is a separate production-deployment artifact, not what the test suite exercises
- **Schema migrations use standalone idempotent `.sql` files** (see `AF_service/migrations/add_agent_import_columns.sql`), **not `alembic upgrade head`** — confirmed during gap review that 9 of 46 files under `AF_service/migrations/versions/` have `down_revision = None` (disconnected chains), so `alembic upgrade head` is not a reliable path against this repo's real migration history. Every `ALTER TABLE` in this plan must use `ADD COLUMN IF NOT EXISTS` and be safe to run more than once.
- File encoding: uploaded `.py` source is read and validated as UTF-8 text; a `UnicodeDecodeError` or `SyntaxError` while parsing must be caught and returned as a validation error string, never allowed to raise and crash the caller (matches the existing defensive pattern in `AF_service/app/services/agent_parser.py:349-373`)

---

### Task 1: Add `execution_mode`, `custom_code_path`, `custom_agent_port` columns to `PrebuiltAgent`

**Files:**
- Modify: `AF_service/app/models/prebuilt_agent.py:16-122`
- Test: `AF_service/tests/test_prebuilt_agent_model.py` (new file)

**Interfaces:**
- Consumes: nothing (first task)
- Produces: `PrebuiltAgent.execution_mode` (`str`, default `"standard"`), `PrebuiltAgent.custom_code_path` (`str | None`), `PrebuiltAgent.custom_agent_port` (`int | None`). `PrebuiltAgent.to_dict()` includes `"execution_mode"` in its output dict. `custom_code_path` and `custom_agent_port` are intentionally **excluded** from `to_dict()` — they're server-internal file-system/process details, not something the frontend or API consumers need to see.

- [ ] **Step 1: Write the failing test**

Create `AF_service/tests/test_prebuilt_agent_model.py`:

```python
"""
PrebuiltAgent model tests — execution_mode / custom code fields.
Uses SQLite in-memory so no real DB needed.
"""
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

os.environ.setdefault("FLASK_ENV", "testing")
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret")
os.environ.setdefault("SECRET_KEY", "test-secret")
os.environ.setdefault("LLM_ENCRYPTION_KEY", "vX3Kx5q7vT3TQqgq2YQ0nO1E7iH2F7k6Hn5s3aQbYq8=")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
sys.path.insert(0, "/root/botBuilder/AF_master/AF_service")


def _make_app():
    with patch("spacy.load", return_value=MagicMock()), \
         patch("qdrant_client.QdrantClient", return_value=MagicMock()):
        from flask import Flask
        from flask_jwt_extended import JWTManager
        app = Flask(__name__)
        app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            JWT_SECRET_KEY="test-jwt-secret",
            SECRET_KEY="test-secret",
        )
        from app.models import db
        db.init_app(app)
        JWTManager(app)
        with app.app_context():
            db.create_all()
        return app, db


class TestPrebuiltAgentCustomCodeFields(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app, cls.db = _make_app()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.session = self.db.session

    def tearDown(self):
        self.session.rollback()
        self.ctx.pop()

    def test_execution_mode_defaults_to_standard(self):
        from app.models.prebuilt_agent import PrebuiltAgent
        agent = PrebuiltAgent(
            agent_name="Test Agent",
            llm_provider="openai",
            llm_model="gpt-4-turbo",
        )
        self.session.add(agent)
        self.session.commit()
        self.assertEqual(agent.execution_mode, "standard")
        self.assertIsNone(agent.custom_code_path)
        self.assertIsNone(agent.custom_agent_port)

    def test_execution_mode_can_be_set_to_custom_code(self):
        from app.models.prebuilt_agent import PrebuiltAgent
        agent = PrebuiltAgent(
            agent_name="Custom Agent",
            llm_provider="openai",
            llm_model="gpt-4-turbo",
            execution_mode="custom_code",
            custom_code_path="custom_agents/agent_1/graph.py",
        )
        self.session.add(agent)
        self.session.commit()
        self.assertEqual(agent.execution_mode, "custom_code")
        self.assertEqual(agent.custom_code_path, "custom_agents/agent_1/graph.py")
        self.assertIsNone(agent.custom_agent_port)

    def test_custom_agent_port_settable_after_process_start(self):
        from app.models.prebuilt_agent import PrebuiltAgent
        agent = PrebuiltAgent(
            agent_name="Custom Agent",
            llm_provider="openai",
            llm_model="gpt-4-turbo",
            execution_mode="custom_code",
            custom_code_path="custom_agents/agent_2/graph.py",
        )
        self.session.add(agent)
        self.session.commit()
        agent.custom_agent_port = 9001
        self.session.commit()
        self.assertEqual(agent.custom_agent_port, 9001)

    def test_to_dict_includes_execution_mode_but_not_internal_fields(self):
        from app.models.prebuilt_agent import PrebuiltAgent
        agent = PrebuiltAgent(
            agent_name="Custom Agent",
            llm_provider="openai",
            llm_model="gpt-4-turbo",
            execution_mode="custom_code",
            custom_code_path="custom_agents/agent_3/graph.py",
            custom_agent_port=9002,
        )
        self.session.add(agent)
        self.session.commit()
        result = agent.to_dict()
        self.assertEqual(result["execution_mode"], "custom_code")
        self.assertNotIn("custom_code_path", result)
        self.assertNotIn("custom_agent_port", result)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_prebuilt_agent_model.py -v`
Expected: FAIL — `AttributeError` or similar, since `execution_mode` doesn't exist on `PrebuiltAgent` yet (or `TypeError: 'execution_mode' is an invalid keyword argument`).

- [ ] **Step 3: Add the columns to the model**

In `AF_service/app/models/prebuilt_agent.py`, locate the `PrebuiltAgent` class's `# Status & Visibility` section (currently lines 66-68):

```python
    # Status & Visibility
    is_active = Column(Boolean, default=True)
    is_public = Column(Boolean, default=True)
```

Replace with:

```python
    # Status & Visibility
    is_active = Column(Boolean, default=True)
    is_public = Column(Boolean, default=True)

    # Custom Code Execution
    # execution_mode: 'standard' (built from config, existing behavior) or
    # 'custom_code' (runs an uploaded graph.py via an isolated subprocess)
    execution_mode = Column(String(20), default='standard', nullable=False)
    custom_code_path = Column(String(500))  # relative path to the saved graph.py, e.g. custom_agents/agent_142/graph.py
    custom_agent_port = Column(Integer)  # set once the agent's process has been lazily started; None until then
```

Then in the same file's `to_dict()` method, locate this line (currently around line 117):

```python
            "is_public": self.is_public,
```

Add directly after it:

```python
            "is_public": self.is_public,
            "execution_mode": self.execution_mode,
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_prebuilt_agent_model.py -v`
Expected: PASS — all 4 tests green.

- [ ] **Step 5: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/app/models/prebuilt_agent.py AF_service/tests/test_prebuilt_agent_model.py
git commit -m "feat: add execution_mode, custom_code_path, custom_agent_port to PrebuiltAgent"
```

---

### Task 2: Idempotent SQL migration for the new columns

**⚠️ Regression-safety note (found during gap review):** this repo's `AF_service/migrations/versions/` directory has **9 of 46 files with `down_revision = None`** — i.e. at least 9 disconnected migration chains, not one linear history. Running `alembic upgrade head` in this state typically errors with "Multiple head revisions are present," and could behave unpredictably against the real production database if it doesn't. This repo's actual established convention for real schema changes is a standalone, idempotent `.sql` file applied directly (see `AF_service/migrations/add_agent_import_columns.sql` — uses `ADD COLUMN IF NOT EXISTS`, safe to run more than once, documented via `COMMENT ON COLUMN`). This task follows that proven-safe convention instead of `alembic upgrade head`, specifically so this migration can't collide with the existing multi-head situation.

**Files:**
- Create: `AF_service/migrations/add_custom_code_fields_to_prebuilt_agents.sql`

**Interfaces:**
- Consumes: the three columns defined in Task 1's model change (must match column names/types exactly)
- Produces: a runnable, idempotent SQL migration for production deployment (this task has no automated test — schema changes in this repo are applied manually against the real Postgres database via these standalone `.sql` files, not via `alembic upgrade head`; the in-memory SQLite test suite from Task 1 already exercises the equivalent schema via `db.create_all()`)

- [ ] **Step 1: Write the migration file**

Create `AF_service/migrations/add_custom_code_fields_to_prebuilt_agents.sql`:

```sql
-- Migration: Add custom-code execution fields to tbl_prebuilt_agents
-- Run this once against your PostgreSQL database.
-- Safe to run multiple times (uses IF NOT EXISTS).

ALTER TABLE tbl_prebuilt_agents
  ADD COLUMN IF NOT EXISTS execution_mode     VARCHAR(20) NOT NULL DEFAULT 'standard',
  ADD COLUMN IF NOT EXISTS custom_code_path   VARCHAR(500) DEFAULT NULL,
  ADD COLUMN IF NOT EXISTS custom_agent_port  INTEGER      DEFAULT NULL;

-- execution_mode values:
--   'standard'    → built from config at call time (existing behavior, default for all current rows)
--   'custom_code' → runs an uploaded graph.py via an isolated subprocess

COMMENT ON COLUMN tbl_prebuilt_agents.execution_mode    IS 'standard (built from config) or custom_code (runs uploaded graph.py)';
COMMENT ON COLUMN tbl_prebuilt_agents.custom_code_path  IS 'Relative path to the saved graph.py, e.g. custom_agents/agent_142/graph.py. NULL for standard agents.';
COMMENT ON COLUMN tbl_prebuilt_agents.custom_agent_port IS 'Port the agent process is lazily started on. NULL until first real call.';
```

- [ ] **Step 2: Verify the migration applies cleanly against a local/staging Postgres**

Run: `psql "$SQLALCHEMY_DATABASE_URI" -f AF_service/migrations/add_custom_code_fields_to_prebuilt_agents.sql`
Expected: no errors; then confirm the columns exist and every existing row got the default:
Run: `psql "$SQLALCHEMY_DATABASE_URI" -c "SELECT execution_mode, COUNT(*) FROM tbl_prebuilt_agents GROUP BY execution_mode;"`
Expected output: a single row, `execution_mode = standard`, with a count matching the current total number of prebuilt agents — confirms every existing row (including the 7 active / 29 granted agents already in production) got the default cleanly and none were altered otherwise.

- [ ] **Step 3: Verify re-running the migration is a safe no-op**

Run the same `psql -f` command from Step 2 a second time.
Expected: no errors, no duplicate-column errors (confirms the `IF NOT EXISTS` guards work) — this repo's other `.sql` migrations rely on this same safety property, so this one must match it.

- [ ] **Step 4: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/migrations/add_custom_code_fields_to_prebuilt_agents.sql
git commit -m "feat: add idempotent SQL migration for PrebuiltAgent custom-code columns"
```

---

### Task 3: Entrypoint-existence validator (`validate_entrypoint`)

**Files:**
- Create: `AF_service/app/services/custom_agent_validator.py`
- Test: `AF_service/tests/test_custom_agent_validator.py` (new file)

**Interfaces:**
- Consumes: nothing (pure function, no DB/Flask dependency)
- Produces: `CustomAgentCodeValidator.validate_entrypoint(source: str, filename: str) -> dict` returning `{"valid": bool, "errors": list[str]}`. This exact return shape (`valid`/`errors` keys) matches the existing `PrebuiltAgentValidator.validate()` convention in `AF_service/app/services/prebuilt_agent_validator.py:106-111`, so later tasks/plans can treat both validators uniformly.

- [ ] **Step 1: Write the failing test**

Create `AF_service/tests/test_custom_agent_validator.py`:

```python
"""
Static (non-executing) validators for uploaded custom-agent Python code.
No DB, no Flask, no external services needed — pure ast parsing.
"""
import sys
import unittest

sys.path.insert(0, "/root/botBuilder/AF_master/AF_service")

from app.services.custom_agent_validator import CustomAgentCodeValidator


class TestValidateEntrypoint(unittest.TestCase):

    def setUp(self):
        self.validator = CustomAgentCodeValidator()

    def test_valid_entrypoint_passes(self):
        source = (
            "def run_agent(task_input, llm, tools):\n"
            "    return {'response': 'ok'}\n"
        )
        result = self.validator.validate_entrypoint(source, "graph.py")
        self.assertTrue(result["valid"])
        self.assertEqual(result["errors"], [])

    def test_missing_entrypoint_fails(self):
        source = (
            "def some_other_function(x):\n"
            "    return x\n"
        )
        result = self.validator.validate_entrypoint(source, "graph.py")
        self.assertFalse(result["valid"])
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("run_agent(task_input, llm, tools)", result["errors"][0])

    def test_wrong_param_count_fails(self):
        source = (
            "def run_agent(task_input, llm):\n"
            "    return {'response': 'ok'}\n"
        )
        result = self.validator.validate_entrypoint(source, "graph.py")
        self.assertFalse(result["valid"])
        self.assertIn("run_agent(task_input, llm, tools)", result["errors"][0])

    def test_async_entrypoint_is_accepted(self):
        source = (
            "async def run_agent(task_input, llm, tools):\n"
            "    return {'response': 'ok'}\n"
        )
        result = self.validator.validate_entrypoint(source, "graph.py")
        self.assertTrue(result["valid"])

    def test_syntax_error_returns_clean_validation_error(self):
        source = "def run_agent(task_input, llm, tools:\n    pass\n"  # missing paren
        result = self.validator.validate_entrypoint(source, "graph.py")
        self.assertFalse(result["valid"])
        self.assertIn("syntax error", result["errors"][0].lower())


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.services.custom_agent_validator'`

- [ ] **Step 3: Write minimal implementation**

Create `AF_service/app/services/custom_agent_validator.py`:

```python
"""
custom_agent_validator.py

Static (non-executing) validators for superadmin-uploaded custom-agent
Python code. Uses ast parsing only — never imports or runs uploaded code.

KEY DIFFERENCE from prebuilt_agent_validator.py:
  - That module validates the agent.json CONFIG.
  - This module validates the graph.py / supporting .py CODE.
"""

import ast
import logging

logger = logging.getLogger(__name__)

ENTRYPOINT_FUNCTION_NAME = "run_agent"
ENTRYPOINT_PARAM_COUNT = 3  # task_input, llm, tools


class CustomAgentCodeValidator:
    """
    Validates uploaded custom-agent code without ever executing it.
    """

    def validate_entrypoint(self, source: str, filename: str) -> dict:
        """
        Confirm `source` defines a top-level function (sync or async)
        named run_agent(task_input, llm, tools).

        Returns:
            {"valid": True/False, "errors": [...]}
        """
        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as exc:
            return {
                "valid": False,
                "errors": [f"{filename}: Python syntax error: {exc}"],
            }

        for node in ast.walk(tree):
            is_function_def = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            if is_function_def and node.name == ENTRYPOINT_FUNCTION_NAME:
                param_count = len(node.args.args)
                if param_count == ENTRYPOINT_PARAM_COUNT:
                    return {"valid": True, "errors": []}

        return {
            "valid": False,
            "errors": [
                f"{filename}: must define a top-level function: "
                f"{ENTRYPOINT_FUNCTION_NAME}(task_input, llm, tools)"
            ],
        }
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: PASS — all 5 tests green.

- [ ] **Step 5: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/app/services/custom_agent_validator.py AF_service/tests/test_custom_agent_validator.py
git commit -m "feat: add entrypoint-existence validator for custom agent code"
```

---

### Task 4: Denied-import scanner (`scan_denied_imports`)

**Files:**
- Modify: `AF_service/app/services/custom_agent_validator.py`
- Test: `AF_service/tests/test_custom_agent_validator.py`

**Interfaces:**
- Consumes: nothing new
- Produces: `CustomAgentCodeValidator.scan_denied_imports(source: str, filename: str) -> list[str]` — returns a list of human-readable error strings (empty list if the file is clean). Later tasks in this plan call this per-file across every `.py` file in an uploaded bundle.

- [ ] **Step 1: Write the failing test**

Append to `AF_service/tests/test_custom_agent_validator.py` (add this class, keep the existing one):

```python
class TestScanDeniedImports(unittest.TestCase):

    def setUp(self):
        self.validator = CustomAgentCodeValidator()

    def test_clean_imports_pass(self):
        source = (
            "import json\n"
            "from typing import Any\n"
            "from langgraph.graph import StateGraph\n"
        )
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(errors, [])

    def test_import_os_is_denied(self):
        source = "import os\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("os", errors[0])
        self.assertIn("graph.py", errors[0])

    def test_from_os_import_path_is_denied(self):
        source = "from os import path\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("os", errors[0])

    def test_import_subprocess_is_denied(self):
        source = "import subprocess\n"
        errors = self.validator.scan_denied_imports(source, "helpers.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("subprocess", errors[0])
        self.assertIn("helpers.py", errors[0])

    def test_import_requests_is_denied(self):
        # Uploaded code must never make its own outbound network calls —
        # LLM/tool access is always platform-injected, never self-fetched.
        source = "import requests\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("requests", errors[0])

    def test_import_urllib_is_denied(self):
        source = "import urllib.request\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("urllib", errors[0])

    def test_from_http_client_import_is_denied(self):
        source = "from http.client import HTTPConnection\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("http", errors[0])

    def test_import_pickle_is_denied(self):
        # pickle/marshal deserialization is a known RCE vector — same
        # severity class as eval/exec, must be denied at the import level.
        source = "import pickle\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("pickle", errors[0])

    def test_import_marshal_is_denied(self):
        source = "import marshal\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("marshal", errors[0])

    def test_import_smtplib_ftplib_telnetlib_are_denied(self):
        source = "import smtplib\nimport ftplib\nimport telnetlib\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 3)

    def test_multiple_denied_imports_all_reported(self):
        source = "import os\nimport socket\nimport json\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 2)

    def test_syntax_error_returns_clean_error_not_crash(self):
        source = "import os\nimport (((\n"
        errors = self.validator.scan_denied_imports(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("syntax error", errors[0].lower())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: FAIL — `AttributeError: 'CustomAgentCodeValidator' object has no attribute 'scan_denied_imports'`

- [ ] **Step 3: Write minimal implementation**

In `AF_service/app/services/custom_agent_validator.py`, add this constant near the top (after `ENTRYPOINT_PARAM_COUNT`):

```python
DENIED_IMPORT_MODULES = {
    # Process / OS control
    "os", "subprocess", "sys", "shutil", "ctypes",
    "importlib", "pty", "signal", "resource", "multiprocessing",
    # Networking — uploaded code must never make its own outbound calls;
    # LLM/tool access is always platform-injected, never self-fetched.
    "socket", "requests", "urllib", "http", "ftplib", "smtplib",
    "telnetlib", "xmlrpc", "socketserver",
    # Deserialization — pickle/marshal are known RCE vectors, same
    # severity class as eval/exec.
    "pickle", "marshal",
}
```

Then add this method to the `CustomAgentCodeValidator` class (after `validate_entrypoint`):

```python
    def scan_denied_imports(self, source: str, filename: str) -> list:
        """
        Scan `source` for any import of a module in DENIED_IMPORT_MODULES.
        Checks both `import x` and `from x import y` forms, including
        dotted submodules (e.g. `import os.path` is still denied via `os`).

        Returns a list of error strings; empty list means the file is clean.
        """
        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as exc:
            return [f"{filename}: Python syntax error: {exc}"]

        errors = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_module = alias.name.split(".")[0]
                    if root_module in DENIED_IMPORT_MODULES:
                        errors.append(
                            f"{filename}: import of '{root_module}' is not allowed"
                        )
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_module = node.module.split(".")[0]
                    if root_module in DENIED_IMPORT_MODULES:
                        errors.append(
                            f"{filename}: import from '{root_module}' is not allowed"
                        )
        return errors
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: PASS — all tests green (17 total so far).

- [ ] **Step 5: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/app/services/custom_agent_validator.py AF_service/tests/test_custom_agent_validator.py
git commit -m "feat: add denied-import scanner for custom agent code"
```

---

### Task 5: Denied dangerous-builtin-call scanner (`scan_denied_builtins`)

**Files:**
- Modify: `AF_service/app/services/custom_agent_validator.py`
- Test: `AF_service/tests/test_custom_agent_validator.py`

**Interfaces:**
- Consumes: nothing new
- Produces: `CustomAgentCodeValidator.scan_denied_builtins(source: str, filename: str) -> list[str]` — same return shape as `scan_denied_imports`.

- [ ] **Step 1: Write the failing test**

Append to `AF_service/tests/test_custom_agent_validator.py`:

```python
class TestScanDeniedBuiltins(unittest.TestCase):

    def setUp(self):
        self.validator = CustomAgentCodeValidator()

    def test_clean_code_passes(self):
        source = (
            "def run_agent(task_input, llm, tools):\n"
            "    result = llm.invoke(task_input['task'])\n"
            "    return {'response': result}\n"
        )
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(errors, [])

    def test_eval_call_is_denied(self):
        source = "x = eval('1 + 1')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("eval", errors[0])

    def test_exec_call_is_denied(self):
        source = "exec('print(1)')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("exec", errors[0])

    def test_open_call_is_denied(self):
        source = "f = open('/etc/passwd')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("open", errors[0])

    def test_dunder_import_call_is_denied(self):
        source = "mod = __import__('os')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("__import__", errors[0])

    def test_compile_call_is_denied(self):
        source = "c = compile('1+1', '<string>', 'eval')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 1)
        self.assertIn("compile", errors[0])

    def test_multiple_denied_calls_all_reported(self):
        source = "eval('1')\nexec('2')\nopen('f')\n"
        errors = self.validator.scan_denied_builtins(source, "graph.py")
        self.assertEqual(len(errors), 3)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: FAIL — `AttributeError: 'CustomAgentCodeValidator' object has no attribute 'scan_denied_builtins'`

- [ ] **Step 3: Write minimal implementation**

In `AF_service/app/services/custom_agent_validator.py`, add this constant near `DENIED_IMPORT_MODULES`:

```python
DENIED_BUILTIN_CALLS = {"eval", "exec", "__import__", "open", "compile"}
```

Then add this method to `CustomAgentCodeValidator` (after `scan_denied_imports`):

```python
    def scan_denied_builtins(self, source: str, filename: str) -> list:
        """
        Scan `source` for direct calls to dangerous builtins
        (eval, exec, __import__, open, compile).

        Returns a list of error strings; empty list means the file is clean.
        """
        try:
            tree = ast.parse(source, filename=filename)
        except SyntaxError as exc:
            return [f"{filename}: Python syntax error: {exc}"]

        errors = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in DENIED_BUILTIN_CALLS:
                    errors.append(
                        f"{filename}: call to '{node.func.id}()' is not allowed"
                    )
        return errors
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: PASS — all tests green (24 total so far).

- [ ] **Step 5: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/app/services/custom_agent_validator.py AF_service/tests/test_custom_agent_validator.py
git commit -m "feat: add denied-builtin-call scanner for custom agent code"
```

---

### Task 6: Aggregate `validate_file` and bundle-level `validate_bundle`

**Files:**
- Modify: `AF_service/app/services/custom_agent_validator.py`
- Test: `AF_service/tests/test_custom_agent_validator.py`

**Interfaces:**
- Consumes: `validate_entrypoint`, `scan_denied_imports`, `scan_denied_builtins` (Tasks 3-5)
- Produces:
  - `CustomAgentCodeValidator.validate_file(source: str, filename: str, require_entrypoint: bool = False) -> dict` returning `{"valid": bool, "errors": list[str]}`
  - `CustomAgentCodeValidator.validate_bundle(files: dict, entrypoint_filename: str = "graph.py") -> dict` returning `{"valid": bool, "errors": list[str]}`, where `files` is `{filename: source_code}` for every `.py` file in the uploaded bundle. This is the function later plans (import pipeline wiring) will call directly — it is the single entry point into this whole module.

- [ ] **Step 1: Write the failing test**

Append to `AF_service/tests/test_custom_agent_validator.py`:

```python
class TestValidateFile(unittest.TestCase):

    def setUp(self):
        self.validator = CustomAgentCodeValidator()

    def test_entry_file_valid_and_clean_passes(self):
        source = (
            "def run_agent(task_input, llm, tools):\n"
            "    return {'response': 'ok'}\n"
        )
        result = self.validator.validate_file(source, "graph.py", require_entrypoint=True)
        self.assertTrue(result["valid"])
        self.assertEqual(result["errors"], [])

    def test_entry_file_missing_entrypoint_fails(self):
        source = "import json\n"
        result = self.validator.validate_file(source, "graph.py", require_entrypoint=True)
        self.assertFalse(result["valid"])
        self.assertEqual(len(result["errors"]), 1)

    def test_entry_file_with_denied_import_and_missing_entrypoint_reports_both(self):
        source = "import os\n"
        result = self.validator.validate_file(source, "graph.py", require_entrypoint=True)
        self.assertFalse(result["valid"])
        self.assertEqual(len(result["errors"]), 2)

    def test_supporting_file_does_not_require_entrypoint(self):
        source = "def helper():\n    return 42\n"
        result = self.validator.validate_file(source, "helpers.py", require_entrypoint=False)
        self.assertTrue(result["valid"])
        self.assertEqual(result["errors"], [])

    def test_supporting_file_with_denied_builtin_fails(self):
        source = "def helper():\n    return eval('1')\n"
        result = self.validator.validate_file(source, "helpers.py", require_entrypoint=False)
        self.assertFalse(result["valid"])
        self.assertEqual(len(result["errors"]), 1)


class TestValidateBundle(unittest.TestCase):

    def setUp(self):
        self.validator = CustomAgentCodeValidator()

    def test_valid_multi_file_bundle_passes(self):
        files = {
            "graph.py": (
                "from helpers import double\n"
                "def run_agent(task_input, llm, tools):\n"
                "    return {'response': double(21)}\n"
            ),
            "helpers.py": "def double(x):\n    return x * 2\n",
        }
        result = self.validator.validate_bundle(files)
        self.assertTrue(result["valid"])
        self.assertEqual(result["errors"], [])

    def test_missing_entry_file_fails(self):
        files = {"helpers.py": "def double(x):\n    return x * 2\n"}
        result = self.validator.validate_bundle(files)
        self.assertFalse(result["valid"])
        self.assertTrue(any("graph.py" in e for e in result["errors"]))

    def test_denied_import_in_supporting_file_fails_whole_bundle(self):
        files = {
            "graph.py": (
                "def run_agent(task_input, llm, tools):\n"
                "    return {'response': 'ok'}\n"
            ),
            "helpers.py": "import subprocess\n",
        }
        result = self.validator.validate_bundle(files)
        self.assertFalse(result["valid"])
        self.assertTrue(any("subprocess" in e for e in result["errors"]))
        self.assertTrue(any("helpers.py" in e for e in result["errors"]))

    def test_errors_from_multiple_files_are_all_collected(self):
        files = {
            "graph.py": "import os\n",  # missing entrypoint AND denied import
            "helpers.py": "eval('1')\n",  # denied builtin
        }
        result = self.validator.validate_bundle(files)
        self.assertFalse(result["valid"])
        self.assertEqual(len(result["errors"]), 3)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: FAIL — `AttributeError: 'CustomAgentCodeValidator' object has no attribute 'validate_file'`

- [ ] **Step 3: Write minimal implementation**

In `AF_service/app/services/custom_agent_validator.py`, add these two methods to `CustomAgentCodeValidator` (after `scan_denied_builtins`):

```python
    def validate_file(self, source: str, filename: str, require_entrypoint: bool = False) -> dict:
        """
        Run all applicable static checks against one file's source.

        require_entrypoint=True only for the designated entry file (graph.py) —
        supporting files are only checked for import/builtin safety.
        """
        errors = []

        if require_entrypoint:
            entrypoint_result = self.validate_entrypoint(source, filename)
            errors.extend(entrypoint_result["errors"])

        errors.extend(self.scan_denied_imports(source, filename))
        errors.extend(self.scan_denied_builtins(source, filename))

        return {"valid": len(errors) == 0, "errors": errors}

    def validate_bundle(self, files: dict, entrypoint_filename: str = "graph.py") -> dict:
        """
        Validate an entire uploaded custom-agent bundle.

        Args:
            files: {filename: source_code} for every .py file in the bundle.
            entrypoint_filename: which file must define run_agent(...).

        Returns:
            {"valid": True/False, "errors": [...]}  — errors from every file
            are collected together, prefixed with their filename.
        """
        if entrypoint_filename not in files:
            return {
                "valid": False,
                "errors": [
                    f"Bundle must contain an entry file named '{entrypoint_filename}'"
                ],
            }

        all_errors = []
        for filename, source in files.items():
            is_entry_file = (filename == entrypoint_filename)
            result = self.validate_file(source, filename, require_entrypoint=is_entry_file)
            all_errors.extend(result["errors"])

        return {"valid": len(all_errors) == 0, "errors": all_errors}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/botBuilder/AF_master/AF_service && python -m pytest tests/test_custom_agent_validator.py -v`
Expected: PASS — all tests green (33 total).

- [ ] **Step 5: Commit**

```bash
cd /root/botBuilder/AF_master
git add AF_service/app/services/custom_agent_validator.py AF_service/tests/test_custom_agent_validator.py
git commit -m "feat: add validate_file and validate_bundle aggregate checks"
```

---

## What This Plan Does NOT Cover (by design — later plans)

- **Plan 2 (Import pipeline wiring):** `agent_parser.py` branching to detect `graph.py` bundles, `superadmin_prebuilt_routes.py` custom-code branch in `/validate` and `/import`, the smoke test (which *does* execute code, briefly, via the runner), **and both halves of the internal handoff** — the `AF_service` client call *and* the new receiving endpoint on `AF_langgraph_service` — kept together in one plan since they're two sides of a single integration contract, not split across plans.
- **Plan 3 (Execution engine):** `AF_langgraph_service/custom_agents/_runner.py` (the generic wrapper), `custom_agent_process_manager.py` (lazy-start, port allocation, timeout), and the `/create_agent` branch that checks `execution_mode`.
- **Plan 4 (Infra + frontend):** any remaining Docker/`docker-compose.yml` changes (including the durability volume for `AF_langgraph_service`'s own `custom_agents/` folder, so runtime-written files survive a container recreate, not just a restart), and `PrebuiltAgentImportModal.jsx` accepting `graph.py`-containing ZIPs.

## Regression Safety Requirements for Later Plans

Plan 1 (this document) touches nothing that's currently in production use — `PrebuiltAgent` gains new nullable/defaulted columns only, and `CustomAgentCodeValidator` is a brand-new file. Nothing existing can break from this plan.

Plans 2–3 are different: they modify **files already carrying live production traffic**, ranked here by blast radius if something regresses:

- **Highest risk — `AF_langgraph_service/app.py`'s `/create_agent` endpoint (`create_agent_standardized`, line 7554):** this is not custom-agent-specific — it's the single shared entrypoint **every agent on the entire platform** executes through today. Plan 3's `execution_mode` branch must be added so that:
  - The check itself can never throw for existing agents — use a safe lookup (e.g. `getattr(config, "execution_mode", "standard")`, not a direct attribute access that assumes the field is always present) so agents created before this feature existed, which have no concept of `execution_mode`, fall through to the existing code path exactly as before.
  - **Plan 3 must include a task that writes characterization tests against `/create_agent`'s current behavior for standard agents *before* the branch is added** — capture today's actual request/response behavior for a representative standard agent call, so the diff before/after adding the branch is provably zero for every existing (non-custom) agent.

- **Medium risk — `AF_service/app/routes/superadmin_prebuilt_routes.py`'s existing `/validate` and `/import` endpoints:** already handle live imports for the platform's existing prebuilt agents (7 active / 29 granted, per current production state). Plan 2's custom-code branch must be strictly additive — only triggers when a `graph.py` is detected in the upload; every existing plain-JSON/plain-ZIP import must produce byte-identical behavior to today, verified by re-running this repo's existing fixture files (`AF_service/data/agent_imports/test_fixtures/`, built earlier in this project) against the modified endpoint and confirming identical results.

- **Medium risk — `AF_service/app/services/agent_parser.py`:** shared by every import path, not just custom-code ones. The `graph.py`-bundle detection must be checked *first* and *only* change behavior when a `graph.py` is actually present in the upload — every other branch (`_parse_json`, `_parse_zip`'s existing single/multi-agent logic, `_parse_code`) must be left completely untouched, not refactored "while we're in there."

- **Lower risk — `AF_service/app/services/prebuilt_agent_creator.py`:** the existing `create()` method's standard-agent path must remain byte-for-byte the same; custom-code handling must be a new, separate branch/method, not an inline modification of the existing one.

**General rule for Plans 2–3:** every task that modifies a file with existing production callers must include a "run the existing test suite / existing fixtures against this file before and after the change, diff the results" step — not just "add tests for the new behavior." New coverage alone doesn't prove old behavior survived; it only proves the new behavior works.

## Decisions Locked For Later Plans (resolved during gap review, do not re-litigate)

These were identified as open gaps after this plan was first drafted, and resolved before Plans 2–3 are written, so their authors inherit the decision instead of re-deriving it:

- **Denylist completeness (this plan, already applied above):** `DENIED_IMPORT_MODULES` in Task 4 was expanded beyond the original process-control-only list to also cover networking modules (`requests`, `urllib`, `http`, `ftplib`, `smtplib`, `telnetlib`, `xmlrpc`, `socketserver`) and deserialization modules (`pickle`, `marshal`). Rationale: uploaded code must never make its own outbound network calls (LLM/tool access is always platform-injected, per the earlier LLM-injection decision — allowing direct network imports would let uploaded code bypass that boundary entirely) or deserialize arbitrary data (a known RCE-equivalent risk to `eval`/`exec`, which were already denied).

- **Internal endpoint authentication (belongs to Plan 2):** the new `AF_langgraph_service` endpoint that receives validated custom-agent files from `AF_service` must require a shared-secret header (e.g. `X-Internal-Service-Token`, value set via an env var present on both services), checked before accepting a file write. This is a deliberate departure from every other existing inter-service call in this codebase (confirmed via `AF_service/engine/base_agent_node.py:1001-1005` — today's calls carry no auth at all, relying solely on Docker network isolation). Justified specifically here because this endpoint writes files that later get dynamically loaded and executed — categorically higher blast radius than the business-logic calls the rest of the system makes today.

- **Cross-worker process registry (belongs to Plan 3):** `AF_langgraph_service` runs with `--workers 2` (confirmed via its `Dockerfile` `CMD`), meaning two separate OS processes with no shared memory. An in-memory registry (as originally sketched) would let both workers independently decide "not running yet" for the same agent and race to start duplicate processes on colliding ports. Fix: the process registry lives in the database, using the `custom_agent_port` column already added in Task 1 of this plan — before starting a process, a worker takes a `SELECT ... FOR UPDATE` row lock on that `PrebuiltAgent` row, so only one worker can ever win the "start this agent's process" race. No new infrastructure (Redis, etc.) required; reuses a column this plan already created for exactly this purpose. `--workers 2` stays unchanged — no throughput regression for the rest of the service.

- **Startup-failure error shape (belongs to Plan 3):** if a custom agent's subprocess fails to launch (crash, port bind failure, etc.), the caller of `/create_agent` must still receive a response matching the existing `Response` schema (`AF_langgraph_service/app.py:519`) — never a raw exception or a differently-shaped error object. Keeps the "identical from the caller's perspective" guarantee intact even on the failure path, not just the success path.

## Self-Review

**1. Spec coverage:** This plan's stated scope (DB columns + static validators, Tasks 3-5 spec: entrypoint-existence check for `run_agent(task_input, llm, tools)`, import-safety denylist scan, dangerous-builtin scan, applied across all `.py` files in a bundle) is fully covered by Tasks 1, 3, 4, 5, 6. Task 2 (migration) covers the production-deployment half of Task 1's schema change. No gaps against this plan's declared scope.

**2. Placeholder scan:** No `TBD`/`TODO` markers; every step has complete, runnable code; no "similar to Task N" references — Tasks 4 and 5 each restate their full test class rather than referring back to Task 3's pattern.

**3. Type consistency:** `validate_entrypoint`, `scan_denied_imports`, `scan_denied_builtins` all take `(self, source: str, filename: str)`. `scan_denied_imports`/`scan_denied_builtins` both return `list[str]`; `validate_entrypoint`/`validate_file`/`validate_bundle` all return `{"valid": bool, "errors": list[str]}` — consistent with each other and with the existing `PrebuiltAgentValidator.validate()` shape in `prebuilt_agent_validator.py:106-111`. `validate_bundle`'s `files: dict` parameter shape (`{filename: source_code}`) is what Task 6's tests exercise and is the exact shape Plan 2 will need to produce when it extracts files from an uploaded ZIP.

