"""Loopback NetProbe dashboard. Run python -m demo.dashboard from the repo root."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from baselines.base import get_system
from demo.investigation import Settings, available, playback, stream_diagnosis
from demo.lab_snapshot import SCENARIOS, TOPOLOGY, incidents, live, replay, simulation
from demo.team import Team
from eval.run_benchmark import run_incident
from lab.ui_control import Control

Noise = Literal["N0", "N1", "N2"]
DIST = Path(__file__).parent / "frontend" / "dist"
SIM_DURATION = 60


def transition(previous, action):
    """Retain the session timeline across simulated faults and restores."""
    updated = simulation(action)
    history = previous["logs"]
    if action:
        event = updated["logs"][-1]
    else:
        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "device": SCENARIOS[previous["fault"]].root_cause_node,
            "daemon": "simulation",
            "message": "Đã khôi phục trạng thái ban đầu.",
            "severity": "notice",
        }
    event["evidence_id"] = "sim:" + event["timestamp"]
    updated["logs"] = [*history[-199:], event]
    return updated


def same_origin(origin):
    if not origin:
        return False
    parsed = urlsplit(origin)
    return parsed.scheme in ("http", "https") and parsed.hostname in ("localhost", "127.0.0.1")


def dev_path(incident):
    path = incidents("v4" if len(incident) == 36 else "v3").get(incident)
    if path is None:
        raise HTTPException(404, "Không tìm thấy incident trong tập dev.")
    return path


def generating():
    # Ubuntu only. A dedicated lab is still required, including during recovery.
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = p.read_bytes().split(b"\0")
        except OSError:
            continue
        if b"datagen.generate_dataset" in args or any(
            arg.endswith(b"generate_dataset.py") for arg in args
        ):
            return True
    return False


def create_app(enable_live=False, enable_faults=False, *, vietapi_key=None, team_hash=None):
    if enable_faults and (not enable_live or sys.platform != "linux"):
        raise ValueError("Live fault control requires --live on a dedicated Linux lab")
    control = Control() if enable_faults else None
    settings = Settings.load(vietapi_key)
    a2_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(app):
        yield
        if control:
            control.request("restore")
            if control.job:
                await asyncio.to_thread(control.job.join)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=1200)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    team = Team(app, team_hash)

    def session_settings(connection):
        if connection.headers.get("x-netprobe-team") == "1" and not team.valid(connection):
            return replace(settings, key="")
        return settings

    @app.get("/api/config")
    def config(request: Request):
        datasets = {v: list(incidents(v)) for v in ("v4", "v3")}
        return {
            **TOPOLOGY,
            "incidents": datasets["v4"] or datasets["v3"],
            "datasets": datasets,
            "a2": session_settings(request).public(),
            "team": request.headers.get("x-netprobe-team") == "1",
            "live": enable_live,
            "control": bool(control),
            "controlState": control.status() if control else None,
        }

    @app.get("/api/replay/{incident}/{noise}")
    def replay_view(incident: str, noise: Noise):
        path = dev_path(incident)
        try:
            return {
                **replay(path, noise),
                "runs": available(path, noise) if len(incident) == 36 else [],
            }
        except (OSError, ValueError, KeyError):
            raise HTTPException(422, "Telemetry thiếu hoặc không hợp lệ.") from None

    @app.post("/api/diagnose/{incident}/{noise}/{system}")
    def diagnose(incident: str, noise: Noise, system: Literal["E2", "H0"]):
        path = dev_path(incident)
        try:
            record, calls, _ = run_incident(get_system(system), path, noise, 1)
        except (ValueError, RuntimeError, OSError, KeyError):
            raise HTTPException(422, "Không thể chẩn đoán incident này.") from None
        return {"record": record.model_dump(mode="json"), "calls": calls}

    @app.get("/api/playback/{incident}/{noise}/{run}")
    def play(incident: str, noise: Noise, run: int):
        case = dev_path(incident)
        if len(incident) != 36 or run not in (1, 2, 3):
            raise HTTPException(404, "Không có bản phát lại này.")
        try:
            return playback(case, noise, run)
        except FileNotFoundError:
            raise HTTPException(404, "Không tìm thấy bản phát lại.") from None
        except (KeyError, TypeError, ValueError, OSError):
            raise HTTPException(422, "Bản phát lại không khớp dữ liệu dev v4.") from None

    @app.websocket("/api/investigate/{incident}/{noise}")
    async def investigate(ws: WebSocket, incident: str, noise: Noise):
        origin = ws.headers.get("origin")
        if (
            not same_origin(origin)
            or urlsplit(origin).netloc != ws.headers.get("host")
            or incident not in (catalog := incidents("v4"))
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            if await asyncio.wait_for(ws.receive_text(), timeout=10) != "start":
                await ws.close(code=1008)
                return
            await stream_diagnosis(ws, catalog[incident], noise, session_settings(ws), a2_lock)
        except (asyncio.TimeoutError, WebSocketDisconnect):
            return

    @app.websocket("/api/live-a2/{mode}")
    async def live_investigate(ws: WebSocket, mode: str):
        from demo.live_diagnosis import LiveRun

        origin = ws.headers.get("origin")
        if (
            not enable_live
            or mode not in ("snapshot", "direct")
            or not same_origin(origin)
            or urlsplit(origin).netloc != ws.headers.get("host")
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            if await asyncio.wait_for(ws.receive_text(), timeout=10) != "start":
                await ws.close(code=1008)
                return
            await stream_diagnosis(
                ws,
                None,
                "N0",
                session_settings(ws),
                a2_lock,
                live_run=LiveRun(mode, control, generating),
            )
        except (asyncio.TimeoutError, WebSocketDisconnect):
            return

    @app.post("/api/control/{action}")
    def change(action: str, request: Request):
        if (
            not control
            or not same_origin(request.headers.get("origin"))
            or request.headers.get("x-netprobe") != "confirm"
        ):
            raise HTTPException(403, "Điều khiển lab đang khóa.")
        if action != "restore" and generating():
            raise HTTPException(409, "Đang sinh dataset. Không thể gieo lỗi.")
        try:
            control.request(action)
        except ValueError:
            raise HTTPException(409, "Kịch bản không hợp lệ hoặc lab đang bận.") from None
        return control.status()

    @app.websocket("/api/stream/{mode}")
    async def stream(ws: WebSocket, mode: str):
        if (
            not same_origin(ws.headers.get("origin"))
            or mode not in ("simulation", "live")
            or (mode == "live" and not enable_live)
        ):
            await ws.close(code=1008)
            return
        await ws.accept()
        snapshot = simulation()
        deadline = None
        loop = asyncio.get_running_loop()
        try:
            while True:
                if ws.headers.get("x-netprobe-team") == "1" and not team.valid(ws):
                    await ws.close(code=1008)
                    return
                if mode == "live":
                    try:
                        snapshot = await asyncio.to_thread(live)
                    except Exception:
                        snapshot = {"error": "Không đọc được lab. Kiểm tra Docker và Containerlab."}
                    if control:
                        snapshot["control"] = control.status()
                elif deadline and deadline <= loop.time():
                    snapshot = transition(snapshot, None)
                    deadline = None
                remaining = round(deadline - loop.time()) if deadline else 0
                await ws.send_json(
                    {
                        **snapshot,
                        "tick": datetime.now(timezone.utc).isoformat(),
                        "remaining": remaining,
                    }
                )
                try:
                    action = await asyncio.wait_for(ws.receive_text(), timeout=1 if deadline else 4)
                except asyncio.TimeoutError:
                    continue
                if mode == "simulation":
                    if action == "restore" and deadline:
                        snapshot, deadline = transition(snapshot, None), None
                    elif action in SCENARIOS and not deadline:
                        snapshot = transition(snapshot, action)
                        deadline = loop.time() + SIM_DURATION
        except WebSocketDisconnect:
            pass

    if DIST.is_dir():
        app.mount("/", StaticFiles(directory=DIST, html=True), name="dashboard")
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NetProbe dashboard")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--ask-vietapi-key", action="store_true", help="Read key without echo")
    parser.add_argument("--live", action="store_true", help="Read a local Ubuntu Containerlab lab")
    parser.add_argument(
        "--enable-faults", action="store_true", help="Opt into dedicated lab control"
    )
    args = parser.parse_args()
    if not (DIST / "index.html").is_file():
        parser.error("Build the frontend first: npm --prefix demo/frontend run build")
    key = getpass.getpass("VietAPI key (hidden): ") if args.ask_vietapi_key else None
    for var in ("LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"):
        os.environ[var] = "false"
    uvicorn.run(
        create_app(
            args.live,
            args.enable_faults,
            vietapi_key=key,
            team_hash=os.getenv("NETPROBE_TEAM_HASH"),
        ),
        host="127.0.0.1",
        port=args.port,
    )
