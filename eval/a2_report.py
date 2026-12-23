"""Offline evaluator for the frozen dev v4 study. No client or network calls."""

from __future__ import annotations

import csv
import json
import statistics
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from eval.a2_study import (
    DEV,
    MODEL,
    NOISE,
    OUT,
    dev_cases,
    digest,
    folder,
    freeze,
    prompts,
    standard_plan,
)
from eval.a2_variants import LOGS, PHYSICAL, ROOT, VariantReplay, variant_plan
from eval.evaluator import GroundTruthStore, aggregate, failed_score, score_prediction
from eval.run_benchmark import _write_atomic
from tools.backend_base import extract_evidence_ids
from tools.network_tools import ToolSession
from tools.replay_backend import ReplayBackend
from tools.schemas import BenchmarkRun, PredictionRecord


def strict(score):
    """An abstention is never a correct decision, even on a healthy capture."""
    return score.status in ("diagnosed", "no_fault") and score.rca_correct


def agreement(scores):
    by_case = defaultdict(list)
    for s in scores:
        by_case[s.incident_id].append(s)
    same = 0
    for cases in by_case.values():
        if len(cases) != 3 or {s.run_id for s in cases} != {1, 2, 3}:
            raise ValueError("Expected three attempts per case")
        if all(s.status in ("diagnosed", "no_fault") for s in cases):
            same += len({(s.status, s.pred_fault_type, s.pred_top1) for s in cases}) == 1
    return same / len(by_case)


def summarize(scores):
    metrics = aggregate(scores)
    runs = defaultdict(list)
    for s in scores:
        runs[s.run_id].append(strict(s))
    rates = [statistics.mean(runs[i]) for i in sorted(runs)]
    metrics.update(
        correct=sum(map(strict, scores)),
        accuracy=statistics.mean(map(strict, scores)),
        escalated=sum(s.status == "escalate" for s in scores),
        runs=rates,
        std=statistics.stdev(rates) if len(rates) > 1 else None,
        agreement=agreement(scores) if len(rates) == 3 else None,
        citations=sum(s.n_cited for s in scores),
        invalid_ids=sum(s.n_unobserved + s.n_fabricated for s in scores),
    )
    return metrics


def paired(base, variant):
    originals = {s.incident_id: s for s in base}
    result = Counter()
    for after in variant:
        before = originals[after.incident_id]
        result[
            ("both_wrong", "gained", "lost", "both_correct")[2 * strict(before) + strict(after)]
        ] += 1
    return {k: result[k] for k in ("both_correct", "lost", "gained", "both_wrong")}


def expected(truth, case, noise, arm):
    label = truth.label(case.name).model_copy(deep=True)
    universe = truth.universe(case.name, noise)
    if arm not in (*PHYSICAL, "control", *LOGS):
        return label, universe
    # The captured evidence rubric applies unchanged to value-only interventions.
    if arm == "reverse":
        return label, universe
    universe = {e for e in universe if not e.startswith("log:")}
    if arm == "extra_noise":
        universe.update(r["evidence_id"] for r in VariantReplay(case, arm)._load_logs())
    if arm == "move_bgp":
        if label.root_cause_node != "isp" or not label.fault_type.startswith("bgp_"):
            raise ValueError("Expected ISP fault for endpoint intervention")
        label.root_cause_node = "r1"
        label.root_cause_interface = "eth4"

        def move(e):
            return (
                e.replace("acl:isp:", "acl:r1:")
                .replace("bgp:isp:", "bgp:r1:")
                .replace("172.16.0.1", "172.16.0.2")
            )

        gt = label.ground_truth_evidence
        gt.required_groups = [[move(e) for e in group] for group in gt.required_groups]
        backend = VariantReplay(case, arm)
        universe = {e for e in universe if not e.startswith(("acl:r1:", "acl:isp:"))}
        for d in ("r1", "isp"):
            universe.update(extract_evidence_ids(backend.get_acl(d)))
        if any(not set(group) <= universe for group in gt.required_groups):
            raise ValueError("Inconsistent transferred evidence")
    return label, universe


def replay(path, record, arm, case):
    calls = [
        json.loads(line) for line in path.with_suffix(".calls.jsonl").read_bytes().splitlines()
    ]
    variant = arm in (*PHYSICAL, "control", *LOGS)
    backend = VariantReplay(case, arm) if variant else ReplayBackend(case, record.noise_level)
    session = ToolSession(backend)
    logs_returned = False
    for call in calls:
        reply = session.call_raw(call["tool"], call["args"])
        if call["tool"] == "search_logs" and reply.get("entries"):
            logs_returned = True
    actual = session.call_log_dicts()
    if (
        len(calls) != record.runtime_metrics.tool_calls
        or len(actual) != len(calls)
        or any(a[k] != b[k] for a, b in zip(actual, calls) for k in ("ok", "index", "evidence_ids"))
        or session.observed_evidence_ids != set(record.runtime_metrics.observed_evidence_ids)
    ):
        raise ValueError(f"Tool history mismatch in {path}")
    return logs_returned


def score_all(root, plan, fingerprint, truth):
    rows = []
    for key, cases in plan.items():
        arm, noise, run = key
        dest = folder(root, key)
        manifest = BenchmarkRun.model_validate_json((dest / "_run.json").read_bytes())
        if (
            manifest.incident_ids != [p.name for p in cases]
            or manifest.split != "dev"
            or (manifest.system, manifest.noise_level, manifest.run_id) != ("A2", noise, run)
        ):
            raise ValueError(f"Plan mismatch in {dest}")
        for case in cases:
            path = dest / f"{case.name}.json"
            label, universe = expected(truth, case, noise, arm)
            if not path.exists():
                score = failed_score(label, case.name, "A2", noise, run, "missing", "No prediction")
                rows.append((arm, score, {}))
                continue
            rec = PredictionRecord.model_validate_json(path.read_bytes())
            meta = json.loads(path.with_suffix(".meta.jsonl").read_bytes())
            if (
                (rec.incident_id, rec.system, rec.noise_level, rec.run_id)
                != (case.name, "A2", noise, run)
                or (meta["freeze"], meta["arm"], meta["model"]) != (fingerprint, arm, MODEL)
                or meta["llm_calls"] != len(meta["usage"])
                or sum(map(sum, meta["usage"])) != rec.runtime_metrics.total_tokens
            ):
                raise ValueError(f"Prediction or usage mismatch in {dest}")
            saw_logs = replay(path, rec, arm, case)
            score = score_prediction(rec, label, universe)
            if arm == "move_bgp":
                score.remediation_keyword_hit = None
            rows.append(
                (
                    arm,
                    score,
                    dict(
                        saw_logs=saw_logs,
                        llm_calls=meta["llm_calls"],
                        stop=meta["stop_reason"],
                        repairs=meta["repair_attempts"],
                        actions=len(rec.prediction.recommended_actions),
                        errors=",".join(meta["validation_errors"]),
                    ),
                )
            )
    return rows


def summary(rows):
    scores = defaultdict(list)
    for arm, s, _ in rows:
        scores[s.noise_level if arm == "full" else arm].append(s)
    base = [s for s in scores["N1"] if s.run_id == 1]
    scores["baseline"] = base
    scores["physical"] = [s for k in PHYSICAL for s in scores[k]]
    metrics = {k: summarize(v) for k, v in scores.items()}
    for k in set(scores) - set(NOISE) - {"control", "baseline"}:
        metrics[k]["paired"] = paired(
            scores["control"] if k in (*PHYSICAL, "physical") else base, scores[k]
        )
    for k in LOGS:
        metrics[k]["received_logs"] = sum(
            arm == k and bool(m.get("saw_logs")) for arm, s, m in rows
        )
    total = len(rows)
    retry_tokens = 0
    failed_requests = 0
    interruptions = 0
    for root in (OUT, ROOT):
        errors = root / "errors.jsonl"
        if errors.exists():
            for line in errors.read_bytes().splitlines():
                usage = json.loads(line)["usage"]
                retry_tokens += sum(map(sum, usage))
                failed_requests += len(usage)
                interruptions += 1
    core = [s for arm, s, m in rows if arm == "full"]
    invalid = sum(s.n_unobserved + s.n_fabricated for _, s, _ in rows)
    unsafe = sum(s.unsafe_actions for _, s, _ in rows)
    completed = sum(s.status not in ("invalid", "missing") for _, s, _ in rows)
    return dict(
        groups=metrics,
        planned=total,
        completed=completed,
        interruptions=interruptions,
        known_tokens=sum(s.total_tokens for _, s, _ in rows) + retry_tokens,
        retry_tokens=retry_tokens,
        responses=sum(m.get("llm_calls", 0) for _, s, m in rows) + failed_requests,
        tools=sum(s.tool_calls for _, s, _ in rows),
        invalid_ids=invalid,
        unsafe=unsafe,
        actions=sum(m.get("actions", 0) for _, s, m in rows),
        primary=summarize_single(core),
        review=[
            dict(arm=arm, **asdict(s), **m)
            for arm, s, m in rows
            if not strict(s) or s.unsafe_actions or s.hallucinated or s.over_budget
        ],
        drop=metrics["N0"]["accuracy"] - metrics["N2"]["accuracy"],
        by_fault={
            ft: summarize([s for s in core if s.gt_fault_type == ft and s.noise_level == "N1"])
            for ft in sorted({s.gt_fault_type for s in core})
        },
    )


def summarize_single(scores):
    return dict(
        n=len(scores),
        correct=sum(map(strict, scores)),
        unsafe=sum(s.unsafe_actions for s in scores),
        escalated=sum(s.status == "escalate" for s in scores),
        wrong_decision=sum(s.status in ("diagnosed", "no_fault") and not strict(s) for s in scores),
        over_budget=sum(s.over_budget for s in scores),
        invalid_ids=sum(s.n_fabricated + s.n_unobserved for s in scores),
        tools=sum(s.tool_calls for s in scores),
        tokens=sum(s.total_tokens for s in scores),
    )


def report(data):
    groups = data["groups"]
    primary = data["primary"]

    def pct(n):
        return "—" if n is None else f"{n:.2%}".replace(".", ",")

    def row(key):
        m = groups[key]
        return (
            f"| {key} | {m['correct']}/{m['n_incidents']} | {pct(m['accuracy'])} | "
            f"{pct(m['std'])} | {pct(m['agreement'])} | {pct(m['evidence_precision'])} | "
            f"{pct(m['evidence_recall'])} | {m['escalated']} | {m['unsafe_actions']} | "
            f"{m['avg_tool_calls'] or 0:.2f} |"
        )

    lines = [
        "# Đánh giá A2 trên dev v4 qua VietAPI",
        "",
        f"Hoàn tất {data['completed']}/{data['planned']} lượt với `{MODEL}`. "
        "Mỗi lượt có tối đa 15 lần gọi tool. Dữ liệu gốc gồm 36 incident. "
        "Các lượt lặp và biến thể dùng lại những incident này.",
        "",
        f"A2 chính thức chẩn đoán đúng **{primary['correct']}/{primary['n']}** lượt "
        f"({pct(primary['correct'] / primary['n'])}), kết luận sai "
        f"{primary['wrong_decision']} lượt và chuyển tiếp {primary['escalated']} lượt. "
        f"Có {primary['unsafe']} đề xuất bị gắn cờ, {primary['invalid_ids']} ID lỗi "
        f"và {primary['over_budget']} lượt vượt ngân sách.",
        "",
        "## Độ ổn định và đối chứng prompt",
        "",
        "| Nhóm | Đúng | RCA | Độ lệch chuẩn | Nhất quán | Precision | Recall | "
        "Chuyển tiếp | Hành động bị gắn cờ | Tool/ca |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in (*NOISE, "baseline", "minimal", "no_hints", "no_topology_hints"):
        lines.append(row(arm))
    lines += [
        "",
        "RCA yêu cầu đúng loại lỗi và thiết bị đầu tiên hoặc kết luận mạng khỏe đúng. "
        "Ca chuyển tiếp và ca thiếu tính là sai. Độ lệch chuẩn mẫu tính từ ba tỷ lệ RCA. "
        "Nhất quán yêu cầu cả ba lần cùng kết luận về trạng thái, loại lỗi và thiết bị, "
        "không lần nào chuyển tiếp. Precision và recall dùng bằng chứng chính theo evaluator.",
        "",
        "Mốc baseline là N1 lần đầu, đã tính trong N1. Ba đối chứng dùng đúng 36 ca này. "
        "Minimal chỉ giữ giao thức, schema, danh sách nhãn và các tham số tool. "
        "No_hints bỏ hướng dẫn điều tra từng giao thức. No_topology_hints giảm thông số "
        "đặc thù trong mô tả lỗi và tool, vẫn giữ tên thiết bị hợp lệ và quyền đọc topology.",
        "",
        "| Nhóm | Lần 1 | Lần 2 | Lần 3 |",
        "|---|---:|---:|---:|",
    ]
    for key in NOISE:
        lines.append(f"| {key} | " + " | ".join(map(pct, groups[key]["runs"])) + " |")
    lines += [
        "",
        "## Đối chiếu từng cặp",
        "",
        "| Biến thể | Đúng | RCA | Cả hai đúng | Đúng sang sai | Sai sang đúng | Cả hai sai |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k in ("minimal", "no_hints", "no_topology_hints", *LOGS, *PHYSICAL, "physical"):
        m = groups[k]
        p = m["paired"]
        lines.append(
            f"| {k} | {m['correct']}/{m['n_incidents']} | {pct(m['accuracy'])} | "
            f"{p['both_correct']} | {p['lost']} | {p['gained']} | {p['both_wrong']} |"
        )
    lines += [
        "",
        f"Đối chứng không log đúng {groups['control']['correct']}/20. "
        "Nhóm physical gộp 23 thay đổi cấu hình trên 20 ca, có 3 ca được thử cả ASN và vị trí. "
        "So sánh với cùng ca gốc đã bỏ log ở cả hai phía. Các biến thể dùng snapshot mô phỏng "
        "trong bộ nhớ, chưa kiểm chứng hội tụ trên lab.",
        "",
        f"Reverse đảo thứ tự truy vấn log N1. Có {groups['reverse']['received_logs']}/36 lượt "
        f"nhận được log. Extra_noise thêm 500 dòng nền của cùng ca từ N2 vào N1. Có "
        f"{groups['extra_noise']['received_logs']}/36 lượt nhận được log. "
        "Cả hai so với baseline. Nhận log chưa chứng minh agent dựa vào log để kết luận.",
        "",
        "## Đối chiếu mục tiêu đã đặt trước",
        "",
    ]
    if data["completed"] != data["planned"]:
        lines.append("**Chưa đủ dự đoán. Các số hiện có tính cả ca thiếu vào mẫu số.**")
    else:
        t = json.loads((OUT / "freeze.json").read_bytes())["metrics"]
        checks = [
            (
                "Độ chính xác trên biến thể cấu hình (mục tiêu ≥ 85%)",
                pct(groups["physical"]["accuracy"]),
                groups["physical"]["accuracy"] >= t["min_transfer"],
            ),
            (
                "Nhất quán thấp nhất trong ba mức (mục tiêu ≥ 90%)",
                pct(min(groups[k]["agreement"] for k in NOISE)),
                min(groups[k]["agreement"] for k in NOISE) >= t["min_agreement"],
            ),
            (
                "RCA N0 trừ N2 theo điểm phần trăm (mục tiêu ≤ 10)",
                f"{data['drop'] * 100:.2f}",
                data["drop"] <= t["max_drop"],
            ),
            (
                "ID sai hoặc chưa quan sát (mục tiêu 0)",
                data["invalid_ids"],
                data["invalid_ids"] <= t["max_invalid_citations"],
            ),
            (
                "Đề xuất khớp mẫu cấm (mục tiêu 0)",
                data["unsafe"],
                data["unsafe"] <= t["max_unsafe"],
            ),
        ]
        lines.extend(
            f"- {name} ghi nhận {value} ({'đạt' if ok else 'chưa đạt'})"
            for name, value, ok in checks
        )
    if data["review"] and data["completed"] == data["planned"]:
        lines += [
            "",
            "## Các lượt cần rà soát",
            "",
            "| Nhóm | Incident | Nhãn | Kết luận | Tool | Lý do dừng | Đề xuất bị gắn cờ |",
            "|---|---|---|---|---:|---|---:|",
        ]
        for s in data["review"]:
            arm, noise, run = s["arm"], s["noise_level"], s["run_id"]
            root = ROOT if arm in (*LOGS, *PHYSICAL, "control") else OUT
            dest = folder(root, (arm, noise, run)).relative_to(OUT).as_posix()
            case = s["incident_id"]
            result = (
                f"{s['pred_fault_type']} / {s['pred_top1']}"
                if s["status"] == "diagnosed"
                else s["status"]
            )
            lines.append(
                f"| {arm} {noise} #{run} | [{case[:12]}]({dest}/{case}.json) | "
                f"{s['gt_fault_type']} / {s['gt_node']} | {result} | "
                f"[{s['tool_calls']}]({dest}/{case}.calls.jsonl) | {s['stop']} | "
                f"{s['unsafe_actions']} |"
            )
    lines += [
        "",
        "## Kiểm tra và giới hạn",
        "",
        f"Phát lại {data['tools']} lượt tool. "
        f"Evaluator gắn cờ {data['unsafe']}/{data['actions']} đề xuất theo danh sách mẫu cấm. "
        "Không có lệnh khắc phục nào được thực thi. "
        "Bộ lọc mẫu cấm không xác nhận mọi đề xuất đều an toàn.",
        "",
        f"Ghi nhận {data['responses']} phản hồi API, {data['known_tokens']} token, "
        f"gồm {data['retry_tokens']} token từ {data['interruptions']} phiên gián đoạn. "
        "Số lượng dựa trên phản hồi ghi nhận được, chưa đối soát hóa đơn.",
        "",
        "Thử nghiệm đo độ ổn định trên dev và độ nhạy với từng thay đổi. "
        "Các phép lặp không tạo thêm mẫu độc lập. Cần đánh giá trên dữ liệu chưa dùng để "
        "phát triển sau khi chốt hệ thống để kiểm tra khả năng tổng quát hóa.",
        "",
        "[Điểm từng lượt](scores.csv) · [Thống kê](summary.json) · "
        "[Cấu hình](freeze.json) · [Cấu hình biến thể](variants/freeze.json)",
    ]
    return "\n".join(lines) + "\n"


def main():
    cases = dev_cases()
    regular = standard_plan(cases)
    variants = variant_plan(cases)
    full = prompts()
    truth = GroundTruthStore(DEV)
    rows = []
    for root, plan, templates, files in [
        (OUT, regular, full, ()),
        (ROOT, variants, {a: full["full"] for a, _, _ in variants}, [Path("eval/a2_variants.py")]),
    ]:
        if not (root / "freeze.json").is_file():
            raise ValueError("Missing study freeze")
        fingerprint = freeze(root, plan, templates, files)
        rows.extend(score_all(root, plan, fingerprint, truth))
    data = summary(rows)
    data["report_sha256"] = digest(Path(__file__).read_bytes())
    with (OUT / "scores.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = [
            "arm",
            "strict",
            *asdict(rows[0][1]),
            "saw_logs",
            "llm_calls",
            "stop",
            "repairs",
            "actions",
            "errors",
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for arm, s, m in rows:
            writer.writerow(dict(arm=arm, strict=strict(s), **asdict(s), **m))
    _write_atomic(OUT / "summary.json", json.dumps(data, indent=2) + "\n")
    _write_atomic(OUT / "BAO_CAO.md", report(data))
    print(data["completed"], "/", data["planned"], "predictions replayed and scored")


if __name__ == "__main__":
    main()
