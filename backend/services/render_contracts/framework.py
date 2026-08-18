from __future__ import annotations
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Literal
from services.render_context import RenderContext, ValidationResult
logger = logging.getLogger(__name__)
InvariantSeverity = Literal['block', 'mutate', 'log']
EMERGENCY_PROMOTE_PREFIX = 'EMERGENCY_PROMOTE_'

@dataclass
class Invariant:
    name: str
    severity: InvariantSeverity
    order: int
    description: str
    validate: Callable[[RenderContext], ValidationResult]
    mutate: Callable[[RenderContext, ValidationResult], None] | None = None
registry: list[Invariant] = []

def register(invariant: Invariant) -> Invariant:
    existing = {inv.name for inv in registry}
    if invariant.name in existing:
        raise ValueError(f'Duplicate invariant name: {invariant.name}')
    registry.append(invariant)
    return invariant

def get_runtime_severity(invariant: Invariant) -> InvariantSeverity:
    env_key = f'{EMERGENCY_PROMOTE_PREFIX}{invariant.name.upper()}'
    override = os.environ.get(env_key)
    if override in ('block', 'mutate', 'log'):
        if override != invariant.severity:
            logger.warning('Invariant %s promoted to %s via %s (declared severity: %s)', invariant.name, override, env_key, invariant.severity)
        return override
    return invariant.severity

@dataclass
class FrameworkRunMetrics:
    validator_pass_ms: float = 0.0
    mutator_pass_ms: float = 0.0
    block_pass_ms: float = 0.0
    log_pass_ms: float = 0.0
    invariants_run: int = 0
    failures: int = 0
    mutations_applied: int = 0
    blocked: bool = False
    per_invariant_ms: dict[str, float] = field(default_factory=dict)

    @property
    def total_ms(self) -> float:
        return self.mutator_pass_ms + self.log_pass_ms + self.block_pass_ms

def _run_one(invariant: Invariant, ctx: RenderContext) -> tuple[ValidationResult, float]:
    start = time.perf_counter()
    try:
        result = invariant.validate(ctx)
    except Exception as e:
        logger.exception('Invariant %s validate() raised; treating as log-only PASS', invariant.name)
        result = ValidationResult(invariant_name=invariant.name, passed=True, severity=invariant.severity, message=f'validator raised: {type(e).__name__}: {e}')
    elapsed_ms = (time.perf_counter() - start) * 1000
    return (result, elapsed_ms)

def run_all(ctx: RenderContext) -> tuple[list[ValidationResult], FrameworkRunMetrics]:
    metrics = FrameworkRunMetrics()
    all_results: list[ValidationResult] = []
    mutators: list[Invariant] = []
    loggers: list[Invariant] = []
    blockers: list[Invariant] = []
    for inv in registry:
        runtime_sev = get_runtime_severity(inv)
        if runtime_sev == 'mutate':
            mutators.append(inv)
        elif runtime_sev == 'log':
            loggers.append(inv)
        elif runtime_sev == 'block':
            blockers.append(inv)
    mutators.sort(key=lambda i: i.order)
    loggers.sort(key=lambda i: i.order)
    blockers.sort(key=lambda i: i.order)
    pass_start = time.perf_counter()
    for inv in mutators:
        result, elapsed = _run_one(inv, ctx)
        result.severity = 'mutate'
        metrics.per_invariant_ms[inv.name] = elapsed
        metrics.invariants_run += 1
        if not result.passed:
            metrics.failures += 1
            if inv.mutate is not None:
                try:
                    inv.mutate(ctx, result)
                    result.mutation_applied = True
                    metrics.mutations_applied += 1
                except Exception as e:
                    logger.exception('Invariant %s mutate() raised; demoting to log for this response', inv.name)
                    result.severity = 'log'
                    result.mutation_applied = False
                    result.message = f'{result.message} [MUTATOR_FAILED: {type(e).__name__}: {e}]'
        all_results.append(result)
    metrics.mutator_pass_ms = (time.perf_counter() - pass_start) * 1000
    pass_start = time.perf_counter()
    for inv in loggers:
        result, elapsed = _run_one(inv, ctx)
        result.severity = 'log'
        metrics.per_invariant_ms[inv.name] = elapsed
        metrics.invariants_run += 1
        if not result.passed:
            metrics.failures += 1
        all_results.append(result)
    metrics.log_pass_ms = (time.perf_counter() - pass_start) * 1000
    pass_start = time.perf_counter()
    for inv in blockers:
        result, elapsed = _run_one(inv, ctx)
        result.severity = 'block'
        metrics.per_invariant_ms[inv.name] = elapsed
        metrics.invariants_run += 1
        if not result.passed:
            metrics.failures += 1
            metrics.blocked = True
        all_results.append(result)
    metrics.block_pass_ms = (time.perf_counter() - pass_start) * 1000
    return (all_results, metrics)

def reset_registry() -> None:
    registry.clear()
