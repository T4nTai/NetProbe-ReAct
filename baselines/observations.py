"""Public telemetry for LLMs. Never serialize absolute collection times or backend paths."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from baselines.base import IncidentContext
from tools.replay_backend import ReplayBackend


def alert_timing(ctx: IncidentContext) -> dict[str, str]:
    """Read only clocks from the task input. The runner already stripped ctx.alert on Replay."""
    backend = ctx.session.backend
    alert = backend.get_alert() if isinstance(backend, ReplayBackend) else ctx.alert
    return {k: alert[k] for k in ("timestamp", "window_start") if k in alert}


def parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def offset_seconds(value: object, reference: datetime | None) -> float | None:
    event = parse_timestamp(value)
    if event is None or reference is None or reference.tzinfo is None:
        return None
    return round((event - reference).total_seconds(), 3)


_PRIVATE = frozenset(
    {
        "incident_id",
        "timestamp",
        "offset_from_alert_sec",
        "collected_at",
        "window_start",
        "window_end",
        "mode",
        "topology_file_exists",
        "noise_seed",
        "real_log_count",
        "scenario_key",
        "raw",
        "rx_packets",
        "tx_packets",
        "msg_rcvd",
        "msg_sent",
        "peer_uptime",
        "ground_truth",
        "root_cause_node",
        "root_cause_interface",
        "label",
        "labels",
        "metadata",
        "fault_type",
        "noise_level",
        "noise_generator_version",
        "alert_generator_version",
        "fault_params",
        "remediation_rubric",
        "labels_index",
        "source_path",
        "path_on_disk",
    }
)


def public_observation(value: Any, reference: datetime | None = None) -> Any:
    """Expose network observations without capture metadata, raw dumps or backend errors."""
    if isinstance(value, list):
        return [public_observation(item, reference) for item in value]
    if not isinstance(value, dict):
        return value
    if "error" in value:
        if value.get("budget_exhausted"):
            return {"error": "Tool budget exhausted. Submit now."}
        message = str(value["error"])
        for prefix in ("Invalid arguments", "Unknown tool"):
            if message.startswith(prefix):
                return {"error": prefix + ". Check the tool schema."}
        return {"error": "Check failed. Verify arguments or try another tool."}
    result = {k: public_observation(v, reference) for k, v in value.items() if k not in _PRIVATE}
    if str(value.get("evidence_id", "")).startswith("log:"):
        result["offset_from_alert_sec"] = offset_seconds(value.get("timestamp"), reference)
    return result
