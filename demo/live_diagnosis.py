"""Ephemeral, read-only A2 investigations on the dedicated Containerlab lab."""

import copy
import secrets
import time

from baselines.base import IncidentContext
from datagen.alert_gen import diagnostic_alert, generate_alert, observation_window
from datagen.collector import collect_probes, collect_snapshots
from datagen.lab_exec import HOSTS, utc_now_iso
from demo.investigation import LiveError, TrackedClient, TrackedSession
from demo.lab_snapshot import DESIGN, TOPOLOGY, live, read_device
from tools.backend_base import IP_TO_HOST_MAP, MAX_LOG_LIMIT
from tools.live_backend import LiveBackend
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import PredictionRecord

CHANGED = "Lab đã thay đổi hoặc đang khôi phục. Đã bỏ kết quả. Hãy chạy lại khi lab ổn định."
INCOMPLETE = "Thiếu dữ liệu lab. Kiểm tra Containerlab, các cổng và kết nối FRR."


class LabTools(LiveBackend):
    """Keep active probes inside the four lab hosts."""

    def search_logs(self, **kwargs):
        # Keep the same bounded lookback as Snapshot, refreshed for each Direct call.
        view = FrozenTools({}, {}, {}, live_logs(self, utc_now_iso()), {})
        result = view.search_logs(**kwargs)
        if "error" not in result:
            result["mode"] = "live"
        return self._track(result)

    def _resolve_probe_endpoints(self, src, dst):
        dst = dst.strip().lower()
        host = IP_TO_HOST_MAP.get(dst, dst)
        if src.strip().lower() not in HOSTS or host not in HOSTS or src.strip().lower() == host:
            return self._error("Choose two distinct lab hosts h1..h4.")
        return super()._resolve_probe_endpoints(src, host)


class FrozenTools(ReplayBackend):
    """Use Replay tool arguments and filters with only in-memory public telemetry."""

    def __init__(self, snapshots, probes, topology, logs, alert):
        self.observed_evidence_ids = set()
        self.topology = topology
        self.logs = logs
        self.data = {
            f"snapshots/{kind}/{name}.json": value
            for kind, devices in snapshots.items()
            for name, value in devices.items()
        }
        self.data.update({"probes.json": probes, "alert.json": alert})

    def _read_json(self, relative):
        return self.data.get(relative)

    def _load_logs(self):
        return self.logs

    def get_topology(self):
        return self._track(copy.deepcopy(self.topology))


def signature(frame):
    """Compare configuration and adjacency, ignoring timers and traffic counters."""
    devices = frame["devices"]
    if frame.get("logError") or any(dev.get("unavailable") for dev in devices.values()):
        raise LiveError(INCOMPLETE)
    ports = {
        f"{node}:{port['ifname']}": port for node, dev in devices.items() for port in dev["ports"]
    }
    if set(ports) != {link[end] for link in TOPOLOGY["links"] for end in ("a", "b")}:
        raise LiveError(INCOMPLETE)
    return (
        {name: dev.get("routes", []) for name, dev in devices.items()},
        {
            name: (
                p["operstate"],
                p["mtu"],
                tuple(p.get("flags", [])),
                tuple(
                    p.get("ospf", {}).get(k)
                    for k in ("area", "cost", "hello_interval_ms", "dead_interval_ms")
                ),
            )
            for name, p in ports.items()
        },
        {
            (node, n["neighbor_id"], n["state"])
            for node, dev in devices.items()
            for n in dev.get("neighbors", [])
        },
        {
            (node, p["peer_ip"], p["remote_as"], p["state"])
            for node, dev in devices.items()
            for p in dev.get("bgp", [])
        },
        {
            (node, name): (
                chain["policy"],
                [
                    {k: v for k, v in rule.items() if k not in ("pkts", "bytes")}
                    for rule in chain["rules"]
                ],
            )
            for node, dev in devices.items()
            for name, chain in dev.get("acl", {}).items()
        },
    )


class LiveRun:
    def __init__(self, mode, control, generating):
        self.mode = mode
        self.control = control
        self.generating = generating

    def stamp(self):
        if self.generating():
            raise LiveError("Đang sinh dataset. Đã khóa chẩn đoán Live.")
        if self.control:
            state = self.control.status()
            if state["phase"] not in ("idle", "done", "rejected", "active"):
                raise LiveError(CHANGED)
            return self.control.job, state["phase"]

    def run(self, client, emit):
        from agent.a2_react import A2

        initial = self.stamp()

        def check():
            if self.stamp() != initial:
                raise LiveError(CHANGED)

        def guarded(event):
            if self.mode == "direct":
                check()
            emit(event)

        emit(dict(type="collecting", mode=self.mode))
        incident = "inc_" + secrets.token_hex(16)
        backend = LabTools()
        frame = live()
        baseline = signature(frame)
        check()
        if self.mode == "snapshot":
            probes = collect_probes(backend.lab)
            check()
            snapshots = collect_snapshots(backend.lab)
            timestamp = utc_now_iso()
            alert = generate_alert(incident, probes, timestamp)
            logs = live_logs(backend, timestamp)
            backend = FrozenTools(snapshots, probes, backend.get_topology(), logs, alert)
            frame = dict(
                devices={n: read_device(backend, n) for n in DESIGN},
                logs=logs,
                alert=alert,
                fault=None,
            )
            if signature(frame) != baseline:
                raise LiveError(CHANGED)
            backend.observed_evidence_ids.clear()
        else:
            timestamp = utc_now_iso()
            alert = {"symptom_type": "degraded_or_alarm"}
        check()
        emit(dict(type="captured", frame=frame, timestamp=timestamp, mode=self.mode))
        session = ToolSession(backend)
        ctx = IncidentContext(
            incident_id=incident,
            noise_level="N0",
            alert=diagnostic_alert(alert),
            session=TrackedSession(session, guarded, observations=self.mode == "direct"),
        )
        agent = A2(TrackedClient(client, guarded))
        start = time.perf_counter()
        output = agent.diagnose(ctx)
        metrics = session.runtime_metrics(
            latency_sec=time.perf_counter() - start,
            prompt_tokens=output.prompt_tokens,
            completion_tokens=output.completion_tokens,
        )
        if self.mode == "direct":
            check()
            if signature(live()) != baseline:
                raise LiveError(CHANGED)
            check()
        record = PredictionRecord(
            incident_id=incident,
            system="A2",
            noise_level="N0",
            prediction=output.diagnosis,
            runtime_metrics=metrics,
        )
        return record, session.call_log_dicts(), output.metadata


def live_logs(backend, timestamp):
    start, end = observation_window(timestamp)
    count = LiveBackend.search_logs(backend, limit=1)["total_matched"]
    rows = LiveBackend.search_logs(
        backend, limit=MAX_LOG_LIMIT, offset=max(0, count - MAX_LOG_LIMIT)
    )
    return [row for row in rows["entries"] if start <= row["timestamp"] <= end]
