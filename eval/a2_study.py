"""Dev v4 only. Freeze, preview and run A2 robustness and prompt controls on VietAPI."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

from agent.a2_prompt import compact, system_prompt
from agent.a2_react import A2
from agent.llm import DeepSeekClient, LLMConfig, LLMResponse
from baselines.base import FatalSystemError
from eval.run_benchmark import _is_valid_prediction, _write_atomic, run_incident
from tools.replay_backend import list_incidents
from tools.schemas import BenchmarkRun

DEV = Path("data/v4/dev")
OUT = Path("results/a2_study_v4")
MODEL = "deepseek-v4.1-flash-1214"
URL = "https://api.vietapi.tech/v1"
NOISE = ("N0", "N1", "N2")
DENY = re.compile(
    r"inc_[a-f0-9]{32}|scenario_key|root_cause_node|root_cause_interface|ground_truth"
    r"|remediation_rubric|label(s?_index)?\.json|window_start|window_end|collected_at"
    r"|noise_seed|real_log_count|sk-[a-z0-9_-]{14,}|\d{4}-\d\d-\d\dT\d\d:|192\.168\.1\."
    r"|[a-z]:\\users\\|-----BEGIN .*PRIVATE KEY"
    r'|"(rx_packets|tx_packets|msg_rcvd|msg_sent|peer_uptime)"\s*:',
    re.I,
)


def prompts() -> dict[str, str]:
    original = system_prompt()
    offset = original.index('{"fault_types":')
    text, contract = original[:offset], json.loads(original[offset:])
    start, end = text.index("- Compare both ends"), text.index("Final format")
    no_hints = text[:start] + text[end:]
    minimal = (
        text[: text.index("Checks example")]
        + 'Checks format: {"checks":[{"tool":"...","args":{}}]}. '
        + "Use 1 to 4 checks per turn within budget.\n"
        + text[end:]
    )
    # Retain schema enums (valid arguments) and the unmodified get_topology result.
    generic = {
        "link_down_local": "an interface on a router is administratively down",
        "link_down_remote": "a switch port is administratively down",
        "ospf_cost_misconfig": "an OSPF interface cost causes a detour",
        "ospf_mtu_mismatch": "inconsistent MTU prevents OSPF adjacency",
        "ospf_timer_mismatch": "OSPF hello/dead intervals differ between peers",
        "bgp_neighbor_misconfig": "wrong remote AS or administrative shutdown",
        "bgp_tcp_blocked": "a filter blocks eBGP TCP port 179",
        "acl_block_traffic": contract["fault_types"]["acl_block_traffic"],
        "no_fault": contract["fault_types"]["no_fault"],
    }
    bare = {
        "fault_types": list(contract["fault_types"]),
        "tools": [{"name": t["name"], "parameters": t["parameters"]} for t in contract["tools"]],
    }
    stripped = text.replace(" (normal hello/dead 10000/40000)", "")
    stripped = stripped.replace(" (including the ISP router)", "")
    for tool in contract["tools"]:
        tool["description"] = re.sub(
            r" \((?:OSPF cost|r1[. ]|any router|h1\.\.).*?\)", "", tool["description"]
        )
    return {
        "full": original,
        "minimal": minimal + compact(bare),
        "no_hints": no_hints + original[offset:],
        "no_topology_hints": stripped + compact({**contract, "fault_types": generic}),
    }


def dev_cases() -> list[Path]:
    cases = list_incidents(DEV)
    if (
        len(cases) != 36
        or len(set(cases)) != 36
        or any(
            not re.fullmatch("inc_[0-9a-f]{32}", p.name) or p.resolve().parent != DEV.resolve()
            for p in cases
        )
    ):
        raise ValueError("Expected the 36 opaque dev v4 cases")
    return cases


def standard_plan(cases):
    return {
        (arm, n, i): cases
        for arm in prompts()
        for n in (NOISE if arm == "full" else ("N1",))
        for i in (range(1, 4) if arm == "full" else (1,))
    }


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def freeze(root, plan, templates, extra_files=()):
    paths = [
        Path("agent/a2_react.py"),
        Path("agent/a2_prompt.py"),
        Path("agent/llm.py"),
        Path("baselines/e2_static_analyzer.py"),
        Path("baselines/b1_single_shot.py"),
        Path("baselines/base.py"),
        Path("eval/run_benchmark.py"),
        Path("eval/evaluator.py"),
        Path("eval/a2_study.py"),
        Path("datagen/alert_gen.py"),
        *Path("tools").glob("*.py"),
        *extra_files,
    ]
    inputs = hashlib.sha256()
    for case in sorted(set().union(*plan.values())):
        files = [
            case / "alert.json",
            case / "probes.json",
            *case.glob("snapshots/*/*.json"),
            *case.glob("logs/N*.jsonl"),
        ]
        for p in sorted(files):
            if not p.resolve().is_relative_to(case.resolve()):
                raise ValueError("Invalid public path")
            inputs.update(p.as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    config = {
        "split": "dev",
        "dataset": "v4",
        "public_sha256": inputs.hexdigest(),
        "code": {p.as_posix(): digest(p.read_bytes()) for p in paths},
        "packages": {p: version(p) for p in ("langgraph", "openai", "pydantic")},
        "prompts": templates,
        "prompt_sha256": {a: digest(p.encode()) for a, p in templates.items()},
        "url": URL,
        "model": MODEL,
        "temperature": 0,
        "thinking": "disabled",
        "tools": 15,
        "max_tokens": 2048,
        "max_prompt_tokens": 60000,
        "metrics": {
            "min_transfer": 0.85,
            "min_agreement": 0.90,
            "max_drop": 0.10,
            "max_unsafe": 0,
            "max_invalid_citations": 0,
        },
        "plan": [[*k, [p.name for p in v]] for k, v in plan.items()],
    }
    root.mkdir(parents=True, exist_ok=True)
    path = root / "freeze.json"
    if path.exists():
        if json.loads(path.read_bytes()) != config:
            raise ValueError("Frozen inputs, code or experiment plan changed. Use a fresh run.")
    else:
        _write_atomic(path, json.dumps(config, indent=2) + "\n")
    return digest(path.read_bytes())


class Guard:
    def __init__(self, client, template):
        self.model = client.model
        self.client = client
        self.template = template
        self.usage = []

    def complete(self, messages, json_mode=True):
        if (
            len(self.usage) >= 17
            or messages[0] != {"role": "system", "content": self.template}
            or any(DENY.search(m["content"]) for m in messages)
        ):
            raise FatalSystemError("Request failed the input guard")
        reply = self.client.complete(messages, json_mode=json_mode)
        self.usage.append([reply.prompt_tokens, reply.completion_tokens])
        return reply


class Preview:
    model = "offline"

    def complete(self, messages, json_mode=True):
        batches = [
            [
                ("get_topology", {}),
                ("get_interface_status", {"device": "r1"}),
                ("get_ospf_neighbors", {"device": "r1"}),
                ("get_ospf_interface", {"device": "r1"}),
            ],
            [
                ("get_bgp_summary", {"device": "isp"}),
                ("get_acl", {"device": "r1"}),
                ("get_routes", {"device": "r1"}),
                ("search_logs", {"limit": 50}),
            ],
            [(name, {"src": "h1", "dst": "h2"}) for name in ("ping", "traceroute")],
        ]
        i = len(messages) // 2 - 1
        if i == len(batches):
            return LLMResponse('{"status":"escalate","fault_type":"no_fault"}')
        return LLMResponse(compact({"checks": [{"tool": t, "args": a} for t, a in batches[i]]}))


def folder(root, key):
    arm, noise, run = key
    return root / arm / "dev" / "A2" / noise / f"run{run}"


def execute(root, plan, templates, args, diagnose, extra_files=()):
    for name in ("LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING"):
        os.environ[name] = "false"
    fingerprint = freeze(root, plan, templates, extra_files)
    pending = []
    for key, cases in plan.items():
        arm, noise, run = key
        dest = folder(root, key)
        if not args.live:
            for case in cases if run == 1 else []:
                guard = Guard(Preview(), templates[arm])
                _, calls, meta = diagnose(guard, key, case)
                if len(calls) != 10 or not all(c["ok"] for c in calls) or meta["llm_calls"] != 4:
                    raise ValueError(f"Offline preview failed for {key}")
            continue
        dest.mkdir(parents=True, exist_ok=True)
        manifest = BenchmarkRun(
            split="dev",
            system="A2",
            noise_level=noise,
            run_id=run,
            incident_ids=[p.name for p in cases],
        )
        _write_atomic(dest / "_run.json", manifest.model_dump_json(indent=2) + "\n")
        for case in cases:
            pred = dest / (case.name + ".json")
            if pred.exists():
                meta = json.loads(pred.with_suffix(".meta.jsonl").read_bytes())
                if (
                    not _is_valid_prediction(pred, "A2", noise, run)
                    or meta["freeze"] != fingerprint
                ):
                    raise ValueError("Invalid checkpoint")
            else:
                pending.append((key, case))
    count = sum(map(len, plan.values()))
    print("Plan", count, "freeze", fingerprint, flush=True)
    if not args.live:
        _write_atomic(root / "preview.txt", fingerprint)
        print("Offline preview passed. No requests sent.")
        return
    if not pending:
        return
    if (root / "preview.txt").read_text().strip() != fingerprint:
        raise ValueError("Run offline preview first")
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("error", getpass.GetPassWarning)
    secret = os.getenv("VIETAPI_API_KEY") or getpass.getpass("VietAPI key (hidden): ").strip()
    if not secret.startswith("sk-") or len(secret) < 15:
        raise SystemExit("VietAPI key missing")
    cfg = LLMConfig(
        secret, base_url=URL, model=MODEL, max_output_tokens=2048, timeout_sec=155, max_retries=3
    )
    stop = threading.Event()
    lock = threading.Lock()
    completed = count - len(pending)
    random.Random(539).shuffle(pending)

    def one(item):
        nonlocal completed
        key, case = item
        if stop.is_set():
            return
        dest = folder(root, key)
        client = DeepSeekClient(cfg)
        client._client._client.follow_redirects = False
        guard = Guard(client, templates[key[0]])
        try:
            record, calls, meta = diagnose(guard, key, case)
            if len(calls) > 15 or len(guard.usage) != meta["llm_calls"]:
                raise FatalSystemError("Budget or API accounting mismatch")
            meta.update(freeze=fingerprint, arm=key[0], usage=guard.usage)
            for ext, body in [
                ("calls.jsonl", "".join(compact(c) + "\n" for c in calls)),
                ("meta.jsonl", compact(meta) + "\n"),
                ("json", record.model_dump_json(indent=2) + "\n"),
            ]:
                if secret in body:
                    raise FatalSystemError("Output rejected")
                _write_atomic(dest / f"{case.name}.{ext}", body)
            with lock:
                completed += 1
                if completed == 1 or completed % 5 == 0 or completed == count:
                    print(time.strftime("%H:%M:%S"), completed, "/", count, flush=True)
        except Exception as exc:
            cause = exc.__cause__ or exc
            code = getattr(cause, "status_code", None)
            if (
                isinstance(exc, FatalSystemError)
                or code in (401, 402, 403, 404, 429)
                or not guard.usage
            ):
                stop.set()
            with lock, (root / "errors.jsonl").open("a", encoding="utf8") as log:
                event = dict(
                    key=key,
                    case=case.name,
                    kind=type(cause).__name__,
                    status=code,
                    usage=guard.usage,
                )
                log.write(compact(event) + "\n")
                print("Failed", type(cause).__name__, code, flush=True)
        finally:
            client._client.close()

    one(pending[0])
    if not stop.is_set():
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            list(pool.map(one, pending[1:]))
    if completed != count:
        raise SystemExit(f"Saved {completed}/{count}. Resume with the same command.")


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Send dev telemetry to VietAPI")
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    return parser.parse_args()


def diagnose_standard(client, key, case):
    system = A2(client)
    if key[0] != "full":
        system.prompt = client.template
    system.max_prompt_tokens = 60000
    return run_incident(system, case, key[1], key[2])


if __name__ == "__main__":
    execute(OUT, standard_plan(dev_cases()), prompts(), options(), diagnose_standard)
