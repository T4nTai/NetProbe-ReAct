import { useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleAlert,
  Clock3,
  History,
  ListChecks,
  LoaderCircle,
  Pause,
  Play,
  ScanLine,
  SkipForward,
  Square,
  Waypoints,
} from "lucide-react";
import { Network } from "./Network";
import {
  scenarios,
  upper,
  type Config,
  type Frame,
  type Result,
} from "./model";
import {
  devices,
  traceLinks,
  type Investigation,
  type Call,
} from "./useInvestigation";
import "./diagnosis.css";

export function outcome(r: Result) {
  const d = r.record.prediction;
  return d.status === "escalate"
    ? "Cần chuyển tiếp"
    : scenarios[d.fault_type]?.[0] || d.fault_type;
}
const fmt = (n: number) => n.toLocaleString("vi-VN");
function source(r: Result) {
  if (r.source === "snapshot") return "Live Snapshot";
  if (r.source === "direct") return "Live Direct";
  return r.source === "api"
    ? "Chạy mới"
    : r.source === "playback"
      ? "Phát lại #" + r.record.run_id
      : "Cục bộ";
}
function args(call: Call) {
  return Object.entries(call.args)
    .map(([k, v]) =>
      ["device", "src", "dst"].includes(k) ? String(v) : k + "=" + String(v),
    )
    .join(", ");
}
function observation(f: Frame, id: string) {
  const [type, device] = id.split(":");
  if (f.observations?.[id]) return f.observations[id];
  if (type === "log") return f.logs.find((r) => r.evidence_id === id);
  if (id.endsWith(":summary")) {
    if (type === "bgp") return f.devices[device]?.bgp;
    if (type === "ospf_nbr") return f.devices[device]?.neighbors;
  }
  function find(data: unknown): unknown {
    if (!data || typeof data !== "object") return;
    if ("evidence_id" in data && data.evidence_id === id) return data;
    for (const sub of Object.values(data)) {
      const hit = find(sub);
      if (hit) return hit;
    }
  }
  return find(f.devices[type === "probe" ? id.split(":")[2] : device]);
}
function Evidence({
  id,
  f,
  c,
  inspect,
  children,
}: {
  id: string;
  f: Frame;
  c: Config;
  inspect: (n: string) => void;
  children?: string;
}) {
  const [expanded, show] = useState(false);
  const [type, node, src] = id.split(":");
  const device = type === "probe" ? src : node;
  const data = expanded && (type === "topo" ? c.links : observation(f, id));
  return (
    <article className="evidence">
      <button aria-expanded={expanded} onClick={() => show(!expanded)}>
        <ChevronRight />
        <code>{id}</code>
      </button>
      {children && <p>{children}</p>}
      {expanded && (
        <div>
          {!!data && <pre>{JSON.stringify(data, null, 2)}</pre>}
          {c.nodes[device] && (
            <button className="textbtn" onClick={() => inspect(device)}>
              Xem {upper(device)} trên sơ đồ hiện tại <ArrowUpRight />
            </button>
          )}
        </div>
      )}
    </article>
  );
}
function Details({
  result: r,
  c,
  f,
  inspect,
}: {
  result: Result;
  c: Config;
  f: Frame;
  inspect: (n: string) => void;
}) {
  const d = r.record.prediction;
  return (
    <div className="diag-body">
      <section>
        <h4>
          {r.record.system} · {d.status} · {source(r)}
        </h4>
        <h2>{outcome(r)}</h2>
        {d.status === "escalate" && (
          <p>
            Chưa đủ căn cứ để tự kết luận.{" "}
            {r.stop === "invalid_reply"
              ? "Phản hồi không đạt yêu cầu định dạng hoặc trích dẫn."
              : ""}
          </p>
        )}
        {d.candidates.map((n, i) => (
          <button className="candidate" key={i} onClick={() => inspect(n.node)}>
            <b>
              {upper(n.node)} · {Math.round(100 * n.confidence)}%{" "}
              <ArrowUpRight />
            </b>{" "}
            {n.reason}
          </button>
        ))}
        {d.candidates.length > 0 && (
          <small>Độ tin cậy do hệ thống chẩn đoán cung cấp.</small>
        )}
        {d.ruled_out.length > 0 && <h4>Giả thuyết đã loại trừ</h4>}
        {d.ruled_out.map((h, i) => (
          <details key={i}>
            <summary>{h.hypothesis}</summary>
            <p>{h.reason}</p>
            {h.evidence_ids.map((id, j) => (
              <Evidence key={j} id={id} f={f} c={c} inspect={inspect} />
            ))}
          </details>
        ))}
        {d.recommended_actions.length > 0 && (
          <>
            <h4>Khuyến nghị · chỉ xem</h4>
            {d.recommended_actions.map((a, i) => (
              <article key={i}>
                <b>
                  {upper(a.target_node)} · {a.risk_level}{" "}
                  {a.requires_approval ? "· Cần phê duyệt" : ""}
                </b>
                <p>{a.action}</p>
              </article>
            ))}
          </>
        )}
      </section>
      <section>
        <h4>
          <ListChecks /> Bằng chứng ({d.evidence.length})
        </h4>
        {d.evidence.map((e, i) => (
          <Evidence key={i} id={e.evidence_id} f={f} c={c} inspect={inspect}>
            {e.summary}
          </Evidence>
        ))}
        {!d.evidence.length && <p>Chưa có bằng chứng được trích dẫn.</p>}
      </section>
    </div>
  );
}

function Comparison({ s }: { s: Investigation }) {
  const list = ["H0", "E2", "A2"].map((k) => s.results[k]).filter(Boolean);
  if (!list.length) return null;
  return (
    <section className="card compare">
      <div className="bar">
        <h3>
          <ListChecks /> Kết quả cùng incident
        </h3>
        <small>Chọn hệ thống để xem chi tiết</small>
      </div>
      <div className="scroll-table">
        <table>
          <thead>
            <tr>
              {[
                "Hệ thống",
                "Nguồn",
                "Thiết bị",
                "Chẩn đoán",
                "Tool",
                "Thời gian",
                "Token",
              ].map((k) => (
                <th key={k}>{k}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {list.map((r) => {
              const { system, prediction: d, runtime_metrics: m } = r.record;
              return (
                <tr
                  key={system}
                  className={r === s.result ? "chosen" : ""}
                  onClick={() => {
                    if (!s.busy) s.choose(system);
                  }}
                >
                  <td>
                    <button className="textbtn" disabled={!!s.busy}>
                      {system}
                      <ChevronRight />
                    </button>
                  </td>
                  <td>{source(r)}</td>
                  <td>
                    {d.status === "diagnosed"
                      ? upper(d.candidates[0].node)
                      : "—"}
                  </td>
                  <td>{outcome(r)}</td>
                  <td>{m.tool_calls}/15</td>
                  <td>
                    {m.latency_sec >= 1
                      ? m.latency_sec.toFixed(1) + " s"
                      : (m.latency_sec * 1000).toFixed(1) + " ms"}
                  </td>
                  <td>{fmt(m.total_tokens)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Timeline({
  s,
  c,
  f,
  inspect,
}: {
  s: Investigation;
  c: Config;
  f: Frame;
  inspect: (n: string) => void;
}) {
  const m = s.result?.record.runtime_metrics;
  const running = s.busy === "A2",
    playing = s.busy === "playback";
  const input = m?.prompt_tokens ?? (running ? s.usage.inputs : 0);
  const output = m?.completion_tokens ?? (running ? s.usage.outputs : 0);
  const api = s.result?.llmCalls ?? (running ? s.usage.llmCalls : 0);
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (list.current && s.busy)
      list.current.scrollTop = list.current.scrollHeight;
  }, [s.history.length, s.busy]);
  const current = s.result;
  const selected = s.history.find((call) => call === s.focus);
  return (
    <section className="card investigation">
      <div className="bar">
        <h3>
          <Activity /> Lịch sử điều tra
        </h3>
        <span className={"run-badge" + (s.busy ? " pending" : "")}>
          {current
            ? current.record.system + " · " + source(current)
            : playing
              ? "Phát lại"
              : s.busy
                ? "Đang chạy"
                : "Sẵn sàng"}
        </span>
      </div>
      <div className="meter">
        <div>
          <span>Ngân sách tool</span>
          <strong>{s.history.length} / 15</strong>
        </div>
        <progress value={s.history.length} max="15" />
        {running || m || playing ? (
          <div>
            <Clock3 />
            {playing
              ? "Tốc độ " + s.speed + "×"
              : m
                ? m.latency_sec.toFixed(2) + " s"
                : s.elapsed.toFixed(1) + " s"}
            <span>
              {playing
                ? "Không gọi API"
                : api + " phản hồi · " + fmt(input + output) + " token"}
            </span>
          </div>
        ) : null}
        {(running || current?.record.system === "A2") && (
          <small>
            Token đầu vào {fmt(input)} · Đầu ra {fmt(output)}
          </small>
        )}
        {running && (
          <p role="status">
            <LoaderCircle className="animate-spin" />
            {s.phase}
          </p>
        )}
      </div>
      <div className="steps" ref={list}>
        {!s.history.length && !s.busy && (
          <div className="blank-steps">
            <Waypoints />
            <b>Bắt đầu điều tra</b>
            <span>
              Chọn cách chẩn đoán để theo dõi từng phép đo trên sơ đồ.
            </span>
          </div>
        )}
        {s.history.map((call) => (
          <button
            key={call.index}
            className={"call" + (s.focus === call ? " selected" : "")}
            onClick={() => s.highlight(call)}
            title={call.evidence_ids.join(", ")}
          >
            <span>{String(call.index).padStart(2, "0")}</span>
            {call.ok ? (
              <Check className="ok" />
            ) : (
              <CircleAlert className="bad" />
            )}
            <code>
              {call.tool}({args(call)})
            </code>
            <small>{call.latency_ms.toFixed(1)} ms</small>
          </button>
        ))}
      </div>
      {selected && (
        <details className="step-info" key={selected.index}>
          <summary>
            Bước {selected.index} ·{" "}
            {selected.ok
              ? selected.evidence_ids.length + " ID bằng chứng"
              : "Lời gọi thất bại"}
          </summary>
          {selected.evidence_ids.map((id) => (
            <Evidence key={id} id={id} c={c} f={f} inspect={inspect} />
          ))}
        </details>
      )}
    </section>
  );
}

export function Diagnosis({
  study: s,
  c,
  f,
  version,
  live,
  unstable,
  inspect,
  wire,
}: {
  study: Investigation;
  c: Config;
  f: Frame;
  version: string;
  live: boolean;
  unstable: boolean;
  inspect: (n: string) => void;
  wire: (n: number) => void;
}) {
  const runs = f.runs || [],
    run = runs.includes(s.runId) ? s.runId : runs[0];
  useEffect(() => {
    if (run && run !== s.runId) s.setRun(run);
  }, [run, s.runId]);
  const preview = live && c.a2.model === "offline-test";
  const enabled = (live || version === "v4") && c.a2.configured;
  const playing = s.busy === "playback";
  const active = devices(s.focus);
  const status =
    !live && version !== "v4"
      ? "Chọn dev v4 để dùng A2"
      : enabled
        ? "A2 sẵn sàng"
        : "A2 chưa sẵn sàng";
  const unavailableHint = "Quản trị viên cần bật A2 trên máy chủ.";
  return (
    <div className="lab-diagnosis">
      {live ? (
        <div className="card diag-controls">
          <div className="systems">
            <button
              className="primary"
              disabled={!enabled || !!s.busy || unstable}
              onClick={() => s.run("snapshot")}
            >
              <ScanLine />
              Live Snapshot
            </button>
            <button
              className="boxbtn"
              disabled={!enabled || !!s.busy || unstable}
              onClick={() => s.run("direct")}
            >
              <Activity />
              Live Direct
            </button>
            {s.busy && (
              <button className="boxbtn" onClick={s.cancel}>
                <Square />
                Dừng
              </button>
            )}
          </div>
          <div className="provider">
            <b>{preview ? "Kiểm thử · Phản hồi mô phỏng" : status}</b>
            <small>
              {preview
                ? "Đo trên lab thật · Không gọi API"
                : enabled
                  ? "A2 gửi dữ liệu đo của lab đến mô hình bên ngoài"
                  : unavailableHint}
            </small>
          </div>
          <small>
            {unstable
              ? "Đang chờ lab ổn định."
              : "Snapshot lưu tạm phép đo để phân tích sau khi khôi phục. Direct đo từng bước và dừng nếu lab thay đổi."}
          </small>
        </div>
      ) : (
        <div className="card diag-controls">
          <div className="systems">
            {["H0", "E2"].map((k) => (
              <button
                key={k}
                className="boxbtn"
                disabled={!!s.busy}
                onClick={() => s.run(k)}
              >
                <Play />
                Chạy {k}
              </button>
            ))}
            <button
              className="primary"
              title={enabled ? "Chẩn đoán incident dev v4 bằng A2" : status}
              disabled={!enabled || !!s.busy}
              onClick={() => s.run("A2")}
            >
              <ScanLine />
              Chạy A2
            </button>
            <div className="provider">
              <b>{status}</b>
              <small>
                {enabled
                  ? "A2 gửi dữ liệu dev v4 đến mô hình bên ngoài"
                  : version === "v4"
                    ? unavailableHint
                    : "H0 và E2 chạy cục bộ"}
              </small>
            </div>
          </div>
          <div className="systems">
            {runs.length > 0 && (
              <>
                <select
                  aria-label="Lượt đã lưu"
                  value={run}
                  disabled={!!s.busy}
                  onChange={(e) => s.setRun(Number(e.target.value))}
                >
                  {runs.map((r) => (
                    <option value={r} key={r}>
                      Lượt {r}
                    </option>
                  ))}
                </select>
                {!playing && (
                  <button
                    className="boxbtn playback"
                    disabled={!!s.busy}
                    onClick={() => s.run("playback")}
                  >
                    <History />
                    Phát lại A2
                  </button>
                )}
                {playing && (
                  <>
                    <button
                      className="boxbtn"
                      onClick={() => s.pause(!s.paused)}
                    >
                      {s.paused ? <Play /> : <Pause />}
                      {s.paused ? "Tiếp tục" : "Tạm dừng"}
                    </button>
                    <select
                      aria-label="Tốc độ phát"
                      value={s.speed}
                      onChange={(e) => s.setSpeed(Number(e.target.value))}
                    >
                      {[0.5, 1, 2, 4].map((v) => (
                        <option value={v} key={v}>
                          {v}×
                        </option>
                      ))}
                    </select>
                    <button
                      className="boxbtn"
                      title="Xem ngay kết quả"
                      disabled={!s.archive}
                      onClick={s.skip}
                    >
                      <SkipForward />
                    </button>
                  </>
                )}
              </>
            )}
            {s.busy ? (
              <button className="boxbtn" onClick={s.cancel}>
                <Square />
                Dừng
              </button>
            ) : (
              <button
                className="boxbtn"
                title="Chạy H0 và E2, dùng A2 đang có hoặc bản phát lại đã chọn"
                disabled={!runs.length && !s.results.A2}
                onClick={() => s.run("compare")}
              >
                <ListChecks />
                So sánh 3 hệ thống
              </button>
            )}
          </div>
        </div>
      )}
      {!live && version === "v4" && !runs.length && (
        <div className="notice">
          Chưa có lịch sử A2 cho incident và mức nhiễu này.
        </div>
      )}
      {s.error && (
        <div className="notice" role="alert">
          <CircleAlert />
          {s.error}
        </div>
      )}
      <div className="workspace investigation-grid">
        <section className="card map">
          <div className="bar">
            <h3>
              <Waypoints /> Sơ đồ điều tra
            </h3>
            {s.cause ? (
              <strong className="bad">Nghi vấn · {upper(s.cause)}</strong>
            ) : (
              <small>{s.visited.length} thiết bị đã kiểm tra</small>
            )}
          </div>
          <Network
            config={c}
            frame={f}
            selected=""
            edge={-1}
            choose={inspect}
            wire={wire}
            visited={s.visited}
            checking={active}
            cause={s.cause}
            traced={traceLinks(c, f, s.focus)}
          />
          <div className="invest-key">
            <span>Đang xem</span>
            <span>Đã kiểm tra</span>
            <span>Nghi vấn hàng đầu</span>
          </div>
        </section>
        <Timeline s={s} c={c} f={f} inspect={inspect} />
      </div>
      {!live && <Comparison s={s} />}
      {s.result && (
        <div className="card diagnosis">
          <Details
            key={s.result.record.system + "-" + s.result.record.run_id}
            result={s.result}
            c={c}
            f={f}
            inspect={inspect}
          />
        </div>
      )}
    </div>
  );
}
