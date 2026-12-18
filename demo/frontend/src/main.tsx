import { useEffect, useState, useRef, useCallback } from "react";
import { createRoot } from "react-dom/client";
import {
  Network as MapIcon,
  ScrollText,
  ScanLine,
  Moon,
  Sun,
  Boxes,
  ChevronsUpDown,
  Zap,
  RotateCcw,
  X,
  Server,
  Cable,
  Radio,
  Globe,
  FlaskConical,
  Database,
  AlertTriangle,
  ChevronRight,
  RefreshCw,
  Lock,
  ArrowLeft,
  LoaderCircle,
  Play,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@xyflow/react/dist/style.css";
import "./style.css";
import { Network } from "./Network";
import { LogPanel, Inspect, Diagnosis } from "./Panels";
import {
  api,
  deviceState,
  linkState,
  paired,
  bgpUp,
  upper,
  scenarios,
  clock,
  type Config,
  type Frame,
  type Mode,
  type Result,
} from "./model";

const pages = ["Sơ đồ mạng", "Nhật ký", "Chẩn đoán"];
const sources = { simulation: "Mô phỏng", replay: "Replay", live: "Live" };
const phases: Record<string, string> = {
  checking: "Đang kiểm tra lab",
  active: "Đang gieo lỗi",
  restoring: "Đang khôi phục",
  done: "Đã khôi phục",
  rejected: "Không thể áp dụng kịch bản",
  failed: "Khôi phục thất bại. Kiểm tra lab thủ công.",
};

function Summary({ c, f }: { c: Config; f: Frame }) {
  const count = Object.keys(c.nodes).filter(
    (n) => !["unknown", "down"].includes(deviceState(c, f, n)),
  ).length;
  const links = c.links.filter(
    (l) => !["down", "unknown"].includes(linkState(l, f)),
  ).length;
  const pairs = c.pairs.filter(([a, b]) => paired(c, f, a, b)).length;
  const stats = [
    {
      icon: Server,
      name: "Thiết bị",
      a: count,
      b: Object.keys(c.nodes).length,
    },
    { icon: Cable, name: "Liên kết", a: links, b: c.links.length },
    { icon: Radio, name: "OSPF Full", a: pairs, b: c.pairs.length },
    { icon: Globe, name: "Phiên eBGP", a: bgpUp(f) ? 1 : 0, b: 1 },
  ];
  return (
    <div className="summary">
      {stats.map(({ icon: Icon, name, a, b }) => (
        <div className="stat" key={name}>
          <span className="tile">
            <Icon />
          </span>
          <div>
            <p>{name}</p>
            {b === 1 ? (
              <strong className={a ? "established" : "bad"}>
                {a ? "Established" : "Chưa thiết lập"}
              </strong>
            ) : (
              <strong className={a === b ? "" : "bad"}>
                {a}
                <span> / {b}</span>
              </strong>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

function Dashboard({ c }: { c: Config }) {
  const [mode, setMode] = useState<Mode>("simulation"),
    [page, setPage] = useState(0);
  const [incident, setIncident] = useState(c.incidents[0] || ""),
    [noise, setNoise] = useState("N1");
  const [frame, show] = useState<Frame>(),
    [problem, warn] = useState(""),
    [attempt, retry] = useState(0);
  const [id, setId] = useState("r1"),
    [edge, setEdge] = useState(-1),
    [tab, setTab] = useState("Tổng quan");
  const [choosing, open] = useState(false),
    [target, pick] = useState("link_down_remote");
  const [device, filter] = useState(""),
    [result, save] = useState<Result>(),
    [busy, wait] = useState(false);
  const [dark, theme] = useState(localStorage.theme === "dark");
  const [message, report] = useState("");
  const socket = useRef<WebSocket | null>(null),
    pending = useRef(0);
  const scenario = c.faults.find((s) => s.id === target)!;
  const choose = useCallback(
    (n: string) => {
      if (!c.nodes[n]) return;
      setId(n);
      setEdge(-1);
      setTab("Tổng quan");
      open(false);
      setPage(0);
    },
    [c],
  );
  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [page, mode]);
  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.theme = dark ? "dark" : "light";
  }, [dark]);
  useEffect(() => {
    let ready = true,
      ws: WebSocket | undefined,
      timer: number;
    function fail(s: string) {
      if (ready) {
        show(undefined);
        warn(s);
      }
    }
    show(undefined);
    warn("");
    report("");
    save(undefined);
    wait(false);
    open(false);
    pending.current++;
    if (mode === "replay") {
      if (!incident)
        fail("Chưa có dữ liệu dev. Hãy giải nén b2_dataset_v3.zip vào data/.");
      else
        api<Frame>("replay/" + incident + "/" + noise)
          .then((v) => {
            if (ready) show(v);
          })
          .catch((e) => fail(e.message));
    } else if (mode === "live" && !c.live) {
      fail(
        "Live đang khóa trên máy này. Cần chạy dashboard với --live trên Ubuntu và mở SSH tunnel. Không có dữ liệu lab trực tiếp.",
      );
    } else {
      ws = new WebSocket(
        (location.protocol === "https:" ? "wss://" : "ws://") +
          location.host +
          "/api/stream/" +
          mode,
      );
      socket.current = ws;
      function watchdog() {
        clearTimeout(timer);
        timer = window.setTimeout(
          () => {
            fail("Máy chủ không phản hồi.");
            ws?.close();
          },
          mode === "live" ? 45000 : 12000,
        );
      }
      watchdog();
      ws.onmessage = (e) => {
        if (ready) {
          watchdog();
          const v = JSON.parse(e.data);
          if (v.error) fail(v.error);
          else {
            show(v);
            warn("");
          }
        }
      };
      ws.onclose = () => {
        clearTimeout(timer);
        fail("Mất kết nối tới máy chủ. Trạng thái hiện tại chưa xác định.");
      };
    }
    return () => {
      ready = false;
      ws?.close();
      clearTimeout(timer);
      socket.current = null;
    };
  }, [mode, incident, noise, attempt, c]);
  function source(v: Mode) {
    setMode(v);
    choose("r1");
    filter("");
  }
  function logs(n = "") {
    filter(n);
    setPage(1);
    open(false);
  }
  function changePage(i: number) {
    setPage(i);
    open(false);
    filter("");
  }
  function preview(fault: string) {
    pick(fault);
    setId(c.faults.find((s) => s.id === fault)!.device);
    setEdge(-1);
    open(true);
  }
  async function action(s: string) {
    report("");
    if (mode === "simulation") {
      if (socket.current?.readyState !== 1) {
        report("Chưa kết nối.");
        return;
      }
      socket.current.send(s);
    } else if (mode === "live" && c.control) {
      if (
        s !== "restore" &&
        !confirm(
          "Xác nhận thay đổi lab thật trong 60 giây? Chỉ dùng lab riêng khi không sinh dữ liệu.",
        )
      )
        return;
      try {
        await api("control/" + s, "POST");
      } catch (e) {
        report((e as Error).message);
        return;
      }
    }
    open(false);
  }
  async function run(system: string) {
    const seq = ++pending.current;
    wait(true);
    report("");
    save(undefined);
    try {
      const out = await api<Result>(
        "diagnose/" + incident + "/" + noise + "/" + system,
        "POST",
      );
      if (seq === pending.current) save(out);
    } catch (e) {
      if (seq === pending.current) report((e as Error).message);
    } finally {
      if (seq === pending.current) wait(false);
    }
  }
  const phase = frame?.control?.phase || "idle";
  const fault =
    frame?.fault || (phase === "active" ? frame?.control?.fault : undefined);
  const active = fault || ["checking", "restoring", "failed"].includes(phase);
  const visited = result?.calls.map((x) => x.args.device).filter(Boolean) || [];
  const Icon =
    mode === "simulation" ? FlaskConical : mode === "live" ? Radio : Database;
  const degraded =
    frame &&
    Object.keys(c.nodes).filter((n) => deviceState(c, frame, n) !== "up")
      .length;
  return (
    <>
      <header>
        <div className="shell">
          <button
            className="brand"
            onClick={() => changePage(0)}
            aria-label="NetProbe"
          >
            <svg width="36" height="36" viewBox="0 0 36 36">
              <g stroke="#55dec1" strokeWidth="2.4" fill="#102037">
                <path d="M18 4 31 11v14l-13 7-13-7V11Z M18 17v15m0-15L5 11m13 6 13-6" />
                <circle cx="18" cy="17" r="4" fill="#55dec1" />
                <circle cx="5" cy="11" r="3" />
                <circle cx="31" cy="11" r="3" />
                <circle cx="18" cy="31" r="3" />
              </g>
            </svg>
            NetProbe
          </button>
          <nav>
            {[MapIcon, ScrollText, ScanLine].map((I, i) => (
              <button
                key={i}
                aria-current={page === i ? "page" : undefined}
                onClick={() => changePage(i)}
              >
                <I />
                {pages[i]}
              </button>
            ))}
          </nav>
          <div className="head-right">
            <span>
              <Boxes /> {c.name}
            </span>
            <button title="Đổi giao diện sáng tối" onClick={() => theme(!dark)}>
              {dark ? <Sun /> : <Moon />}
            </button>
          </div>
        </div>
      </header>
      <main className="shell">
        <div className="pagehead">
          <div>
            <h1>
              {["Topology mạng", "Nhật ký sự kiện", "Chẩn đoán sự cố"][page]}
            </h1>
            <div className="subtitle">
              <i className={problem ? "red" : frame ? "green" : ""} />
              {problem
                ? "Chưa kết nối"
                : !frame
                  ? "Đang tải…"
                  : mode === "replay"
                    ? "Dataset v3 · dev"
                    : mode === "simulation"
                      ? "Môi trường mô phỏng"
                      : "Containerlab · Ubuntu"}
              {frame && (
                <>
                  <span>·</span>
                  {mode === "replay" ? "Thu thập " : "Cập nhật "}
                  {clock(frame.tick || frame.alert!.timestamp)}
                </>
              )}
            </div>
          </div>
          <div className="actions">
            <label className="mode-select">
              <Icon />
              <select
                value={mode}
                aria-label="Nguồn dữ liệu"
                onChange={(e) => source(e.target.value as Mode)}
              >
                {Object.entries(sources).map(([key, s]) => (
                  <option key={key} value={key}>
                    {s}
                  </option>
                ))}
              </select>
              <ChevronsUpDown />
            </label>
            {mode === "replay" ? (
              <>
                <select
                  value={incident}
                  aria-label="Incident"
                  onChange={(e) => setIncident(e.target.value)}
                >
                  {c.incidents.map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
                <select
                  value={noise}
                  aria-label="Mức nhiễu"
                  onChange={(e) => setNoise(e.target.value)}
                >
                  {["N0", "N1", "N2"].map((n) => (
                    <option key={n}>{n}</option>
                  ))}
                </select>
                {page !== 2 && (
                  <button className="primary" onClick={() => changePage(2)}>
                    <ScanLine /> Chẩn đoán
                  </button>
                )}
              </>
            ) : active ? (
              <button
                className="primary danger"
                disabled={phase === "failed" || phase === "restoring"}
                onClick={() => action("restore")}
              >
                <RotateCcw /> Khôi phục{" "}
                {frame?.remaining ? frame.remaining + "s" : ""}
              </button>
            ) : (
              <button
                className="primary"
                disabled={!frame || (mode === "live" && !c.control)}
                onClick={() => {
                  setPage(0);
                  preview(target);
                }}
              >
                <Zap /> {mode === "simulation" ? "Mô phỏng lỗi" : "Gieo lỗi"}
              </button>
            )}
          </div>
        </div>
        {message && (
          <div className="notice">
            <AlertTriangle />
            {message}
            <button onClick={() => report("")}>
              <X />
            </button>
          </div>
        )}
        {frame?.logError && (
          <div className="notice">Không thể đọc log FRR trực tiếp.</div>
        )}
        {page === 0 && result && mode === "replay" && (
          <div className="alertbox">
            <ScanLine />
            <strong>
              {result.record.system} ·{" "}
              {scenarios[result.record.prediction.fault_type]?.[0]}
            </strong>
            <span>Đã kiểm tra</span>
            {[...new Set(visited)].map((n) => (
              <button key={n} className="trace-node" onClick={() => choose(n)}>
                {upper(n)}
              </button>
            ))}
            <button className="textbtn" onClick={() => changePage(2)}>
              Xem kết quả <ChevronRight />
            </button>
          </div>
        )}
        {frame && (fault || phase !== "idle" || !!degraded) && (
          <div
            className={
              "notice " + (phase === "done" && !degraded ? "success" : "")
            }
          >
            <ActivityIcon />
            {fault
              ? scenarios[fault]?.[0]
              : phases[phase] || "Phát hiện bất thường"}
            {degraded ? " · " + degraded + " thiết bị cần kiểm tra" : ""}
            {fault && (
              <button
                onClick={() =>
                  choose(c.faults.find((s) => s.id === fault)!.device)
                }
              >
                Xem vị trí <ChevronRight />
              </button>
            )}
          </div>
        )}
        {problem ? (
          <section className="card offline">
            <Lock />
            <h2>
              {mode === "live"
                ? "Live chưa sẵn sàng"
                : "Nguồn dữ liệu chưa sẵn sàng"}
            </h2>
            <p>{problem}</p>
            <div>
              <button className="boxbtn" onClick={() => retry((v) => v + 1)}>
                <RefreshCw /> Thử lại
              </button>
              <button className="primary" onClick={() => source("simulation")}>
                Mở mô phỏng
              </button>
            </div>
          </section>
        ) : !frame ? (
          <section className="card offline">
            <LoaderCircle className="animate-spin" /> Đang đọc telemetry…
          </section>
        ) : (
          <>
            {page === 0 ? (
              <div className="workspace">
                <section className="card map">
                  <Summary c={c} f={frame} />
                  <Network
                    config={c}
                    frame={frame}
                    selected={id}
                    edge={edge}
                    choose={choose}
                    wire={(n) => {
                      setEdge(n);
                      open(false);
                    }}
                    target={choosing ? scenario.device : undefined}
                    visited={visited}
                  />
                </section>
                {choosing ? (
                  <aside className="card inspector picker">
                    <div className="inspect-title">
                      <h3>
                        <Zap /> Chọn kịch bản
                      </h3>
                      <button title="Đóng" onClick={() => open(false)}>
                        <X />
                      </button>
                    </div>
                    <div className="scroll scenarios">
                      {c.faults.map((x) => (
                        <button
                          className={
                            target === x.id ? "option picked" : "option"
                          }
                          key={x.id}
                          onClick={() => preview(x.id)}
                        >
                          <span>{scenarios[x.id][0]}</span>
                          <code>
                            {upper(x.device)} {x.port}
                          </code>
                        </button>
                      ))}
                    </div>
                    <div className="confirmation">
                      <p>{scenarios[target][1]}</p>
                      <small>
                        {mode === "simulation"
                          ? "Chỉ mô phỏng trong tab này."
                          : "Tác động trực tiếp lên Ubuntu."}{" "}
                        Tự khôi phục sau 60 giây.
                      </small>
                      <button
                        className="primary"
                        onClick={() => action(target)}
                      >
                        <Play />
                        {mode === "simulation"
                          ? "Bắt đầu mô phỏng"
                          : "Xác nhận gieo lỗi"}
                      </button>
                    </div>
                  </aside>
                ) : (
                  <Inspect
                    c={c}
                    f={frame}
                    id={id}
                    edge={edge}
                    choose={choose}
                    wire={setEdge}
                    logs={logs}
                    tab={tab}
                    setTab={setTab}
                  />
                )}
              </div>
            ) : null}
            {page !== 2 ? (
              <LogPanel
                key={[mode, incident, noise, page].join()}
                rows={frame.logs}
                config={c}
                compact={page === 0}
                device={device}
                setDevice={filter}
                go={() => logs()}
                select={choose}
                mode={mode}
              />
            ) : mode === "replay" ? (
              <>
                <div className="alertbox">
                  <Radio />
                  <span>{frame.alert?.summary}</span>
                  <button className="textbtn" onClick={() => changePage(0)}>
                    <ArrowLeft /> Sơ đồ
                  </button>
                </div>
                <Diagnosis
                  result={result}
                  busy={busy}
                  run={run}
                  inspect={choose}
                />
              </>
            ) : (
              <section className="card offline">
                <Database />
                <h2>Chẩn đoán trên tập dev</h2>
                <p>
                  H0 và E2 dùng các phép đo đã lưu trong dataset v3. Chuyển sang
                  Replay để chọn một trong {c.incidents.length} incident.
                </p>
                <button
                  className="primary"
                  onClick={() => {
                    source("replay");
                    setPage(2);
                  }}
                >
                  Chuyển sang Replay <ChevronRight />
                </button>
              </section>
            )}
          </>
        )}
        <footer>
          NetProbe · Containerlab + FRRouting
          <span>
            {mode === "simulation"
              ? "Dữ liệu mô phỏng · Không tác động lab"
              : mode === "replay"
                ? "Replay · Chỉ đọc"
                : "Live · " + (c.control ? "Cho phép điều khiển" : "Chỉ đọc")}
          </span>
        </footer>
      </main>
    </>
  );
}
function ActivityIcon() {
  return <Radio />;
}
function App() {
  const [config, set] = useState<Config>(),
    [error, fail] = useState(false);
  useEffect(() => {
    api<Config>("config")
      .then(set)
      .catch(() => fail(true));
  }, []);
  if (error)
    return (
      <div className="offline">
        Không kết nối được API NetProbe.
        <button className="boxbtn" onClick={() => location.reload()}>
          Thử lại
        </button>
      </div>
    );
  return config ? (
    <Dashboard c={config} />
  ) : (
    <div className="offline">Đang tải NetProbe…</div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
