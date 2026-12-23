"""No paid calls. Set NETPROBE_LAB_TEST=1 on the dedicated Ubuntu lab for real probes."""

import os
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from demo import dashboard, investigation, lab_snapshot
from demo import live_diagnosis as ld
from eval.a2_study import Preview
from tools.replay_backend import ReplayBackend

ORIGIN = "http://127.0.0.1:8080"
URL = "ws://127.0.0.1:8080/api/live-a2/"


@pytest.fixture
def app(monkeypatch):
    client = Preview()
    client._client = Mock()
    monkeypatch.setattr(investigation, "DeepSeekClient", lambda config: client)
    with TestClient(
        dashboard.create_app(True, vietapi_key="test-only"),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    ) as app:
        yield app


def events(app, mode):
    with app.websocket_connect(URL + mode) as ws:
        ws.send_text("start")
        while True:
            msg = ws.receive_json()
            yield msg
            if msg["type"] in ("error", "done"):
                break


def test_access(app, monkeypatch):
    with pytest.raises(WebSocketDisconnect), app.websocket_connect(URL + "other"):
        pytest.fail()
    with (
        pytest.raises(WebSocketDisconnect),
        app.websocket_connect(URL + "direct", headers={"origin": "http://localhost:1234"}),
    ):
        pytest.fail()
    with (
        TestClient(dashboard.create_app(), headers={"Origin": ORIGIN}) as locked,
        pytest.raises(WebSocketDisconnect),
        locked.websocket_connect(URL + "direct"),
    ):
        pytest.fail()
    monkeypatch.setattr(dashboard, "generating", lambda: True)
    assert "dataset" in list(events(app, "snapshot"))[-1]["message"]


def test_invalid_live_probes_are_counted():
    backend = ld.LabTools(lab=Mock())
    session = ld.ToolSession(backend)
    for src, dst in (("h1", "8.8.8.8"), ("h1", "h1"), ("r1", "h3")):
        assert "error" in session.call_raw("ping", dict(src=src, dst=dst))
    assert len(session.call_log_dicts()) == 3
    assert not backend.lab.mock_calls


def test_missing_port_and_transition():
    frame = lab_snapshot.simulation()
    frame["devices"]["r1"]["ports"].pop()
    with pytest.raises(ld.LiveError):
        ld.signature(frame)
    control = Mock()
    control.status.return_value = dict(phase="restoring")
    with pytest.raises(ld.LiveError):
        ld.LiveRun("direct", control, lambda: False).stamp()


@pytest.fixture
def replay_lab(monkeypatch):
    cases = lab_snapshot.incidents("v4")
    if not cases:
        pytest.skip("Requires dev v4")
    path = next(iter(cases.values()))
    backend = ReplayBackend(path, "N0")
    backend.lab = Mock()
    monkeypatch.setattr(ld, "live", lambda: lab_snapshot.replay(path, "N0"))
    monkeypatch.setattr(ld, "LabTools", lambda: backend)
    monkeypatch.setattr(ld, "collect_probes", lambda _: backend._read_json("probes.json"))
    monkeypatch.setattr(
        ld,
        "collect_snapshots",
        lambda _: {
            folder.name: {
                p.stem: backend._read_json(p.relative_to(path).as_posix())
                for p in folder.glob("*.json")
            }
            for folder in (path / "snapshots").iterdir()
        },
    )
    monkeypatch.setattr(ld, "live_logs", lambda *_: [])
    return backend


def verify(stream, mode):
    assert stream[-1]["type"] == "done", stream[-1].get("message")
    result = stream[-1]["result"]
    assert result["source"] == mode
    captured = next(m for m in stream if m["type"] == "captured")
    assert "control" not in captured["frame"]
    assert len(captured["frame"]["devices"]) == 11
    if mode == "snapshot":
        assert sum(len(d.get("probes", {})) for d in captured["frame"]["devices"].values()) == 12
    calls = [m for m in stream if m["type"] == "call"]
    assert len(calls) == 10
    assert all(c["call"]["ok"] for c in calls)
    assert all(("observation" in c) == (mode == "direct") for c in calls)
    assert result["record"]["runtime_metrics"]["tool_calls"] == 10
    assert set(result["record"]["runtime_metrics"]["observed_evidence_ids"]) == {
        eid for c in calls for eid in c["call"]["evidence_ids"]
    }


@pytest.mark.parametrize("mode", ["direct", "snapshot"])
def test_live_ws_replay(app, replay_lab, mode):
    verify(list(events(app, mode)), mode)


@pytest.mark.parametrize("mode", ["direct", "snapshot"])
def test_restoration_after_capture(replay_lab, mode):
    control = Mock()
    control.status.return_value = dict(phase="active", fault="private")
    job = ld.LiveRun(mode, control, lambda: False)

    def restore(event):
        if event["type"] == "captured":
            control.status.return_value = dict(phase="done")

    client = Mock(wraps=Preview())
    client.model = "offline"

    if mode == "direct":
        with pytest.raises(ld.LiveError):
            job.run(client, restore)
        client.complete.assert_not_called()
    else:
        assert len(job.run(client, restore)[1]) == 10


def test_discard_mid_capture(replay_lab, monkeypatch):
    control = Mock()
    control.status.return_value = dict(phase="idle")

    def changed(_):
        control.job = object()
        return {}

    monkeypatch.setattr(ld, "collect_probes", changed)
    with pytest.raises(ld.LiveError):
        ld.LiveRun("snapshot", control, lambda: False).run(Mock(), lambda _: None)


@pytest.mark.skipif(os.environ.get("NETPROBE_LAB_TEST") != "1", reason="Dedicated lab only")
@pytest.mark.parametrize("mode", ["direct", "snapshot"])
def test_containerlab(app, mode):
    verify(list(events(app, mode)), mode)


def test_external_route_change_discards_direct(replay_lab, monkeypatch):
    first = lab_snapshot.simulation()
    second = lab_snapshot.simulation()
    second["devices"]["r1"]["routes"].pop()
    monkeypatch.setattr(ld, "live", Mock(side_effect=[first, second]))
    with pytest.raises(ld.LiveError, match="Lab đã thay đổi"):
        ld.LiveRun("direct", None, lambda: False).run(Preview(), lambda _: None)


def test_packet_counters_do_not_invalidate_capture():
    frame = lab_snapshot.simulation()
    rules = frame["devices"]["r1"]["acl"]["FORWARD"]["rules"]
    rules.append({"target": "DROP", "pkts": 1, "bytes": 60})
    before = ld.signature(frame)
    rules[0].update(pkts=2, bytes=120)
    assert before == ld.signature(frame)
    rules.clear()
    assert before != ld.signature(frame)
