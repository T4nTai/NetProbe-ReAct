"""Resumable native-tool experiment, fixed to the 36 public dev v5 cases."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import random
import threading
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent.a2_hybrid import VARIANTS, A2Hybrid
from agent.a2_native_tools import NativeClient
from agent.a2_prompt import compact
from agent.llm import LLMConfig, count_tokens
from eval.a2_study import DENY, MODEL, URL
from eval.comparison import LAB_CONTEXT, PROTOCOL
from eval.run_benchmark import _is_valid_prediction, _write_atomic, run_incident
from tools.replay_backend import list_incidents
from tools.schemas import BenchmarkRun

DEV = Path("data/v5/dev")
OUT = Path("results/hybrid-dev-v5")
PUBLIC = "631ed63922619165a8b46c8e2e75371120f140bcfe6d7b88424fa41caddf349f"
MATRIX = [("N0", 1), ("N1", 1), ("N1", 2), ("N1", 3), ("N2", 1)]


def freeze():
    digest = hashlib.sha256()
    for p in sorted(DEV.rglob("*")):
        if p.is_file() and p.name not in ("label.json", "labels_index.json"):
            digest.update(p.relative_to(DEV).as_posix().encode() + b"\0" + p.read_bytes())
    if (
        digest.hexdigest() != PUBLIC
        or MODEL != "deepseek-v4.1-flash-1214"
        or URL != "https://api.vietapi.tech/v1"
    ):
        raise ValueError("Dev inputs, endpoint or model differ from the experiment plan")
    source = {
        p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for d in ("agent", "baselines", "tools", "eval", "datagen")
        for p in Path(d).rglob("*.py")
        if p.name != "hybrid_report.py"
    }
    return dict(
        source=source,
        public_sha256=PUBLIC,
        dataset="v5",
        split="dev",
        protocol=PROTOCOL,
        model=MODEL,
        temperature=0,
        thinking="disabled",
        max_output_tokens=2048,
        prompt_limit=60000,
        scoring_version=3,
        transport="native",
    )


def ensure(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if json.loads(path.read_bytes()) != content:
            raise ValueError(f"Experiment changed at {path}. Use a new output directory.")
    else:
        _write_atomic(path, json.dumps(content, indent=2) + "\n")


def plan(variant):
    cases = list_incidents(DEV)
    ids = [case.name for case in cases]
    if len(set(ids)) != 36 or len(ids) != 36:
        raise ValueError("Expected 36 unique dev incidents")
    ensure(OUT / "freeze.json", freeze())
    tasks = []
    for noise, run in MATRIX:
        folder = OUT / "predictions" / "dev" / variant / noise / f"run{run}"
        manifest = BenchmarkRun(
            system=variant,
            split="dev",
            noise_level=noise,
            run_id=run,
            incident_ids=ids,
            protocol=PROTOCOL,
            model=MODEL,
            temperature=0,
        )
        ensure(folder / "_run.json", manifest.model_dump())
        for case in cases:
            dest = folder / (case.name + ".json")
            tasks.append((noise, run, case, dest))
    random.Random(539).shuffle(tasks)
    return [(n, r, c, d) for n, r, c, d in tasks if not _is_valid_prediction(d, variant, n, r)]


class Guard(NativeClient):
    def native(self, messages, tools):
        if DENY.search(compact([messages, tools])) or any(
            DENY.search(m.get("content") or "") for m in messages
        ):
            raise ValueError("Privacy check failed")
        reply, p, c = super().native(messages, tools)
        if self.config.api_key in compact(reply):
            raise ValueError("Unsafe reply")
        return reply, p, c


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=sorted(VARIANTS), default="A2-Hybrid")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    args = parser.parse_args()
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING"):
        os.environ[name] = "false"
    os.environ["LLM_MAX_PROMPT_TOKENS"] = "60000"
    tasks = plan(args.variant)
    print(args.variant, "dev v5 pending", len(tasks), flush=True)
    if not tasks or not args.run:
        return
    warnings.simplefilter("error", getpass.GetPassWarning)
    key = getpass.getpass("VietAPI key (hidden): ").strip()
    if not key.startswith("sk-") or len(key) < 15:
        raise SystemExit("Missing credential")
    cfg = LLMConfig(
        key,
        base_url=URL,
        model=MODEL,
        thinking="disabled",
        temperature=0,
        max_output_tokens=2048,
        timeout_sec=155,
        max_retries=2,
    )
    count_tokens("warmup")
    stop = threading.Event()
    lock = threading.Lock()
    done = 180 - len(tasks)

    def one(task):
        nonlocal done
        if stop.is_set():
            return
        noise, run, case, dest = task
        client = Guard(cfg)
        client._client._client.follow_redirects = False
        try:
            system = A2Hybrid(client, variant=args.variant)
            system.prompt = LAB_CONTEXT + system.prompt
            system.protocol = PROTOCOL
            record, calls, meta = run_incident(system, case, noise, run)
            if len(calls) > 15 or meta["llm_calls"] > 25:
                raise ValueError("Budget")
            _write_atomic(
                dest.with_suffix(".calls.jsonl"), "".join(compact(c) + "\n" for c in calls)
            )
            _write_atomic(dest.with_suffix(".meta.jsonl"), compact(meta) + "\n")
            _write_atomic(dest, record.model_dump_json(indent=2) + "\n")
            with lock:
                done += 1
                if done % 10 == 0 or task == tasks[0]:
                    print(
                        "Completed",
                        done,
                        "last",
                        meta["stop_reason"],
                        len(calls),
                        "tools",
                        meta["llm_calls"],
                        "responses",
                        flush=True,
                    )
                if task == tasks[0] and not calls and meta["stop_reason"] == "no_action":
                    stop.set()
                    print("No native calls. Inspect provider compatibility.", flush=True)
        except Exception as exc:
            stop.set()
            cause = exc.__cause__ or exc
            print(
                "Stopped",
                type(cause).__name__,
                getattr(cause, "status_code", None),
                getattr(cause, "code", None),
                flush=True,
            )
        finally:
            client._client.close()

    one(tasks[0])
    if not args.pilot and not stop.is_set():
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(one, tasks[1:]))
    if stop.is_set() or (not args.pilot and done != 180):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
