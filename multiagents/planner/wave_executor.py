"""
wave_executor.py — WorkerContext dataclass + wave-plan builder + wave executor.

Responsible for:
  • WorkerContext  — runtime context bundle that carries accumulated outputs
                     forward between waves so each wave inherits prior results.
  • _build_wave_plan — topological sort of workers into dependency waves.
  • execute_all_waves — runs all waves sequentially, forwarding context.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, List, Tuple

from models import WorkerResult, WorkerSpec
from multiagents.core.constants import WAVE_TIMEOUT_SECS, WORKER_MAX_RETRIES
from multiagents.core.logger import get_logger

logger = get_logger("planner.wave_executor")


# ─────────────────────────────────────────────────────────────────────────────
# WorkerContext
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class WorkerContext:
    """
    Runtime context bundle passed to every worker execution.

    *accumulated* grows as waves complete; later workers automatically receive
    prior outputs under "Prior step results" in their parameters. This is the
    primary mechanism for chaining dependent tasks — e.g. generate a trip plan
    in wave 1, then email it in wave 2.
    """
    task: str
    original_parameters: str
    accumulated: str = ""
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def full_parameters(self) -> str:
        if not self.accumulated:
            return self.original_parameters
        return (
            f"{self.original_parameters}\n\n"
            "── Prior step results (use as inputs where needed) ──\n"
            f"{self.accumulated}"
        )

    def with_wave_results(self, results: List[WorkerResult]) -> "WorkerContext":
        """Return a NEW context with successful wave outputs appended."""
        new_lines = "\n\n".join(
            f"[{r.worker_id}] {r.subtask}\n{r.output}"
            for r in results
            if r.success and r.output.strip()
        )
        if not new_lines:
            return self
        sep = "\n\n" if self.accumulated else ""
        return WorkerContext(
            task=self.task,
            original_parameters=self.original_parameters,
            accumulated=self.accumulated + sep + new_lines,
            run_id=self.run_id,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Wave plan builder
# ─────────────────────────────────────────────────────────────────────────────

def build_wave_plan(workers: List[WorkerSpec]) -> List[List[WorkerSpec]]:
    """
    Topological sort — returns workers grouped into sequential dependency waves.

    Workers with no unresolved depends_on are in wave 1; their dependants in
    wave 2, etc. Circular / unresolvable dependencies are broken by collecting
    all remaining workers into a single final wave (with a warning).
    """
    logger.info("[build_wave_plan] start workers=%d", len(workers))
    executed: set = set()
    remaining = list(workers)
    waves: List[List[WorkerSpec]] = []

    for _ in range(len(workers) + 1):
        if not remaining:
            break
        ready = [w for w in remaining if all(dep in executed for dep in w.depends_on)]
        if not ready:
            logger.warning(
                "[build_wave_plan] unresolvable deps — running %d remaining as one wave: %s",
                len(remaining), [w.worker_id for w in remaining],
            )
            waves.append(remaining)
            break
        waves.append(ready)
        executed.update(w.worker_id for w in ready)
        remaining = [w for w in remaining if w not in ready]

    logger.info(
        "[build_wave_plan] %d workers → %d wave(s): %s",
        len(workers), len(waves),
        [[w.worker_id for w in wv] for wv in waves],
    )
    return waves


# ─────────────────────────────────────────────────────────────────────────────
# Wave executor
# ─────────────────────────────────────────────────────────────────────────────

async def execute_all_waves(
    workers: List[WorkerSpec],
    tools: list,
    llm: Any,
    logger_callback: Any,
    config: Any,
    ctx: WorkerContext,
    wave_timeout: int = WAVE_TIMEOUT_SECS,
    worker_retries: int = WORKER_MAX_RETRIES,
) -> Tuple[List[WorkerResult], str]:
    """
    Run all workers in dependency waves.

    Returns *(all_results, final_accumulated_context)*.
    After each wave, *ctx.with_wave_results()* appends successful outputs so
    the next wave receives them under "Prior step results".
    Aborts remaining waves if an entire wave fails.
    """
    from multiagents.planner.orchestrator import run_worker_with_retry

    waves = build_wave_plan(workers)
    logger.info(
        "[execute_all_waves] start total_workers=%d total_waves=%d",
        len(workers), len(waves),
    )
    all_results: List[WorkerResult] = []

    for wave_idx, wave in enumerate(waves):
        logger.info(
            "[execute_all_waves] wave %d/%d — workers: %s",
            wave_idx + 1, len(waves), [w.worker_id for w in wave],
        )
        t0 = time.monotonic()

        try:
            wave_results: List[WorkerResult] = list(
                await asyncio.wait_for(
                    asyncio.gather(*[
                        run_worker_with_retry(
                            w, tools, llm, logger_callback, config, ctx,
                            max_retries=worker_retries,
                        )
                        for w in wave
                    ]),
                    timeout=wave_timeout,
                )
            )
        except asyncio.TimeoutError:
            logger.error("[execute_all_waves] wave %d timed out after %ds", wave_idx + 1, wave_timeout)
            wave_results = [
                WorkerResult(
                    worker_id=w.worker_id, subtask=w.subtask, output="",
                    tool_outputs=[], success=False,
                    error=f"Wave timed out after {wave_timeout}s",
                )
                for w in wave
            ]

        all_results.extend(wave_results)
        successes = [r for r in wave_results if r.success]

        logger.info(
            "[execute_all_waves] wave %d done %.1fs — %d/%d succeeded",
            wave_idx + 1, time.monotonic() - t0, len(successes), len(wave_results),
        )

        if not successes:
            logger.error(
                "[execute_all_waves] wave %d: all workers failed — aborting remaining waves",
                wave_idx + 1,
            )
            break

        ctx = ctx.with_wave_results(successes)

    logger.info(
        "[execute_all_waves] done results=%d accumulated_chars=%d",
        len(all_results), len(ctx.accumulated),
    )
    return all_results, ctx.accumulated

