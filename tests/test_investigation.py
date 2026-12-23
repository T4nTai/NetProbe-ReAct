"""Dashboard A2 tests run entirely offline on public dev v4 observations."""

import json
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from demo import dashboard, investigation, lab_snapshot
from eval.a2_study import Preview

BASE = "http://127.0.0.1:8080"
WS = "ws://127.0.0.1:8080/api/investigate/"
SECRET = "dummy-vietapi-credential"


@pytest.fixture
def case():
    paths = lab_snapshot.incidents("v4")
    if not paths:
        pytest.skip("Requires dev v4 archive")
    return next(iter(paths.values()))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(
        investigation, "DeepSeekClient", Mock(side_effect=AssertionError("no network"))
    )
    app = dashboard.create_app(vietapi_key=SECRET)
    with TestClient(app, base_url=BASE, headers={"Origin": BASE}) as c:
        yield c


def test_config_and_v4_replay_without_labels(client, case, monkeypatch):
    original = Path.open

    def guarded(path, *args, **kwargs):
        assert path.name not in ("label.json", "labels_index.json")
        assert "test" not in path.parts
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    response = client.get("/api/config")
    assert SECRET not in response.text
    assert response.json()["a2"]["configured"]
    assert set(response.json()["a2"]) == {"configured", "model"}
    assert case.name in response.json()["datasets"]["v4"]
    frame = client.get(f"/api/replay/{case.name}/N1").json()
    assert len(frame["logs"]) == 500
    for system in ("H0", "E2"):
        result = client.post(f"/api/diagnose/{case.name}/N1/{system}").json()
        assert result["record"]["incident_id"] == case.name
        assert len(result["calls"]) <= 15
    assert client.get(f"/api/playback/{case.name}/N1/4").status_code == 404
    assert client.get("/api/playback/inc_0001/N1/1").status_code == 404
    assert client.get(f"/api/playback/{case.name}/N9/1").status_code == 422
    if frame["runs"]:
        response = client.get(f"/api/playback/{case.name}/N1/1")
        assert response.status_code == 200 and SECRET not in response.text
        assert response.json()["source"] == "playback"


@pytest.mark.parametrize("noise", ["N0", "N1", "N2"])
def test_playback_keeps_run_identity(client, case, noise):
    if not investigation.available(case, noise):
        pytest.skip("Requires archived A2 study")
    for run in (1, 2, 3):
        result = client.get(f"/api/playback/{case.name}/{noise}/{run}").json()
        record = result["record"]
        assert (
            record["system"],
            record["incident_id"],
            record["noise_level"],
            record["run_id"],
        ) == ("A2", case.name, noise, run)
        assert record["runtime_metrics"]["tool_calls"] == len(result["calls"]) <= 15
        assert result["llmCalls"] > 0


def test_playback_rejects_modified_trace(tmp_path, case, client, monkeypatch):
    if not investigation.available(case, "N1"):
        pytest.skip("Requires archived A2 study")
    folder = investigation.run_dir("N1", 1)
    target = tmp_path / "full" / "dev" / "A2" / "N1" / "run1"
    target.mkdir(parents=True)
    (tmp_path / "freeze.json").write_bytes((investigation.STUDY / "freeze.json").read_bytes())
    for name in ("_run.json", case.name + ".json", case.name + ".meta.jsonl"):
        (target / name).write_bytes((folder / name).read_bytes())
    log = case.name + ".calls.jsonl"
    calls = [json.loads(line) for line in (folder / log).read_bytes().splitlines()]
    calls[0]["evidence_ids"].append("log:r1:999999")
    (target / log).write_text("\n".join(map(json.dumps, calls)))
    monkeypatch.setattr(investigation, "STUDY", tmp_path)
    assert client.get(f"/api/playback/{case.name}/N1/1").status_code == 422


def test_no_api_key_and_invalid_requests(client, case, monkeypatch):
    for route, origin in [
        (case.name + "/N1", "http://127.0.0.1:9999"),
        ("inc_0001/N1", BASE),
        ("inc_" + "0" * 32 + "/N1", BASE),
        (case.name + "/N8", BASE),
    ]:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(WS + route, headers={"Origin": origin}),
        ):
            pytest.fail("Rejected request was accepted")
    with client.websocket_connect(WS + case.name + "/N1") as ws:
        ws.send_text("go")
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    monkeypatch.setenv("VIETAPI_API_KEY", "")
    with TestClient(dashboard.create_app(), headers={"Origin": BASE}) as c:
        with c.websocket_connect(WS + case.name + "/N1") as ws:
            ws.send_text("start")
            assert ws.receive_json()["type"] == "error"
    investigation.DeepSeekClient.assert_not_called()


def test_streams_calls_and_usage_without_leaking_credentials(client, case, monkeypatch):
    mock = Preview()
    mock._client = Mock()
    monkeypatch.setattr(investigation, "DeepSeekClient", lambda cfg: mock)
    events = []
    with client.websocket_connect(WS + case.name + "/N1") as ws:
        ws.send_text("start")
        while True:
            event = ws.receive_json()
            events.append(event)
            if event["type"] in ("error", "done"):
                break
    assert SECRET not in json.dumps(events)
    assert events[-1]["type"] == "done"
    result = events[-1]["result"]
    assert result["record"]["system"] == "A2"
    assert result["source"] == "api"
    assert [e["call"] for e in events if e["type"] == "call"] == result["calls"]
    assert len(result["calls"]) == 10
    assert len([e for e in events if e["type"] == "usage"]) == result["llmCalls"] == 4
    assert events[0]["type"] == "thinking"
    mock._client.close.assert_called_once()


def test_redacts_api_errors(client, case, monkeypatch):
    monkeypatch.setattr(investigation, "diagnose", Mock(side_effect=RuntimeError(SECRET)))
    with client.websocket_connect(WS + case.name + "/N1") as ws:
        ws.send_text("start")
        event = ws.receive_json()
        assert event["type"] == "error" and SECRET not in str(event)
        assert "vietapi" not in event["message"].lower()


def test_disconnect_stops_future_requests_and_rejects_overlap(client, case, monkeypatch):
    resume, finished = Event(), Event()

    def worker(path, noise, settings, emit):
        emit({"type": "thinking"})
        resume.wait(5)
        try:
            emit({"type": "usage"})
        except investigation.Cancelled:
            finished.set()
            raise

    monkeypatch.setattr(investigation, "diagnose", worker)
    with client.websocket_connect(WS + case.name + "/N1") as ws:
        ws.send_text("start")
        assert ws.receive_json()["type"] == "thinking"
        with client.websocket_connect(WS + case.name + "/N1") as second:
            second.send_text("start")
            assert second.receive_json()["type"] == "error"
    resume.set()
    assert finished.wait(2)
