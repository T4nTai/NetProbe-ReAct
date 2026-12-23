"""Shared validation at the dataset publication and Replay boundaries."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ValidationError

from tools.backend_base import HOST_IP_MAP
from tools.schemas import (
    FAULT_TYPES,
    SNAPSHOT_MODELS,
    Alert,
    BgpSummarySnapshot,
    InterfaceSnapshot,
    LogRecord,
    Probes,
)

_PRIVATE = re.compile(
    r"scenario_key|root_cause|fault_type|fault_params|ground_truth|remediation_rubric|"
    r"noise_seed|real_log_count|noise_generator_version|alert_generator_version|"
    r"(?:dev|test)_[a-z_]+_\d{2}(?:_|$)|smoke_(?:link|ospf|bgp|acl)_|"
    r"labels?_index\.json|label\.json|" + "|".join(FAULT_TYPES)
)


def _check_fields(value: Any) -> None:
    # The shared schemas tolerate extensions for general readers. At these two
    # boundaries reject extras at every depth, including list items and map values.
    if isinstance(value, BaseModel):
        if value.model_extra:
            raise ValueError("Unexpected telemetry fields")
        for field in value.model_fields_set:
            _check_fields(getattr(value, field))
    elif isinstance(value, list):
        for item in value:
            _check_fields(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_fields(key)
            _check_fields(item)
    elif isinstance(value, str) and _PRIVATE.search(value.casefold()):
        raise ValueError("Private marker in telemetry")


def validate_public(relative: str, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the full input before projecting legacy snapshots for diagnostic use."""
    if relative == "alert.json":
        model = Alert
    elif relative == "probes.json":
        model = Probes
    else:
        model = SNAPSHOT_MODELS[relative.split("/")[1]]
    try:
        parsed = model.model_validate(data, strict=True)
        _check_fields(parsed)
    except ValidationError:
        raise ValueError("Invalid telemetry schema") from None
    if relative == "probes.json":
        for kind, prefix in (("ping", "ping"), ("traceroute", "trace")):
            for key, probe in data[kind].items():
                src, dst = probe["src"], probe["dst"]
                if (
                    src not in HOST_IP_MAP
                    or src == dst
                    or probe["dst_ip"] != HOST_IP_MAP.get(dst)
                    or key != f"{src}->{dst}"
                    or probe["evidence_id"] != f"probe:{prefix}:{src}:{dst}"
                ):
                    raise ValueError("Invalid probe identity")
    elif relative.startswith("snapshots/acl/"):
        if set(data["chains"]) != {"INPUT", "FORWARD", "OUTPUT"}:
            raise ValueError("Unexpected ACL chains")
    if isinstance(parsed, (InterfaceSnapshot, BgpSummarySnapshot)):
        # Honor Field(exclude=True) without inventing missing measurements.
        return parsed.model_dump(exclude_unset=True)
    return data


def validate_log(record: dict[str, Any]) -> None:
    try:
        row = LogRecord.model_validate(record, strict=True)
    except ValidationError:
        raise ValueError("Invalid log schema") from None
    if (
        row.model_extra
        or not row.evidence_id.startswith(f"log:{row.device}:")
        or (row.source == "ip_monitor") != (row.daemon == "kernel")
        or not row.message.strip()
        or _PRIVATE.search(row.message.casefold())
        or _PRIVATE.search(row.timestamp.casefold())
    ):
        raise ValueError("Invalid or private log data")
