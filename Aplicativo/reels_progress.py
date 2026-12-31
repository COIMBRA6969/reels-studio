"""Small, thread-safe, approximate progress/ETA model for local Reels jobs.

``update(phase, fraction)`` accepts a cumulative fraction for the WHOLE phase.
For five parts, finishing transcription of part two means 0.4, not 1.0.
Phases may repeat/interleave. ``finish()`` is the caller's assertion that export
AND validation succeeded; merely reaching the last milestone never means 100%.
The numbers are estimates, not deadlines or measured FFmpeg frame progress.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from numbers import Real
import statistics
from threading import RLock
import time
from typing import Callable, Iterable


PHASES = ("prepare", "reference", "analyze", "caption", "transcribe", "segments", "render", "validate")
_CPU_PHASES = frozenset({"reference", "caption", "transcribe", "segments", "render", "validate"})
_MAX_REMAINING = 7 * 24 * 3600.0
_MAX_PROGRESS = 0.98


@dataclass(frozen=True)
class ProgressSnapshot:
    elapsed_seconds: float
    remaining_seconds: float | None
    progress: float
    phase: str
    done: bool = False
    failed: bool = False


def _finite(value) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


class ProgressEstimator:
    def __init__(self, duration_seconds: float | None = None, *, with_speech: bool = True,
                 plan: Iterable[str] | None = None, clock: Callable[[], float] = time.monotonic):
        selected = list(plan) if plan is not None else [
            "prepare", "analyze", *(["transcribe"] if with_speech else []), "segments", "render", "validate"]
        if not selected or len(set(selected)) != len(selected) or any(phase not in PHASES for phase in selected):
            raise ValueError("O plano de progresso contém etapas inválidas ou repetidas.")
        self._clock, self._lock = clock, RLock()
        self._started = self._active_since = float(clock())
        self._ended: float | None = None
        self._plan, self._active = selected, selected[0]
        self._duration: float | None = None
        self._spent = dict.fromkeys(selected, 0.0)
        self._fractions = dict.fromkeys(selected, 0.0)
        self._explicit: set[str] = set()
        self._last_fraction_spent = dict.fromkeys(selected, 0.0)
        self._observed_totals: dict[str, float] = {}
        self._visited = {self._active}
        self._last_progress = 0.0
        self._done = self._failed = False
        self.set_duration(duration_seconds)

    def set_duration(self, duration_seconds: float | None) -> bool:
        """Accept a later ffprobe duration; unknown/invalid metadata is ignored."""
        with self._lock:
            if self._ended is not None or not _finite(duration_seconds) or not 0 < duration_seconds <= 86400:
                return False
            self._duration = float(duration_seconds)
            return True

    def _base(self, phase: str) -> float:
        seconds = self._duration if self._duration is not None else 30.0
        fixed, rate = {
            "prepare": (2.5, .01), "reference": (4, .12), "analyze": (1.5, .04),
            "caption": (8, .02), "transcribe": (6, 1.5), "segments": (1, .4),
            "render": (2, .55), "validate": (1, .12),
        }[phase]
        return fixed + rate * seconds

    def _settle(self, now: float) -> None:
        self._spent[self._active] += max(0.0, now - self._active_since)
        self._active_since = now

    def _observe(self, phase: str) -> None:
        fraction, spent = self._fractions[phase], self._spent[phase]
        if phase in _CPU_PHASES and fraction >= .05 and spent >= .25:
            predicted = spent / fraction
            previous = self._observed_totals.get(phase, predicted)
            self._observed_totals[phase] = .5 * previous + .5 * predicted

    def update(self, phase: str, fraction: float | None = None) -> bool:
        """Report an active phase and optionally its cumulative completed share.

        Returning to a phase keeps its previous time/fraction. Entering render
        or validate closes earlier phases. Without an explicit fraction, normal
        forward phase changes also close earlier phases.
        """
        with self._lock:
            if self._ended is not None or phase not in PHASES:
                return False
            if fraction is not None and not _finite(fraction):
                return False
            now = float(self._clock())
            self._settle(now)
            if phase not in self._plan:
                self._plan.append(phase)
                self._plan.sort(key=PHASES.index)
                self._spent[phase] = self._fractions[phase] = self._last_fraction_spent[phase] = 0.0
            if self._plan.index(phase) > self._plan.index(self._active):
                if fraction is None or phase in {"render", "validate"}:
                    for earlier in self._plan[:self._plan.index(phase)]:
                        self._fractions[earlier] = 1.0
                        self._observe(earlier)
            self._active, self._active_since = phase, now
            self._visited.add(phase)
            if fraction is not None:
                value = min(1.0, max(0.0, float(fraction)))
                self._explicit.add(phase)
                if value > self._fractions[phase]:
                    self._fractions[phase] = value
                    self._last_fraction_spent[phase] = self._spent[phase]
                    self._observe(phase)
            return True

    def snapshot(self) -> ProgressSnapshot:
        with self._lock:
            now = self._ended if self._ended is not None else float(self._clock())
            elapsed = max(0.0, now - self._started)
            if self._done or self._failed:
                return ProgressSnapshot(elapsed, 0.0 if self._done else None,
                                        1.0 if self._done else self._last_progress,
                                        "done" if self._done else self._active, self._done, self._failed)
            observed = {phase: max(.2, min(12.0, total / self._base(phase)))
                        for phase, total in self._observed_totals.items()}
            hardware = statistics.median(observed.values()) if observed else 1.0
            budgets = {phase: self._base(phase) * observed.get(phase, hardware) for phase in self._plan}
            spent = self._spent[self._active] + max(0.0, now - self._active_since)
            reported = self._fractions[self._active]
            total = budgets[self._active]
            if 0 < reported < 1:
                total = max(total, spent / reported)
            elif reported == 0:
                total = max(total, spent * 1.25 + 2)
            stale = max(0.0, spent - self._last_fraction_spent[self._active])
            active_remaining = max(2.0, total - spent if reported < 1 else 0.0, stale * .25)
            effective = dict(self._fractions)
            if self._active not in self._explicit:
                effective[self._active] = max(reported, min(.9, spent / (spent + active_remaining)))
            denominator = sum(budgets.values())
            measured = sum(budgets[phase] * effective[phase] for phase in self._plan) / denominator
            self._last_progress = max(self._last_progress, min(_MAX_PROGRESS, measured))
            remaining = active_remaining + sum(budgets[phase] * (1 - self._fractions[phase])
                                               for phase in self._plan if phase != self._active)
            ready = elapsed >= 4 and (self._duration is not None or len(self._visited) > 1
                                     or any(self._fractions.values()))
            return ProgressSnapshot(elapsed, min(_MAX_REMAINING, remaining) if ready else None,
                                    self._last_progress, self._active)

    def finish(self) -> None:
        """Call only after the worker reports successful export and validation."""
        with self._lock:
            if self._ended is None:
                self._settle(float(self._clock()))
                self._ended, self._done, self._last_progress = self._active_since, True, 1.0

    def fail(self) -> None:
        """Freeze elapsed/progress on failure; no successful remaining-time claim."""
        with self._lock:
            if self._ended is None:
                self.snapshot()
                self._settle(float(self._clock()))
                self._ended, self._failed = self._active_since, True
