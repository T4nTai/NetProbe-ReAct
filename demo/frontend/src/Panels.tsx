import { useMemo, useState, useEffect, type ReactNode } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  ListFilter,
  Activity,
  ArrowLeftRight,
  Search,
  Pause,
  Play,
  X,
  CheckCheck,
  Cpu,
  ShieldCheck,
  ScrollText,
  Route,
  Cable,
  Terminal,
  Network as NetworkIcon,
} from "lucide-react";
import {
  addr,
  clock,
  kind,
  deviceState,
  portAt,
  portState,
  linkState,
  ip,
  roles,
  titles,
  upper,
  short,
  peer,
  scenarios,
  type Config,
  type Frame,
  type Row,
  type Result,
  type Health,
  type Mode,
} from "./model";
import { DeviceArt } from "./Network";

export function Badge({
  state,
  children,
}: {
  state: Health;
  children?: ReactNode;
}) {
  return (
    <span className={"badge " + state}>
      <i />
      {children || titles[state]}
    </span>
  );
}
type InspectProps = {
  c: Config;
  f: Frame;
  id: string;
  edge: number;
  choose: (n: string) => void;
  wire: (n: number) => void;
  logs: (n: string) => void;
  tab: string;
  setTab: (s: string) => void;
};
function Data({ k, v }: { k: string; v: ReactNode }) {
  return (
    <div className="kv">
      <span>{k}</span>
      <strong>{v}</strong>
    </div>
  );
}

export function Inspect({
  c,
  f,
  id,
  edge,
  choose,
  wire,
  logs,
  tab,
  setTab,
}: InspectProps) {
  const d = f.devices[id],
    design = c.nodes[id],
    l = c.links[edge];
  if (l) {
    return (
      <aside className="card inspector">
        <div className="inspect-title">
          <button onClick={() => choose(l.a.split(":")[0])}>
            <ChevronLeft /> Thiết bị
          </button>
          <Badge state={linkState(l, f)} />
        </div>
        <div className="detail scroll">
          <h3>
            <Cable /> Chi tiết liên kết
          </h3>
          <Data k="Mạng con" v={l.subnet} />
          <Data k="MTU chuẩn" v={l.mtu} />
          {[l.a, l.b].map((end) => {
            const node = end.split(":")[0],
              p = portAt(f, end);
            return (
              <section className="end" key={end}>
                <button
                  className="flex items-center gap-2"
                  onClick={() => choose(node)}
                >
                  {short(end)} <ArrowUpRight />
                </button>
                <Data
                  k="Trạng thái"
                  v={
                    <Badge state={portState(p)}>{p?.operstate || "N/A"}</Badge>
                  }
                />
                <Data k="IP thiết kế" v={ip(l, node)} />
                <Data k="MTU" v={p?.mtu || "—"} />
                {p?.ospf && (
                  <>
                    <Data k="OSPF cost" v={p.ospf.cost} />
                    <Data
                      k="Hello / Dead"
                      v={
                        (p.ospf.hello_interval_ms || 0) / 1000 +
                        " / " +
                        (p.ospf.dead_interval_ms || 0) / 1000 +
                        " s"
                      }
                    />
                  </>
                )}
                {p?.rx_packets !== undefined && (
                  <>
                    <Data
                      k="Gói RX / TX"
                      v={p.rx_packets + " / " + p.tx_packets}
                    />
                    <Data
                      k="Lỗi RX / TX"
                      v={p.rx_errors + " / " + p.tx_errors}
                    />
                  </>
                )}
              </section>
            );
          })}
        </div>
      </aside>
    );
  }
  const tabs = [
    "Tổng quan",
    ...(d.neighbors || d.bgp ? ["Định tuyến"] : []),
    ...(d.acl ? ["ACL"] : []),
    ...(d.probes ? ["Ping & Traceroute"] : []),
  ];
  const view = tabs.includes(tab) ? tab : tabs[0];
  return (
    <aside className="card inspector">
      <div className="inspect-title">
        <h3>
          <Cpu /> Chi tiết thiết bị
        </h3>
        <select
          aria-label="Thiết bị"
          value={id}
          onChange={(e) => choose(e.target.value)}
        >
          {Object.keys(c.nodes).map((n) => (
            <option key={n} value={n}>
              {upper(n)}
            </option>
          ))}
        </select>
      </div>
      <div className="device-title">
        <DeviceArt id={id} />
        <div>
          <h2>{upper(id)}</h2>
          <p>{roles[kind(id)]}</p>
        </div>
        <Badge state={deviceState(c, f, id)} />
      </div>
      <div className="tabs">
        {tabs.map((t) => (
          <button
            className={t === view ? "chosen" : ""}
            key={t}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </div>
      <div className="detail scroll" key={id + view}>
        {d.unavailable ? (
          <p>Không có telemetry cho thiết bị này.</p>
        ) : view === "Tổng quan" ? (
          <>
            <Data
              k={
                design.loopback
                  ? "Loopback"
                  : design.ip
                    ? "Địa chỉ IP"
                    : "Bridge"
              }
              v={addr(c, id)}
            />
            {design.as && <Data k="Autonomous System" v={"AS " + design.as} />}
            {design.gateway && <Data k="Gateway" v={design.gateway} />}
            {(d.neighbors || d.bgp) && (
              <Data
                k="Giao thức"
                v={
                  <span className="flex gap-1">
                    {d.neighbors && <em>OSPF</em>}
                    {d.bgp && <em className="purple">eBGP</em>}
                  </span>
                }
              />
            )}
            <div className="subhead">
              <b>Cổng mạng</b>
              <span>{d.ports.length}</span>
            </div>
            <div className="port-list">
              {c.links.map((link, i) => {
                const end = [link.a, link.b].find((e) =>
                  e.startsWith(id + ":"),
                );
                if (!end) return null;
                const p = portAt(f, end);
                return (
                  <button key={end} onClick={() => wire(i)} className="port">
                    <span>
                      <strong>{end.split(":")[1]}</strong>
                      <small>{ip(link, id)}</small>
                    </span>
                    <span>
                      <ArrowRight size={13} />
                      {upper(peer(link, id).split(":")[0])}
                    </span>
                    <Badge state={portState(p)}>{p?.operstate || "N/A"}</Badge>
                    <ChevronRight size={14} />
                  </button>
                );
              })}
            </div>
            {d.neighbors && (
              <button className="peers" onClick={() => setTab("Định tuyến")}>
                <NetworkIcon /> Láng giềng OSPF{" "}
                <b>
                  {d.neighbors.filter((n) => n.state.startsWith("Full")).length}{" "}
                  Full
                </b>
                <ChevronRight />
              </button>
            )}
          </>
        ) : view === "Ping & Traceroute" ? (
          Object.entries(d.probes || {}).map(([to, { ping, trace }]) => (
            <section key={to}>
              <Data
                k={upper(id) + " → " + upper(to)}
                v={
                  <Badge state={ping.loss_pct ? "down" : "up"}>
                    {ping.loss_pct}% mất gói
                  </Badge>
                }
              />
              <Data
                k="RTT trung bình"
                v={ping.avg_rtt_ms == null ? "—" : ping.avg_rtt_ms + " ms"}
              />
              <details>
                <summary>Ping</summary>
                <pre>{ping.raw}</pre>
              </details>
              <details>
                <summary>
                  Traceroute · {trace.reached ? "Đến đích" : "Chưa tới đích"}
                </summary>
                <pre>{trace.raw}</pre>
              </details>
            </section>
          ))
        ) : view === "Định tuyến" ? (
          <>
            {d.neighbors && (
              <>
                <h4>OSPF · Area 0</h4>
                {d.neighbors.map((n, i) => (
                  <Data
                    key={i}
                    k={n.neighbor_id}
                    v={
                      <Badge state={n.state.startsWith("Full") ? "up" : "warn"}>
                        {n.state}
                      </Badge>
                    }
                  />
                ))}
                {!d.neighbors.length && <p>Không có láng giềng</p>}
              </>
            )}
            {d.bgp && (
              <>
                <h4>eBGP</h4>
                {d.bgp.map((n, i) => (
                  <Data
                    key={i}
                    k={n.peer_ip + " · AS " + n.remote_as}
                    v={
                      <Badge state={n.state === "Established" ? "up" : "warn"}>
                        {n.state}
                      </Badge>
                    }
                  />
                ))}
                {!d.bgp.length && <p>Không có peer</p>}
              </>
            )}
            <h4>Bảng định tuyến</h4>
            {d.routes?.map((r) => (
              <div className="route" key={r.prefix}>
                <strong>{r.prefix}</strong>
                {r.entries.map((e, i) => (
                  <p key={i}>
                    {e.protocol} ·{" "}
                    {e.nexthops
                      .map((n) => [n.ip, n.interface].filter(Boolean).join(" "))
                      .join(", ")}
                  </p>
                ))}
              </div>
            ))}
          </>
        ) : (
          Object.entries(d.acl || {}).map(([chain, a]) => (
            <section key={chain}>
              <Data k={chain} v={a.policy} />
              {!a.rules.length ? (
                <p>Không có quy tắc</p>
              ) : (
                a.rules.map((r, i) => (
                  <div key={i} className="route">
                    <strong>
                      {r.target} · {r.prot} {r.extra}
                    </strong>
                    <p>
                      {r.source} → {r.destination} · {r.pkts ?? "—"} gói
                    </p>
                  </div>
                ))
              )}
            </section>
          ))
        )}
      </div>
      <button className="inspector-foot" onClick={() => logs(id)}>
        <ScrollText /> Nhật ký thiết bị <ArrowUpRight />
      </button>
    </aside>
  );
}

export function LogPanel({
  rows,
  config,
  compact,
  device,
  setDevice,
  go,
  select,
  mode,
}: {
  rows: Row[];
  config: Config;
  compact: boolean;
  device: string;
  setDevice: (v: string) => void;
  go: () => void;
  select: (n: string) => void;
  mode: Mode;
}) {
  const [q, query] = useState(""),
    [level, setLevel] = useState(""),
    [daemon, setDaemon] = useState("");
  const [page, move] = useState(0),
    [paused, pause] = useState<Row[] | null>(null);
  const data = paused || rows;
  const filtered = useMemo(
    () =>
      data
        .filter(
          (r) =>
            compact ||
            ((!level || level === r.severity) &&
              (!daemon || daemon === r.daemon) &&
              (!device || device === r.device) &&
              (!q ||
                [r.message, r.evidence_id]
                  .join(" ")
                  .toLowerCase()
                  .includes(q.toLowerCase()))),
        )
        .reverse(),
    [data, device, level, daemon, q, compact],
  );
  useEffect(() => move(0), [device, level, daemon, q]);
  const total = filtered.length,
    p = Math.min(page, Math.max(0, Math.ceil(total / 40) - 1));
  return (
    <section className={"card journal " + (compact ? "compact" : "")}>
      <div className="bar">
        <h3>
          <Activity />
          {compact ? "Sự kiện gần đây" : "Nhật ký mạng"}{" "}
          <span className="count">{total.toLocaleString("vi")}</span>
        </h3>
        {compact ? (
          <button className="textbtn" onClick={go}>
            Xem tất cả <ArrowRight />
          </button>
        ) : (
          mode !== "replay" && (
            <button
              className="boxbtn"
              onClick={() => pause(paused ? null : rows)}
            >
              {paused ? (
                <>
                  <Play /> Tiếp tục
                </>
              ) : (
                <>
                  <Pause /> Tạm dừng
                </>
              )}
            </button>
          )
        )}
      </div>
      {!compact && (
        <div className="filters">
          <label className="search">
            <Search />
            <input
              placeholder="Tìm nội dung hoặc evidence ID"
              value={q}
              onChange={(e) => query(e.target.value)}
            />
          </label>
          <select
            aria-label="Lọc thiết bị"
            value={device}
            onChange={(e) => setDevice(e.target.value)}
          >
            <option value="">Tất cả thiết bị</option>
            {Object.keys(config.nodes).map((n) => (
              <option key={n} value={n}>
                {upper(n)}
              </option>
            ))}
          </select>
          <select
            aria-label="Tiến trình"
            value={daemon}
            onChange={(e) => setDaemon(e.target.value)}
          >
            <option value="">Mọi tiến trình</option>
            {Array.from(new Set(data.map((r) => r.daemon)))
              .sort()
              .map((n) => (
                <option key={n}>{n}</option>
              ))}
          </select>
          <select
            aria-label="Mức độ"
            value={level}
            onChange={(e) => setLevel(e.target.value)}
          >
            <option value="">Mọi mức độ</option>
            {["info", "notice", "warning", "error", "critical", "debug"].map(
              (n) => (
                <option key={n}>{n}</option>
              ),
            )}
          </select>
          <button
            className="boxbtn"
            title="Xóa bộ lọc"
            onClick={() => {
              setDevice("");
              query("");
              setLevel("");
              setDaemon("");
            }}
          >
            <ListFilter /> Đặt lại
          </button>
        </div>
      )}
      {!total ? (
        <p className="empty">Không có sự kiện phù hợp.</p>
      ) : (
        filtered.slice(40 * p, 40 * p + (compact ? 4 : 40)).map((r) => (
          <button
            key={r.evidence_id}
            className="logline"
            onClick={() => select(r.device)}
          >
            <time title={r.timestamp}>{clock(r.timestamp)}</time>
            <strong>{upper(r.device)}</strong>
            <code>{r.daemon}</code>
            <span className={"severity " + r.severity}>{r.severity}</span>
            <span>
              {r.message}
              {!compact && <small>{r.evidence_id}</small>}
            </span>
            <ChevronRight />
          </button>
        ))
      )}
      {!compact && total > 40 && (
        <div className="pages">
          <button disabled={!p} onClick={() => move(p - 1)}>
            <ChevronLeft />
          </button>{" "}
          {p + 1} / {Math.ceil(total / 40)}{" "}
          <button disabled={40 * (p + 1) >= total} onClick={() => move(p + 1)}>
            <ChevronRight />
          </button>
        </div>
      )}
    </section>
  );
}

export function Diagnosis({
  result,
  busy,
  run,
  inspect,
}: {
  result?: Result;
  busy: boolean;
  run: (n: string) => void;
  inspect: (n: string) => void;
}) {
  const r = result?.record,
    m = r?.runtime_metrics,
    d = r?.prediction;
  return (
    <section className="card diagnosis">
      <div className="bar">
        <h3>
          <Terminal /> Chẩn đoán Replay
        </h3>
        <div className="flex gap-2">
          {["H0", "E2"].map((s) => (
            <button
              key={s}
              disabled={busy}
              className={s === "E2" ? "primary" : "boxbtn"}
              onClick={() => run(s)}
            >
              <Play /> Chạy {s}
            </button>
          ))}
        </div>
      </div>
      {busy ? (
        <p className="empty">Đang thu thập bằng chứng…</p>
      ) : !d || !m || !r ? (
        <p className="empty">
          Chọn H0 để phân tích log hoặc E2 để đối chiếu trạng thái mạng với
          thiết kế.
        </p>
      ) : (
        <>
          <div className="diag-body">
            <section>
              <h4>
                {r.system} · {d.status}
              </h4>
              <h2>{scenarios[d.fault_type]?.[0] || d.fault_type}</h2>
              {d.candidates.map((n) => (
                <button
                  key={n.node}
                  onClick={() => inspect(n.node)}
                  className="candidate"
                >
                  <b>
                    {upper(n.node)} · {Math.round(n.confidence * 100)}%
                  </b>{" "}
                  {n.reason} <ArrowUpRight />
                </button>
              ))}
              <h4>
                <ShieldCheck /> Bằng chứng ({d.evidence.length})
              </h4>
              {d.evidence.map((e) => (
                <article key={e.evidence_id}>
                  <code>{e.evidence_id}</code>
                  <p>{e.summary}</p>
                </article>
              ))}
              {d.recommended_actions.length > 0 && <h4>Khuyến nghị</h4>}
              {d.recommended_actions.map((a, i) => (
                <article key={i}>{a.action}</article>
              ))}
            </section>
            <section>
              <h4>
                <Route /> Tiến trình gọi tool
              </h4>
              <Data
                k="Thời gian xử lý"
                v={(m.latency_sec * 1000).toFixed(1) + " ms"}
              />
              <Data k="Ngân sách" v={m.tool_calls + " / 15 lượt"} />
              <progress max="15" value={m.tool_calls} />
              {result.calls.map((call) => (
                <button
                  key={call.index}
                  className="call"
                  disabled={!call.args.device}
                  onClick={() => inspect(call.args.device)}
                >
                  <CheckCheck className={call.ok ? "ok" : "bad"} />
                  <code>
                    {call.tool}({call.args.device || ""})
                  </code>
                  <span>{call.latency_ms.toFixed(1)} ms</span>
                </button>
              ))}
            </section>
          </div>
        </>
      )}
    </section>
  );
}
