"""Common interface for every diagnosis system (H0, B0, B1, B1-log, A2, E1, E2).

A system receives an ``IncidentContext`` (the alert plus a fresh ``ToolSession``) and returns a
``SystemOutput`` (a ``Diagnosis`` plus LLM token usage). ``eval/run_benchmark.py`` turns that into
a ``prediction.json``; systems never write files or read labels themselves.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.network_tools import ToolSession
from tools.schemas import Diagnosis


class FatalSystemError(RuntimeError):
    """The system cannot run at all (missing/invalid API key, no credit, unknown model).

    Unlike a crash on one incident, this stops the whole benchmark run and leaves existing
    predictions untouched.
    """


@dataclass
class IncidentContext:
    incident_id: str
    noise_level: str
    alert: dict[str, Any]
    session: ToolSession
    incident_dir: Path | None = None


@dataclass
class SystemOutput:
    diagnosis: Diagnosis
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Evidence IDs the system saw outside tool calls (e.g. B1 receives a full data dump).
    extra_observed_ids: set[str] = field(default_factory=set)
    # Free-form run details worth keeping (e.g. how many log lines B1-log had to drop).
    metadata: dict[str, Any] = field(default_factory=dict)
    # Single-shot prompts may omit some retrieved IDs to fit the context window.
    prompt_only: bool = False
    preload_calls: int = 0


class DiagnosisSystem(ABC):
    """Base class for all systems. Subclasses set ``name`` and implement ``diagnose``."""

    name: str = ""
    protocol: str = "session-v1"
    benchmark_model: str | None = None

    def prepare(self) -> None:  # noqa: B027 - optional hook
        """Check prerequisites before a run; raise ``FatalSystemError`` if the system can't run."""

    @abstractmethod
    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        """Diagnose one incident. Must not raise for normal tool errors."""


# Registry: system name -> factory. Imports are lazy so optional dependencies stay optional.
def _h0() -> DiagnosisSystem:
    from baselines.h0_hot_device import HotDeviceBaseline

    return HotDeviceBaseline()


def _b0() -> DiagnosisSystem:
    from baselines.b0_playbook import PlaybookBaseline

    return PlaybookBaseline()


def _b1(logs_only: bool) -> Callable[[], DiagnosisSystem]:
    def factory() -> DiagnosisSystem:
        from baselines.b1_single_shot import SingleShotBaseline

        return SingleShotBaseline(logs_only=logs_only)

    return factory


def _a2() -> DiagnosisSystem:
    from agent.a2_react import A2

    return A2()


def _hybrid() -> DiagnosisSystem:
    from agent.a2_hybrid import A2Hybrid

    return A2Hybrid()


def _e2() -> DiagnosisSystem:
    from baselines.e2_static_analyzer import StaticAnalyzer

    return StaticAnalyzer()


SYSTEM_FACTORIES: dict[str, Callable[[], DiagnosisSystem]] = {
    "H0": _h0,
    "B0": _b0,
    "B1": _b1(logs_only=False),
    "B1-log": _b1(logs_only=True),
    "A2": _a2,
    "A2-Hybrid": _hybrid,
    "E2": _e2,
}


def get_system(name: str) -> DiagnosisSystem:
    factory = SYSTEM_FACTORIES.get(name)
    if factory is None:
        raise ValueError(
            f"Unknown or not yet implemented system '{name}'. Available: {sorted(SYSTEM_FACTORIES)}"
        )
    return factory()
