from __future__ import annotations

import asyncio
import httpx
import os
import json
import re
from typing import Any, Dict, Optional

from langchain.callbacks.base import AsyncCallbackHandler
from logging_config import setup_logging

logger = setup_logging("agent_logger_service", level="INFO")


class AgentStepLogger(AsyncCallbackHandler):
    """
    Production-safe, non-blocking LangChain callback handler.

    - Does NOT block agent execution
    - Uses background queue worker
    - Drops events if queue is full (never blocks)
    - Keeps payload structure unchanged
    """

    def __init__(self, metadata: Dict[str, Any], loop: asyncio.AbstractEventLoop) -> None:
        self.metadata: Dict[str, Any] = metadata
        self.step_index: int = 0

        # Background queue for non-blocking logging
        self._queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._worker_task: asyncio.Task = asyncio.create_task(self._worker())

        # HTTP client
        self.client: httpx.AsyncClient = httpx.AsyncClient(timeout=3.0)
        
        self.loop = loop
        self._local_log_path = self._build_local_log_path()

        logger.info(
            "[AgentStepLogger] Initialized | run_id=%s node_id=%s agent_id=%s bot_id=%s diagram_id=%s",
            metadata.get("run_id"),
            metadata.get("node_id"),
            metadata.get("agent_id"),
            metadata.get("bot_id"),
            metadata.get("diagram_id"),
        )
        logger.info("[AgentStepLogger] Per-agent local log path=%s", self._local_log_path)

    def _safe_slug(self, value: Any, fallback: str) -> str:
        raw = str(value).strip() if value is not None else ""
        if not raw:
            raw = fallback
        return re.sub(r"[^a-zA-Z0-9._-]+", "_", raw)[:120]

    def _build_local_log_path(self) -> str:
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        diagram_id = self._safe_slug(self.metadata.get("diagram_id"), "unknown_diagram")
        agent_name = self._safe_slug(
            self.metadata.get("agent_name") or self.metadata.get("agent_id"),
            "unknown_agent",
        )
        log_dir = os.path.join(project_root, "logs", "multiagent", f"diagram_{diagram_id}")
        os.makedirs(log_dir, exist_ok=True)
        return os.path.join(log_dir, f"agent_{agent_name}.jsonl")

    def _write_local_event(self, payload: Dict[str, Any]) -> None:
        try:
            with open(self._local_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=True, default=str))
                f.write("\n")
        except Exception as e:
            logger.warning("[AgentStepLogger] Failed local file write: %s", e)

    # ============================================================
    # Background Worker
    # ============================================================

    async def _worker(self) -> None:
        """Background task that processes log events."""
        while True:
            try:
                payload = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self._push_event(payload)
            except Exception as e:
                logger.error(
                    "[AgentStepLogger] Worker failed | error=%s",
                    str(e),
                    exc_info=False,
                )
            finally:
                self._queue.task_done()

    async def _enqueue(self, payload: Dict[str, Any]) -> None:
        """Non-blocking enqueue. Drops event if queue full."""
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            logger.warning(
                "[AgentStepLogger] Log queue full. Dropping event | step_type=%s",
                payload.get("step_type"),
            )

    # ============================================================
    # Webhook Push
    # ============================================================

    async def _push_event(self, payload: Dict[str, Any]) -> None:
        """Send log event to webhook. Never raises outward."""
        self._write_local_event(payload)
        try:
            webhook_url = "http://bot-builder-service:5000/workflow/agent-logs"

            logger.debug(
                "[AgentStepLogger] Pushing event | step_index=%s step_type=%s",
                payload.get("step_index"),
                payload.get("step_type"),
            )

            response = await self.client.post(webhook_url, json=payload)

            if response.status_code >= 400:
                logger.warning(
                    "[AgentStepLogger] Webhook failed | status=%s body=%s",
                    response.status_code,
                    response.text,
                )

        except Exception as e:
            logger.error(
                "[AgentStepLogger] Failed to push event | error=%s",
                str(e),
                exc_info=False,
            )

    # ============================================================
    # Payload Builder
    # ============================================================

    def _build_payload(self, step_type: str, message: str = None, data: dict = None, log_level: str = "INFO", **kwargs):

        self.step_index += 1

        return {
            "run_id": self.metadata.get("run_id"),
            "node_id": self.metadata.get("node_id"),
            "agent_id": self.metadata.get("agent_id"),
            "bot_id": self.metadata.get("bot_id"),
            "diagram_id": self.metadata.get("diagram_id"),
            "step_index": self.step_index,
            "step_type": step_type,
            "status": kwargs.get("status"),
            "tool_name": kwargs.get("tool_name"),
            "message": message,
            "data": data,
            "log_level": log_level
        }

    # ============================================================
    # LLM EVENTS
    # ============================================================

    async def on_llm_start(
        self,
        serialized: Dict[str, Any],
        prompts: Any,
        **kwargs: Any,
    ) -> None:
        logger.info("[AgentStepLogger] LLM started")

        try:
            safe_prompts = (
                [str(p) for p in prompts]
                if isinstance(prompts, list)
                else str(prompts)
            )
        except Exception:
            safe_prompts = str(prompts)

        payload = self._build_payload(
            step_type="llm_start",
            message="LLM reasoning started",
            data={"prompts": safe_prompts},
            log_level="INFO",
            status="running",
        )


        await self._enqueue(payload)

    async def on_llm_end(
        self,
        response: Any,
        **kwargs: Any,
    ) -> None:
        logger.info("[AgentStepLogger] LLM completed")

        try:
            if hasattr(response, "generations"):
                output_text = response.generations[0][0].text
            else:
                output_text = str(response)
        except Exception:
            output_text = str(response)


        payload = self._build_payload(
            step_type="llm_end",
            message="LLM reasoning completed",
            data={"output": output_text},
            log_level="INFO",
            status="completed",
        )

        await self._enqueue(payload)
        
    async def on_chat_model_start(
        self,
        serialized,
        messages,
        **kwargs,
    ):
        await self.on_llm_start(serialized, messages, **kwargs)


    async def on_chat_model_end(
        self,
        response,
        **kwargs,
    ):
        await self.on_llm_end(response, **kwargs)


    # ============================================================
    # TOOL EVENTS
    # ============================================================

    async def on_tool_start(
        self,
        serialized: Dict[str, Any],
        input_str: Any,
        **kwargs: Any,
    ) -> None:
        tool_name = (
            serialized.get("name")
            if isinstance(serialized, dict)
            else str(serialized)
        )

        payload = self._build_payload(
            step_type="tool_start",
            message="Tool execution started",
            data={"input": input_str},
            log_level="INFO",
            status="running",
            tool_name=tool_name
        )


        await self._enqueue(payload)

    async def on_tool_end(
        self,
        output: Any,
        **kwargs: Any,
    ) -> None:
        safe_output = output if isinstance(output, (dict, list)) else str(output)

        payload = self._build_payload(
            step_type="tool_end",
            message="Tool execution completed",
            data={"output": safe_output},
            log_level="INFO",
            status="completed",
        )


        await self._enqueue(payload)

    async def on_tool_error(
        self,
        error: Exception,
        **kwargs: Any,
    ) -> None:
        payload = self._build_payload(
            step_type="tool_error",
            message=str(error),
            data={
                "error_message": str(error),
                "error_type": error.__class__.__name__,
            },
            log_level="ERROR",
            status="failed",
        )


        await self._enqueue(payload)

    # ============================================================
    # CHAIN EVENTS
    # ============================================================

    async def on_chain_error(
        self,
        error: Exception,
        **kwargs: Any,
    ) -> None:
        error_str = str(error)
        # ReAct output-parsing errors are auto-recovered by handle_parsing_errors=True;
        # log them as WARNING so they don't inflate the ERROR count.
        is_parsing_error = (
            "output parsing error" in error_str.lower()
            or "could not parse llm output" in error_str.lower()
        )
        if is_parsing_error:
            logger.warning(
                "[AgentStepLogger] ReAct parse error (auto-recovered) | error=%s",
                error_str,
            )
        else:
            logger.error(
                "[AgentStepLogger] Chain error | error=%s",
                error_str,
            )

        payload = self._build_payload(
            step_type="chain_error",
            message=error_str,
            log_level="WARNING" if is_parsing_error else "ERROR",
            status="failed"
        )

        await self._enqueue(payload)

    # ============================================================
    # CLEANUP
    # ============================================================

    async def close(self) -> None:
        try:
            try:
                await asyncio.wait_for(self._queue.join(), timeout=2.0)
            except Exception:
                # Best-effort drain; don't block shutdown path.
                pass

            if self._worker_task and not self._worker_task.done():
                self._worker_task.cancel()
                try:
                    await self._worker_task
                except asyncio.CancelledError:
                    pass

            await self.client.aclose()
            logger.info("[AgentStepLogger] HTTP client closed")
        except Exception as e:
            logger.warning("[AgentStepLogger] Error during close: %s", e)

