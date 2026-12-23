"""Tests for agent/llm.py and the B1 / B1-log single-shot baselines (no real API calls)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from agent.llm import DeepSeekClient, LLMConfig, LLMResponse, count_tokens
from baselines.b1_single_shot import (
    SingleShotBaseline,
    build_system_prompt,
    select_logs,
)
from baselines.base import FatalSystemError, IncidentContext, get_system
from datagen.noise_gen import NOISE_TARGETS
from eval.run_benchmark import run_benchmark
from tests.test_replay_backend import incident  # noqa: F401  (pytest fixture)
from tools import env
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import FAULT_TYPES, PredictionRecord

REPO = Path(__file__).resolve().parent.parent
DEV_DIR = REPO / "data" / "dev"

GOOD_ANSWER = {
    "status": "diagnosed",
    "fault_type": "link_down_remote",
    "candidates": [{"node": "sw1", "confidence": 0.9, "reason": "port down"}],
    "evidence": [{"evidence_id": "iface:sw1:eth2", "summary": "sw1:eth2 down"}],
    "recommended_actions": [
        {"action": "Bring sw1 eth2 up", "target_node": "sw1", "risk_level": "low"}
    ],
}


class FakeClient:
    """Returns canned answers in order and records every request."""

    model = "fake"

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.requests: list[list[dict[str, str]]] = []

    def complete(self, messages: list[dict[str, str]], json_mode: bool = True) -> LLMResponse:
        assert json_mode
        self.requests.append(messages)
        return LLMResponse(self.answers.pop(0), prompt_tokens=1000, completion_tokens=50)


def _ctx(inc_dir: Path, noise: str = "N1") -> IncidentContext:
    session = ToolSession(ReplayBackend(inc_dir, noise))
    return IncidentContext(inc_dir.name, noise, session.backend.get_alert(), session, inc_dir)


# ---------------------------------------------------------------- llm.py


def test_config_requires_api_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(env, "ENV_FILE", tmp_path / ".env")  # ignore the developer's real .env
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPSEEK_API_KEY"):
        LLMConfig.from_env()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "your_deepseek_api_key_here")
    with pytest.raises(RuntimeError):
        LLMConfig.from_env()


def test_config_reads_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(env, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_MODEL", "some-model")
    monkeypatch.setenv("LLM_TEMPERATURE", "0")
    cfg = LLMConfig.from_env()
    assert (cfg.model, cfg.temperature, cfg.base_url) == (
        "some-model",
        0.0,
        "https://api.deepseek.com",
    )


def test_count_tokens_is_positive() -> None:
    assert count_tokens("") == 0
    assert 0 < count_tokens("AdjChg: Nbr 10.255.0.2 Full -> Deleted") < 40


def test_dotenv_settings_reach_every_module(tmp_path: Path) -> None:
    """Regression: MAX_TOOL_CALLS and LLM_MAX_PROMPT_TOKENS in .env used to be ignored."""
    (tmp_path / ".env").write_text("MAX_TOOL_CALLS=7\nLLM_MAX_PROMPT_TOKENS=12345\n")
    code = (
        "import sys, pathlib; from tools import env; env.ENV_FILE = pathlib.Path(sys.argv[1]);"
        "import tools.network_tools as n; from baselines.b1_single_shot import SingleShotBaseline;"
        "print(n.MAX_TOOL_CALLS, SingleShotBaseline(True).max_prompt_tokens)"
    )
    clean = {
        k: v for k, v in os.environ.items() if k not in ("MAX_TOOL_CALLS", "LLM_MAX_PROMPT_TOKENS")
    }

    def run(environ: dict[str, str]) -> str:
        cmd = [sys.executable, "-c", code, str(tmp_path / ".env")]
        return subprocess.run(
            cmd, cwd=REPO, env=environ, capture_output=True, text=True, check=True
        ).stdout.strip()

    assert run(clean) == "7 12345"
    assert run({**clean, "MAX_TOOL_CALLS": "9"}) == "9 12345"  # the shell wins over .env


@pytest.fixture()
def api():  # noqa: ANN201
    """Local OpenAI-compatible server, so the real SDK is exercised without the real API."""
    state: dict = {"status": 200, "error": "nope", "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            state["requests"].append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            if state["status"] == 200:
                message = {"role": "assistant", "content": json.dumps(GOOD_ANSWER)}
                body = {
                    "id": "x",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "m",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16},
                }
            else:
                body = {"error": {"message": state["error"]}}
            data = json.dumps(body).encode()
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    state["client"] = DeepSeekClient(LLMConfig("sk-test", base_url=url, max_retries=0))
    yield state
    server.shutdown()
    server.server_close()


def test_client_request_disables_thinking(api: dict) -> None:
    resp = api["client"].complete([{"role": "user", "content": "hi"}])
    assert (resp.prompt_tokens, resp.completion_tokens) == (11, 5)
    sent = api["requests"][0]
    assert sent["model"] == "deepseek-flash"
    assert sent["thinking"] == {"type": "disabled"}
    assert sent["temperature"] == 0.0
    assert sent["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    ("status", "error", "fatal"),
    [
        (401, "bad key", True),
        (402, "Insufficient Balance", True),
        (400, "Model Not Exist", True),
        (400, "prompt too long", False),
        (500, "server error", False),
    ],
)
def test_only_unrecoverable_api_errors_are_fatal(
    api: dict, status: int, error: str, fatal: bool
) -> None:
    api.update(status=status, error=error)
    with pytest.raises(Exception) as caught:  # noqa: PT011
        api["client"].complete([{"role": "user", "content": "hi"}])
    assert isinstance(caught.value, FatalSystemError) is fatal


# ---------------------------------------------------------------- prompt building


def test_system_prompt_lists_every_fault_type() -> None:
    prompt = build_system_prompt()
    assert all(ft in prompt for ft in FAULT_TYPES)
    assert "Never invent IDs" in prompt


def test_b1_prompt_has_all_telemetry(incident: Path) -> None:  # noqa: F811
    messages, observed, meta = SingleShotBaseline(False, FakeClient()).build_messages(
        _ctx(incident)
    )
    user = messages[1]["content"]
    for section in (
        "## ALERT",
        "## TOPOLOGY",
        "## INTERFACES",
        "## OSPF_NEIGHBORS",
        "## OSPF_INTERFACES",
        "## BGP_SUMMARY",
        "## ROUTES",
        "## ACL",
        "## PING",
        "## TRACEROUTE",
        "## LOGS (500 of 500 lines",
    ):
        assert section in user
    assert meta["input_mode"] == "full"
    assert "h1 cannot reach h2." in user
    assert {"topo:lab", "iface:sw1:eth2", "acl:r1:FORWARD:1", "probe:ping:h1:h2"} <= observed
    assert sum(e.startswith("log:") for e in observed) == 500
    assert '"raw"' not in user  # raw probe output is dropped to save tokens
    assert meta["prompt_tokens_estimate"] > 0


def test_b1_log_uses_only_log_evidence(incident: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ctx = _ctx(incident, "N1")

    def forbidden(*args, **kwargs):
        pytest.fail("B1-log must not read non-log telemetry")

    for method in (
        "get_topology",
        "get_interface_status",
        "get_ospf_neighbors",
        "get_ospf_interface",
        "get_bgp_summary",
        "get_routes",
        "get_acl",
        "ping",
        "traceroute",
    ):
        monkeypatch.setattr(ctx.session.backend, method, forbidden)
    messages, observed, meta = get_system("B1-log").build_messages(ctx)
    user = messages[1]["content"]
    assert user.startswith("## LOGS (500 of 500 lines")
    assert "h1 cannot reach h2." not in user
    assert "## ALERT" not in user and "topo:lab" not in messages[0]["content"]
    assert messages[0]["content"] == build_system_prompt()
    assert meta["input_mode"] == "logs_only"
    assert meta["log_lines_kept"] == 500 and meta["log_lines_dropped"] == 0
    assert len(observed) == 500 and all(e.startswith("log:") for e in observed)


@pytest.mark.parametrize("logs_only", [False, True])
def test_log_truncation_and_observed_ids(incident: Path, monkeypatch, logs_only: bool) -> None:  # noqa: F811
    monkeypatch.setenv("LLM_MAX_PROMPT_TOKENS", "40000")
    system = SingleShotBaseline(logs_only, FakeClient())
    messages, observed, meta = system.build_messages(_ctx(incident, "N2"))
    assert 0 < meta["log_lines_kept"] < 5000
    assert meta["log_lines_dropped"] == 5000 - meta["log_lines_kept"]
    assert "lines omitted for context limit" in messages[1]["content"]
    assert count_tokens(messages[0]["content"] + messages[1]["content"]) <= 40000
    log_lines = messages[1]["content"].split("## LOGS (")[1].splitlines()[1:]
    assert len(log_lines) == meta["log_lines_kept"]
    assert {row.split()[0] for row in log_lines} == {i for i in observed if i.startswith("log:")}


@pytest.mark.parametrize("logs_only", [False, True])
def test_no_request_without_room_for_logs(incident: Path, monkeypatch, logs_only: bool) -> None:  # noqa: F811
    monkeypatch.setenv("LLM_MAX_PROMPT_TOKENS", "100")
    client = FakeClient()
    with pytest.raises(ValueError, match="no room for logs"):
        SingleShotBaseline(logs_only, client).diagnose(_ctx(incident))
    assert not client.requests


def test_missing_input_does_not_silently_change_baseline(incident: Path, monkeypatch) -> None:  # noqa: F811
    ctx = _ctx(incident)
    backend = ctx.session.backend
    monkeypatch.setattr(backend, "get_acl", lambda device: {"error": "unavailable"})
    with pytest.raises(RuntimeError, match="Cannot collect get_acl"):
        get_system("B1").build_messages(ctx)
    monkeypatch.setattr(backend, "search_logs", lambda **kw: {"error": "unavailable"})
    with pytest.raises(RuntimeError, match="Cannot collect search_logs"):
        get_system("B1-log").build_messages(ctx)


def test_select_logs_prefers_severity_then_incident_window() -> None:
    alert = {"window_start": "2026-01-01T00:00:00Z", "timestamp": "2026-01-01T00:01:00Z"}
    entries = [
        {
            "evidence_id": "log:r1:000001",
            "timestamp": "2026-01-01T00:00:30Z",
            "severity": "info",
            "message": "a",
        },
        {
            "evidence_id": "log:r1:000002",
            "timestamp": "2026-01-01T00:00:59Z",
            "severity": "error",
            "message": "b",
        },
        {
            "evidence_id": "log:r1:000003",
            "timestamp": "2026-01-01T00:00:01Z",
            "severity": "warning",
            "message": "c",
        },
        {
            "evidence_id": "log:r1:000004",
            "timestamp": "2026-01-01T00:05:00Z",
            "severity": "info",
            "message": "d",
        },
    ]
    one_line = count_tokens("log:r1:000001 -30.000s None None info a") + 1
    kept, dropped = select_logs(entries, alert, token_budget=3 * one_line)
    assert [e["evidence_id"] for e in kept] == ["log:r1:000003", "log:r1:000001", "log:r1:000002"]
    assert dropped == 1  # the info line far from the window goes first


# ---------------------------------------------------------------- diagnose


def test_diagnose_returns_tokens_and_observed_ids(incident: Path) -> None:  # noqa: F811
    client = FakeClient(json.dumps(GOOD_ANSWER))
    ctx = _ctx(incident)
    out = SingleShotBaseline(False, client).diagnose(ctx)
    assert out.diagnosis.fault_type == "link_down_remote"
    assert (out.prompt_tokens, out.completion_tokens) == (1000, 50)
    assert "iface:sw1:eth2" in out.extra_observed_ids
    assert ctx.session.tool_calls == 0  # B1 reads data directly; no agent tool calls
    assert out.metadata["repair_attempts"] == 0
    assert len(client.requests) == 1


def test_invalid_json_gets_one_repair(incident: Path) -> None:  # noqa: F811
    bad = {**GOOD_ANSWER, "candidates": []}  # diagnosed without candidates -> invalid
    client = FakeClient("```json\n" + json.dumps(bad) + "\n```", json.dumps(GOOD_ANSWER))
    out = SingleShotBaseline(False, client).diagnose(_ctx(incident))
    assert out.metadata["repair_attempts"] == 1
    assert out.prompt_tokens == 2000  # both calls are counted
    repair_msg = client.requests[1][-1]["content"]
    assert "invalid" in repair_msg and client.requests[1][-2]["role"] == "assistant"


def test_still_invalid_after_repair_raises(incident: Path) -> None:  # noqa: F811
    client = FakeClient("not json at all", '{"status": "diagnosed"}')
    with pytest.raises(RuntimeError, match="invalid diagnosis after one repair"):
        SingleShotBaseline(False, client).diagnose(_ctx(incident))


def test_fatal_errors_keep_existing_predictions(
    incident: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api: dict,
) -> None:
    """Regression: running without a key used to delete earlier results."""
    out = tmp_path / "preds"
    good = SingleShotBaseline(False, FakeClient(json.dumps(GOOD_ANSWER)))
    run_benchmark(good, incident.parent, out, ["N1"], verbose=False)
    run_dir = out / "dev" / "B1" / "N1" / "run1"
    before = {p.name: p.read_bytes() for p in run_dir.iterdir()}

    monkeypatch.setattr(env, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(FatalSystemError, match="DEEPSEEK_API_KEY"):
        run_benchmark(get_system("B1"), incident.parent, out, ["N1"], verbose=False)
    assert {p.name: p.read_bytes() for p in run_dir.iterdir()} == before

    api.update(status=401)  # the key exists but is rejected mid-run
    with pytest.raises(FatalSystemError, match="401"):
        rejected = SingleShotBaseline(False, api["client"])
        run_benchmark(rejected, incident.parent, out, ["N1"], verbose=False)
    assert (run_dir / "inc_0001.json").read_bytes() == before["inc_0001.json"]


def test_registry_and_runner_metadata(incident: Path, tmp_path: Path) -> None:  # noqa: F811
    assert get_system("B1").name == "B1"
    assert get_system("B1-log").name == "B1-log"  # lazily creates the client: no key needed yet

    client = FakeClient(json.dumps(GOOD_ANSWER))
    system = SingleShotBaseline(True, client)
    summary = run_benchmark(system, incident.parent, tmp_path, ["N0"], verbose=False)
    assert summary.written == 1
    prompt = client.requests[0][1]["content"]
    assert "inc_0001" not in prompt and "2026-11-25" not in prompt
    assert "window_start" not in prompt and "-17.598s r1 ospfd" in prompt
    run_dir = tmp_path / "dev" / "B1-log" / "N0" / "run1"
    record = PredictionRecord.model_validate_json(
        (run_dir / "inc_0001.json").read_text(encoding="utf-8")
    )
    assert record.runtime_metrics.total_tokens == 1050
    observed = record.runtime_metrics.observed_evidence_ids
    assert "iface:sw1:eth2" not in observed
    assert len(observed) == NOISE_TARGETS["N0"] and all(i.startswith("log:") for i in observed)
    meta = json.loads((run_dir / "inc_0001.meta.jsonl").read_text(encoding="utf-8"))
    assert meta["log_lines_total"] == NOISE_TARGETS["N0"]
    assert meta["input_version"] == 2 and meta["input_mode"] == "logs_only"


@pytest.mark.skipif(not (DEV_DIR / "index.json").is_file(), reason="data/dev not extracted")
def test_real_dev_prompt_fits_context() -> None:
    inc = DEV_DIR / "inc_0001"
    _, _, b1 = SingleShotBaseline(False, FakeClient()).build_messages(_ctx(inc, "N2"))
    _, _, b1_log = SingleShotBaseline(True, FakeClient()).build_messages(_ctx(inc, "N2"))
    assert b1["prompt_tokens_estimate"] <= 60000
    assert b1["log_lines_dropped"] > 0
    assert b1_log["prompt_tokens_estimate"] <= 60000
    assert b1_log["log_lines_dropped"] > 0  # N2 does not fit and must be truncated
