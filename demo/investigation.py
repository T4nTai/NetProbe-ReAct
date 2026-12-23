"""Read-only A2 dashboard adapter. The benchmark runner owns the real ToolSession."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import WebSocketDisconnect

from agent.llm import DeepSeekClient, LLMConfig
from demo.lab_snapshot import ROOT
from eval.run_benchmark import run_incident
from tools.env import load_env
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import BenchmarkRun, PredictionRecord

STUDY = ROOT / "results" / "a2_study_v4"
MODEL = "deepseek-v4.1-flash-1214"
URL = "https://api.vietapi.tech/v1"


@dataclass(frozen=True)
class Settings:
    key: str = field(repr=False)
    model: str = MODEL

    @classmethod
    def load(cls, key=None):
        load_env()
        key = (key or os.getenv("VIETAPI_API_KEY", "")).strip()
        if key.startswith("your_"):
            key = ""
        return cls(key, os.getenv("VIETAPI_MODEL", MODEL))

    def public(self):
        return dict(configured=bool(self.key), model=self.model)


def run_dir(noise, run):
    return STUDY / "full" / "dev" / "A2" / noise / f"run{run}"


def manifest(noise, run):
    directory = run_dir(noise, run)
    if not directory.resolve().is_relative_to(STUDY.resolve()):
        raise ValueError("Invalid playback path")
    data = BenchmarkRun.model_validate_json((directory / "_run.json").read_bytes())
    if (data.system, data.split, data.noise_level, data.run_id) != ("A2", "dev", noise, run):
        raise ValueError("Wrong playback group")
    return data.incident_ids


def available(case, noise):
    runs = []
    for run in (1, 2, 3):
        try:
            if case.name in manifest(noise, run) and all(
                (run_dir(noise, run) / f"{case.name}.{ext}").is_file()
                for ext in ("json", "calls.jsonl", "meta.jsonl")
            ):
                runs.append(run)
        except (OSError, ValueError):
            continue
    return runs


def playback(case: Path, noise: str, run: int):
    """Validate the archived prediction against the current public tool responses."""
    if run not in available(case, noise):
        raise FileNotFoundError
    root = run_dir(noise, run)

    def read(ext):
        path = root / f"{case.name}.{ext}"
        if path.resolve() != root.resolve() / path.name:
            raise ValueError("Invalid playback file")
        return path.read_bytes()

    record = PredictionRecord.model_validate_json(read("json"))
    if (record.system, record.incident_id, record.noise_level, record.run_id) != (
        "A2",
        case.name,
        noise,
        run,
    ):
        raise ValueError("Wrong prediction")
    meta = json.loads(read("meta.jsonl"))
    frozen = (STUDY / "freeze.json").read_bytes()
    if (
        meta["arm"] != "full"
        or meta["freeze"] != hashlib.sha256(frozen).hexdigest()
        or meta["model"] != json.loads(frozen)["model"]
    ):
        raise ValueError("Study mismatch")
    calls = [json.loads(line) for line in read("calls.jsonl").splitlines()]
    metrics = record.runtime_metrics
    if (
        len(calls) != metrics.tool_calls
        or len(calls) > 15
        or meta["llm_calls"] != len(meta["usage"])
        or sum(map(sum, meta["usage"])) != metrics.total_tokens
    ):
        raise ValueError("Incomplete trace")
    session = ToolSession(ReplayBackend(case, noise))
    for call in calls:
        session.call_raw(call["tool"], call["args"])
    verified = session.call_log_dicts()
    for saved, current in zip(calls, verified, strict=True):
        if any(saved[k] != current[k] for k in ("index", "tool", "ok", "evidence_ids")):
            raise ValueError("Trace differs from replay")
        current["latency_ms"] = float(saved["latency_ms"])
    cited = set(record.prediction.cited_evidence_ids)
    for hypothesis in record.prediction.ruled_out:
        cited.update(hypothesis.evidence_ids)
    if (
        session.observed_evidence_ids != set(metrics.observed_evidence_ids)
        or not cited <= session.observed_evidence_ids
    ):
        raise ValueError("Evidence mismatch")
    return dict(
        record=record.model_dump(mode="json"),
        calls=verified,
        source="playback",
        model=meta["model"],
        llmCalls=meta["llm_calls"],
        stop=meta["stop_reason"],
    )


class Cancelled(Exception):
    pass


class TrackedSession:
    def __init__(self, session, emit, *, observations=False):
        self.observations = observations
        self.session = session
        self.emit = emit

    def __getattr__(self, key):
        return getattr(self.session, key)

    def call_raw(self, tool, args):
        self.emit(dict(type="checking", tool=tool, args=args if isinstance(args, dict) else {}))
        result = self.session.call_raw(tool, args)
        event = dict(type="call", call=self.session.call_log_dicts()[-1])
        if self.observations and "error" not in result:
            event["observation"] = result
        self.emit(event)
        return result


class TrackedClient:
    def __init__(self, client, emit):
        self.client = client
        self.model = client.model
        self.emit = emit
        self.inputs = self.outputs = self.rounds = 0

    def complete(self, messages, json_mode=True):
        from eval.a2_study import DENY

        if any(DENY.search(msg["content"]) for msg in messages):
            raise ValueError("Blocked private data")
        self.emit(dict(type="thinking", round=self.rounds + 1))
        response = self.client.complete(messages, json_mode=json_mode)
        self.rounds += 1
        self.inputs += response.prompt_tokens
        self.outputs += response.completion_tokens
        self.emit(
            dict(type="usage", inputs=self.inputs, outputs=self.outputs, llmCalls=self.rounds)
        )
        return response


def diagnose(case, noise, settings, emit, *, live_run=None):
    from agent.a2_react import A2

    client = DeepSeekClient(
        LLMConfig(
            settings.key,
            base_url=URL,
            model=settings.model,
            max_output_tokens=2048,
            timeout_sec=155,
            max_retries=1,
        )
    )
    try:
        client._client._client.follow_redirects = False

        class DashboardRun:
            name = "A2"

            def diagnose(self, ctx):
                ctx.session = TrackedSession(ctx.session, emit)
                return agent.diagnose(ctx)

        if live_run:
            record, calls, meta = live_run.run(client, emit)
        else:
            agent = A2(TrackedClient(client, emit))
            record, calls, meta = run_incident(DashboardRun(), case, noise, 1)
        return dict(
            record=record.model_dump(mode="json"),
            calls=calls,
            source=live_run.mode if live_run else "api",
            model=meta["model"],
            llmCalls=meta["llm_calls"],
            stop=meta["stop_reason"],
        )
    finally:
        client._client.close()


def safe_error(exc):
    status = getattr(exc.__cause__ or exc, "status_code", None)
    return {
        401: "Máy chủ không xác thực được với mô hình. Hãy liên hệ quản trị viên.",
        402: "Đã hết hạn mức sử dụng A2. Hãy liên hệ quản trị viên.",
        403: "Máy chủ chưa được cấp quyền truy cập mô hình.",
        404: "Không tìm thấy mô hình. Hãy kiểm tra cấu hình A2.",
        429: "Đã đạt giới hạn lượt gọi A2. Hãy thử lại sau.",
    }.get(status, "Không thể hoàn tất A2. Kiểm tra kết nối và nguồn dữ liệu.")


class LiveError(Exception):
    """Public failure messages for controlled live acquisition."""


async def stream_diagnosis(ws, case, noise, settings, lock, *, live_run=None):
    """Stop between requests on disconnect. Keep the slot until the worker exits."""
    if not settings.key or not lock.acquire(blocking=False):
        await ws.send_json(
            dict(
                type="error",
                message=(
                    "A2 chưa sẵn sàng. Hãy kiểm tra phiên đăng nhập hoặc liên hệ quản trị viên."
                    if not settings.key
                    else "Một phiên A2 đang chạy. Hãy thử lại sau."
                ),
            )
        )
        await ws.close()
        return
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    stopped = threading.Event()

    def emit(event):
        if stopped.is_set():
            raise Cancelled
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def work():
        try:
            if live_run:
                result = diagnose(case, noise, settings, emit, live_run=live_run)
            else:
                result = diagnose(case, noise, settings, emit)
            event = dict(type="done", result=result)
        except Cancelled:
            return
        except LiveError as exc:
            event = dict(type="error", message=str(exc))
        except Exception as exc:
            event = dict(type="error", message=safe_error(exc))
        finally:
            lock.release()
        if not stopped.is_set():
            loop.call_soon_threadsafe(queue.put_nowait, event)

    loop.run_in_executor(None, work)
    disconnect = asyncio.create_task(ws.receive())
    try:
        while True:
            item = asyncio.create_task(queue.get())
            try:
                await asyncio.wait((item, disconnect), return_when=asyncio.FIRST_COMPLETED)
                if disconnect.done():
                    break
                event = item.result()
                await ws.send_json(event)
                if event["type"] in ("done", "error"):
                    await ws.close()
                    break
            finally:
                item.cancel()
    except (WebSocketDisconnect, OSError):
        pass
    finally:
        stopped.set()
        disconnect.cancel()
