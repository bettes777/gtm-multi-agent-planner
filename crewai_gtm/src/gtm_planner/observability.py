"""Logging, retries with exponential backoff, and cost/latency tracking.

No CrewAI import, so it can be unit-tested on its own.
"""
from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("gtm_planner")


def setup_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format=fmt,
                        handlers=[logging.StreamHandler(), logging.FileHandler(log_file)], force=True)


class BudgetExceeded(RuntimeError):
    pass


def retry_with_backoff(fn: Callable[[], Any], attempts: int = 3, base_delay: float = 2.0,
                       stage: str = "", sleep: Callable[[float], None] = time.sleep) -> tuple[Any, int]:
    """Call fn; on exception wait 2s, 4s, ... and retry. Returns (result, retries_used).

    BudgetExceeded is never retried.
    """
    for i in range(attempts):
        try:
            return fn(), i
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - we log and re-raise after last attempt
            if i == attempts - 1:
                log.error("stage=%s failed after %d attempts: %s", stage, attempts, exc)
                raise
            delay = base_delay * (2 ** i)
            log.warning("stage=%s attempt %d failed (%s); retrying in %.0fs", stage, i + 1, exc, delay)
            sleep(delay)
    raise RuntimeError("unreachable")


def usage_from_output(output: Any) -> dict[str, int]:
    """Read token usage from a CrewOutput (object or dict form, depending on version)."""
    usage = getattr(output, "token_usage", None) or {}
    if not isinstance(usage, dict):
        usage = usage.model_dump() if hasattr(usage, "model_dump") else vars(usage)
    return {k: int(usage.get(k, 0) or 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")}


@dataclass
class RunTracker:
    """Records per-stage latency, tokens, retries and estimated cost; enforces a budget cap."""
    run_id: str
    budget_usd: float = float(os.environ.get("BUDGET_CAP_USD", "1.50"))
    usd_per_1k_input: float = float(os.environ.get("PRICE_PER_1K_INPUT_USD", "0.00025"))
    usd_per_1k_output: float = float(os.environ.get("PRICE_PER_1K_OUTPUT_USD", "0.002"))
    stages: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    tool_calls: dict[str, int] = field(default_factory=dict)

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return prompt_tokens / 1000 * self.usd_per_1k_input + completion_tokens / 1000 * self.usd_per_1k_output

    @property
    def total_cost(self) -> float:
        return round(sum(s["cost_usd"] for s in self.stages), 5)

    @property
    def elapsed_s(self) -> float:
        return round(time.time() - self.started, 1)

    @property
    def over_budget(self) -> bool:
        return self.total_cost > self.budget_usd

    def check_budget(self) -> None:
        if self.total_cost > self.budget_usd:
            raise BudgetExceeded(f"Estimated spend ${self.total_cost:.4f} exceeds cap ${self.budget_usd:.2f}")

    @contextmanager
    def stage(self, name: str):
        """Usage:  with tracker.stage("research") as rec: rec["usage"] = usage_from_output(out)"""
        rec: dict[str, Any] = {"stage": name, "usage": {}, "retries": 0, "status": "ok"}
        t0 = time.time()
        log.info("run=%s stage=%s START", self.run_id, name)
        try:
            yield rec
        except Exception as exc:
            rec["status"] = f"error: {exc}"
            raise
        finally:
            u = rec.get("usage") or {}
            rec["latency_s"] = round(time.time() - t0, 2)
            rec["prompt_tokens"] = u.get("prompt_tokens", 0)
            rec["completion_tokens"] = u.get("completion_tokens", 0)
            rec["cost_usd"] = round(self.cost(rec["prompt_tokens"], rec["completion_tokens"]), 5)
            rec.pop("usage", None)
            self.stages.append(rec)
            if self.over_budget:
                log.warning("run=%s budget cap exceeded: $%.4f > $%.2f", self.run_id, self.total_cost, self.budget_usd)
            log.info("run=%s stage=%s END status=%s latency=%.1fs tokens_in=%d tokens_out=%d cost=$%.4f retries=%d",
                     self.run_id, name, rec["status"], rec["latency_s"], rec["prompt_tokens"],
                     rec["completion_tokens"], rec["cost_usd"], rec["retries"])

    def summary(self) -> dict:
        return {
            "run_id": self.run_id,
            "total_latency_s": self.elapsed_s,
            "total_cost_usd_estimate": self.total_cost,
            "budget_cap_usd": self.budget_usd,
            "within_budget": self.total_cost <= self.budget_usd,
            "latency_under_15_min": self.elapsed_s < 900,
            "stages": self.stages,
            "pricing_assumption": {"usd_per_1k_input": self.usd_per_1k_input, "usd_per_1k_output": self.usd_per_1k_output},
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.summary(), indent=2))
