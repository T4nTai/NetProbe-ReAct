"""Dashboard regression checks. Never connect to Docker, Ubuntu, or the test split."""

import json
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from datagen.collector import _parse_frr_log_line
from demo import dashboard, lab_snapshot
from lab import ui_control
from tests.test_live_backend import FakeLabExecutor
from tools.live_backend import LiveBackend

ORIGIN = {"Origin": "http://127.0.0.1:8080"}


@pytest.fixture
def client():
    with TestClient(dashboard.create_app(), headers=ORIGIN) as client:
        yield client


def test_topology_matches_lab(client):
    data = client.get("/api/config").json()
    assert len(data["nodes"]) == len(data["links"]) == 11
    assert len(data["pairs"]) == 6
    assert len(data["faults"]) == 8
    assert not data["control"] and not data["live"]
    assert len({link[k] for link in data["links"] for k in ("a", "b")}) == 22
    assert client.get("/api/config", headers={"Host": "other.example"}).status_code == 400


@pytest.mark.parametrize("fault", lab_snapshot.SCENARIOS)
def test_reversible_simulation(client, fault):
    with client.websocket_connect("/api/stream/simulation") as stream:
        clean = stream.receive_json()
        stream.send_text(fault)
        result = stream.receive_json()
        assert result["fault"] == fault and result["remaining"] > 0
        assert result["devices"] != clean["devices"]
        stream.send_text("ospf_cost_misconfig")
        assert stream.receive_json()["fault"] == fault
        stream.send_text("restore")
        restored = stream.receive_json()
        assert restored["devices"] == clean["devices"]
        assert restored["fault"] is None
        assert len(restored["logs"]) == len(clean["logs"]) + 2


def test_ws_auto_restore_and_isolation(client, monkeypatch):
    monkeypatch.setattr(dashboard, "SIM_DURATION", 0.2)
    with (
        client.websocket_connect("/api/stream/simulation") as a,
        client.websocket_connect("/api/stream/simulation") as b,
    ):
        first = a.receive_json()
        a.send_text("link_down_local")
        assert a.receive_json()["fault"]
        assert not b.receive_json()["fault"]
        assert a.receive_json()["devices"] == first["devices"]


def test_windows_mode_rejects_live_and_unsafe_sources(client):
    assert (
        client.post("/api/control/link_down_remote", headers={"X-NetProbe": "confirm"}).status_code
        == 403
    )
    for mode, origin in [("live", ORIGIN), ("simulation", {"Origin": "https://other.example"})]:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/api/stream/" + mode, headers=origin),
        ):
            pytest.fail("Unexpected websocket connection")
    assert client.get("/api/replay/test/N0").status_code == 404
    assert client.get("/api/replay/inc_0001/N3").status_code == 422
    assert client.post("/api/diagnose/inc_0001/N0/A2").status_code == 422
    assert client.get("/data/dev/inc_0001/label.json").status_code == 404


@pytest.mark.parametrize("component", ["STATIC", "MGMTD"])
def test_live_startup_logs_keep_event_time(component):
    line = f"2026/12/18 14:24:17.996 errors: {component}: [TEST] startup"
    entry = _parse_frr_log_line("r1", line)
    assert entry.timestamp == "2026-12-18T14:24:17.996Z"
    assert entry.message == f"{component}: [TEST] startup"
    assert entry.severity == "error"


def test_live_provider_is_passive(monkeypatch):
    lab = FakeLabExecutor()
    monkeypatch.setattr(lab_snapshot, "LiveBackend", lambda: LiveBackend(lab=lab))
    frame = lab_snapshot.live()
    assert len(frame["devices"]) == 11
    assert len(frame["logs"]) == 2
    assert all("ping" not in cmd and "traceroute" not in cmd for _, cmd in lab.calls)
    assert not frame["fault"]


def test_live_errors_never_show_simulation(monkeypatch):
    monkeypatch.setattr(dashboard, "live", Mock(side_effect=RuntimeError("secret")))
    with TestClient(dashboard.create_app(enable_live=True), headers=ORIGIN) as c:
        with c.websocket_connect("/api/stream/live") as ws:
            frame = ws.receive_json()
            assert "error" in frame and "devices" not in frame
            assert "secret" not in frame["error"]


@pytest.mark.parametrize("fault", [key for key in ui_control.CASES if key.startswith("ospf_")])
def test_live_ospf_checks_effective_settings(fault):
    spec = ui_control.CASES[fault]
    lab = Mock()
    lab.vtysh.return_value.returncode = 0
    control = ui_control.Control(lab)
    baseline = dict(ifUp=True, mtuBytes=1500, cost=10, timerMsecs=10000, timerDeadSecs=40)
    for change in [
        {},
        {"cost": 200},
        {"timerMsecs": 5000},
        {"timerDeadSecs": 20},
        {"mtuBytes": 1400},
        {"ifUp": False},
    ]:
        lab.vtysh.return_value.stdout = json.dumps(
            {"interfaces": {spec.root_cause_interface: baseline | change}}
        )
        assert control._baseline_ospf(spec) is (not change)
        lab.vtysh.assert_called_with(
            spec.root_cause_node, "show ip ospf interface json", timeout=10
        )


def test_control_cannot_overlap_or_bypass_recovery(monkeypatch):
    lab = Mock()
    lab.check_healthy.return_value = (True, "ok")
    lab.exec.return_value.stdout = " mtu 1500 state UP "
    lab.wait_healthy.return_value = True
    injector = Mock()
    monkeypatch.setattr(ui_control, "make_injector", lambda _: injector)
    ctrl = ui_control.Control(lab)
    waiting = Event()
    original_wait = ctrl.stop.wait

    def record_wait(timeout=None):
        assert timeout is None
        waiting.set()
        return original_wait(timeout)

    monkeypatch.setattr(ctrl.stop, "wait", record_wait)
    for fail in (False, True):
        waiting.clear()
        ctrl.request("link_down_remote")
        try:
            assert waiting.wait(2)
            assert ctrl.status() == {"phase": "active", "fault": "link_down_remote"}
            with pytest.raises(ValueError):
                ctrl.request("link_down_local")
            assert injector.revert.call_count == int(fail)
        finally:
            ctrl.request("restore")
            ctrl.job.join(2)
        assert ctrl.status()["phase"] == ("failed" if fail else "done")
        assert not ctrl.job.is_alive()
        if not fail:
            injector.revert.assert_called_once_with(lab)
            injector.revert.side_effect = RuntimeError()
    assert ctrl.status()["phase"] == "failed"
    with pytest.raises(ValueError):
        ctrl.request("link_down_remote")


@pytest.mark.parametrize("manual", [True, False])
def test_live_fault_survives_disconnect_until_restore_or_shutdown(monkeypatch, manual):
    lab = Mock()
    lab.check_healthy.return_value = (True, "ok")
    lab.exec.return_value.stdout = " mtu 1500 state UP "
    lab.wait_healthy.return_value = True
    injector = Mock()
    ctrl = ui_control.Control(lab)
    monkeypatch.setattr(ui_control, "make_injector", lambda _: injector)
    monkeypatch.setattr(dashboard.sys, "platform", "linux")
    monkeypatch.setattr(dashboard, "generating", lambda: False)
    monkeypatch.setattr(dashboard, "Control", lambda: ctrl)
    monkeypatch.setattr(dashboard, "live", lab_snapshot.simulation)
    headers = {**ORIGIN, "X-NetProbe": "confirm"}
    with TestClient(dashboard.create_app(True, True), headers=headers) as c:
        assert c.post("/api/control/link_down_remote").status_code == 200
        ctrl.job.join(0.1)
        with c.websocket_connect("/api/stream/live") as ws:
            assert ws.receive_json()["control"]["phase"] == "active"
        assert c.get("/api/config").json()["controlState"]["phase"] == "active"
        with c.websocket_connect("/api/stream/live") as ws:
            frame = ws.receive_json()
            assert frame["control"]["phase"] == "active" and not frame["remaining"]
        injector.revert.assert_not_called()
        if manual:
            assert c.post("/api/control/restore").status_code == 200
            ctrl.job.join(2)
            assert ctrl.status()["phase"] == "done"
    assert ctrl.status()["phase"] == "done"
    injector.revert.assert_called_once_with(lab)


def test_generation_lock_and_control_origins(monkeypatch):
    monkeypatch.setattr(dashboard.sys, "platform", "linux")
    monkeypatch.setattr(dashboard, "generating", lambda: True)
    controller = Mock()
    controller.status.return_value = {"phase": "idle"}
    controller.job = None
    monkeypatch.setattr(dashboard, "Control", lambda: controller)
    with TestClient(dashboard.create_app(True, True), headers=ORIGIN) as c:
        url = "/api/control/link_down_local"
        assert c.post(url).status_code == 403
        assert c.post(url, headers={"X-NetProbe": "confirm"}).status_code == 409
        controller.request.assert_not_called()


@pytest.mark.skipif(not lab_snapshot.incidents(), reason="Dev archive not extracted")
@pytest.mark.parametrize("noise", ["N0", "N1", "N2"])
def test_replay_and_diagnosis_use_public_data(client, noise, monkeypatch):
    inc = next(iter(lab_snapshot.incidents()))
    real_open = Path.open

    def guard(path, *args, **kwargs):
        assert path.name not in ("label.json", "labels_index.json")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    response = client.get(f"/api/replay/{inc}/{noise}")
    assert response.status_code == 200
    data = response.json()
    assert len(data["devices"]) == 11
    assert len(data["devices"]["h1"]["probes"]) == 3
    assert "fault_type" not in response.text and "root_cause_node" not in response.text
    assert len(data["logs"]) >= {"N0": 50, "N1": 500, "N2": 5000}[noise]
    for system in ("H0", "E2"):
        out = client.post(f"/api/diagnose/{inc}/{noise}/{system}").json()
        record = out["record"]
        metrics = record["runtime_metrics"]
        assert len(out["calls"]) == metrics["tool_calls"] <= 15
        assert all(
            e["evidence_id"] in metrics["observed_evidence_ids"]
            for e in record["prediction"]["evidence"]
        )
