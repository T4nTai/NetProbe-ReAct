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


class DiagnosisSystem(ABC):
    """Base class for all systems. Subclasses set ``name`` and implement ``diagnose``."""

    name: str = ""

    @abstractmethod
    def diagnose(self, ctx: IncidentContext) -> SystemOutput:
        """Diagnose one incident. Must not raise for normal tool errors."""


# Registry: system name -> factory. Imports are lazy so optional dependencies stay optional.
def _h0() -> DiagnosisSystem:
    from baselines.h0_hot_device import HotDeviceBaseline

    return HotDeviceBaseline()


def _e2() -> DiagnosisSystem:
    from baselines.e2_static_analyzer import StaticAnalyzer

    return StaticAnalyzer()


SYSTEM_FACTORIES: dict[str, Callable[[], DiagnosisSystem]] = {
    "H0": _h0,
    "E2": _e2,
}


def get_system(name: str) -> DiagnosisSystem:
    factory = SYSTEM_FACTORIES.get(name)
    if factory is None:
        raise ValueError(
            f"Unknown or not yet implemented system '{name}'. Available: {sorted(SYSTEM_FACTORIES)}"
        )
    return factory()
