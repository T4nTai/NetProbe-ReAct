export type Mode = "simulation" | "replay" | "live";
export type Health = "up" | "down" | "warn" | "unknown";
export type Link = {
  a: string;
  b: string;
  a_ip: string | null;
  b_ip: string | null;
  subnet: string;
  mtu: number;
  region: string;
};
export type Fault = { id: string; device: string; port?: string };
export type Config = {
  name: string;
  viewerOnly?: boolean;
  team?: boolean;
  nodes: Record<
    string,
    {
      role: string;
      loopback?: string;
      ip?: string;
      gateway?: string;
      as?: number;
      bridge?: string;
    }
  >;
  pairs: string[][];
  links: Link[];
  incidents: string[];
  datasets: Record<string, string[]>;
  a2: {
    configured: boolean;
    model: string;
  };
  faults: Fault[];
  live: boolean;
  control: boolean;
  controlState?: Frame["control"] | null;
};
export type Port = {
  ifname: string;
  operstate: string;
  mtu: number;
  flags: string[];
  rx_errors?: number;
  tx_errors?: number;
  rx_dropped?: number;
  tx_dropped?: number;
  ospf?: {
    cost?: number;
    hello_interval_ms?: number;
    dead_interval_ms?: number;
    area?: string;
    passive?: boolean;
  };
};
export type Device = {
  ports: Port[];
  time?: string;
  unavailable?: boolean;
  probes?: Record<
    string,
    {
      ping: { loss_pct: number; avg_rtt_ms?: number; raw: string };
      trace: {
        reached: boolean;
        raw: string;
        hops: { ip?: string; hop: number }[];
      };
    }
  >;
  bgp?: {
    peer_ip: string;
    remote_as: number;
    state: string;
    pfx_rcd?: number;
  }[];
  neighbors?: { neighbor_id: string; state: string; interface?: string }[];
  routes?: {
    prefix: string;
    entries: {
      protocol: string;
      nexthops: { ip?: string; interface?: string }[];
    }[];
  }[];
  acl?: Record<
    string,
    {
      policy: string;
      rules: {
        source?: string;
        destination?: string;
        prot: string;
        target: string;
        extra?: string;
        pkts: number;
      }[];
    }
  >;
};
export type Row = {
  timestamp: string;
  severity: string;
  daemon: string;
  device: string;
  message: string;
  evidence_id: string;
};
export type Frame = {
  observations?: Record<string, unknown>;
  runs?: number[];
  devices: Record<string, Device>;
  logs: Row[];
  alert?: { summary: string; timestamp: string };
  fault?: string;
  remaining?: number;
  tick?: string;
  logError?: boolean;
  control?: { phase: string; fault?: string };
};
export type Result = {
  source?: "playback" | "api" | "snapshot" | "direct";
  model?: string;
  llmCalls?: number;
  stop?: string;
  record: {
    system: string;
    run_id: number;
    runtime_metrics: {
      tool_calls: number;
      prompt_tokens: number;
      completion_tokens: number;
      total_tokens: number;
      latency_sec: number;
      observed_evidence_ids: string[];
    };
    prediction: {
      fault_type: string;
      status: string;
      candidates: { node: string; reason: string; confidence: number }[];
      evidence: { summary: string; evidence_id: string }[];
      ruled_out: {
        hypothesis: string;
        reason: string;
        evidence_ids: string[];
      }[];
      recommended_actions: {
        action: string;
        risk_level: string;
        target_node: string;
        requires_approval: boolean;
      }[];
    };
  };
  calls: {
    tool: string;
    index: number;
    args: Record<string, string>;
    ok: boolean;
    latency_ms: number;
    evidence_ids: string[];
  }[];
};

export const scenarios: Record<string, [string, string]> = {
  link_down_local: [
    "Mất liên kết cục bộ",
    "Hạ eth3 trên R4, làm gián đoạn kết nối tới H2.",
  ],
  link_down_remote: [
    "Mất liên kết phía xa",
    "Hạ eth2 trên SW1, cô lập R2 khỏi miền OSPF.",
  ],
  ospf_cost_misconfig: [
    "Sai chi phí OSPF",
    "Tăng cost trên R1 eth2 từ 10 lên 200.",
  ],
  ospf_mtu_mismatch: [
    "Lệch MTU OSPF",
    "Giảm MTU trên R4 eth1 từ 1500 xuống 1400.",
  ],
  ospf_timer_mismatch: [
    "Lệch bộ đếm OSPF",
    "Đặt Hello / Dead trên R5 eth2 thành 5 / 20 giây.",
  ],
  bgp_neighbor_misconfig: [
    "Sai AS láng giềng BGP",
    "Đặt AS đối tác trên R1 thành 65200.",
  ],
  bgp_tcp_blocked: [
    "Chặn TCP của BGP",
    "Chặn TCP 179 tại ISP để ngắt phiên eBGP.",
  ],
  acl_block_traffic: [
    "ACL chặn lưu lượng",
    "Chặn lưu lượng từ mạng H1 tới mạng H2 tại R1.",
  ],
  no_fault: ["Không phát hiện lỗi", ""],
};
export const titles = {
  up: "Hoạt động",
  down: "Mất kết nối",
  warn: "Cảnh báo",
  unknown: "Chưa rõ",
};
export const roles = {
  router: "Router FRR",
  switch: "Linux Bridge",
  host: "Máy trạm",
  isp: "Router ISP",
};
export const kind = (id: string) =>
  id === "isp"
    ? "isp"
    : id[0] === "h"
      ? "host"
      : id === "sw1"
        ? "switch"
        : "router";
export const upper = (s: string) => s.toUpperCase();
export const short = (end: string) =>
  upper(end.split(":")[0]) + " · " + end.split(":")[1];
export const clock = (s: string) =>
  new Date(s).toLocaleTimeString("vi-VN", { hour12: false });
export const addr = (c: Config, n: string) =>
  c.nodes[n].ip || c.nodes[n].loopback || c.nodes[n].bridge || "—";
export const peer = (link: Link, n: string) =>
  link.a.startsWith(n + ":") ? link.b : link.a;
export const ip = (link: Link, n: string) =>
  (link.a.startsWith(n + ":") ? link.a_ip : link.b_ip) || "L2";
export const portAt = (f: Frame, end: string) => {
  const [node, port] = end.split(":");
  return f.devices[node]?.ports.find((p) => p.ifname === port);
};
export function portState(p?: Port): Health {
  if (!p || !["UP", "DOWN", "LOWERLAYERDOWN"].includes(p.operstate))
    return "unknown";
  if (p.operstate !== "UP") return "down";
  const o = p.ospf;
  if (
    p.mtu !== 1500 ||
    (o &&
      !o.passive &&
      (o.cost !== 10 ||
        o.hello_interval_ms !== 10000 ||
        o.dead_interval_ms !== 40000))
  )
    return "warn";
  return "up";
}
export function linkState(l: Link, f: Frame): Health {
  const states = [l.a, l.b].map((e) => portState(portAt(f, e)));
  if (states.includes("down")) return "down";
  if (states.includes("unknown")) return "unknown";
  if (
    states.includes("warn") ||
    (l.region === "ebgp_r1_isp" && l.a === "r1:eth4" && !bgpUp(f))
  )
    return "warn";
  return "up";
}
export const bgpUp = (f: Frame) =>
  ["r1", "isp"].every((n) =>
    f.devices[n].bgp?.some((p) => p.state === "Established"),
  );
export const adjacent = (c: Config, f: Frame, a: string, b: string) =>
  f.devices[a].neighbors?.some(
    (p) =>
      p.neighbor_id === addr(c, b).split("/")[0] && p.state?.startsWith("Full"),
  );
export const paired = (c: Config, f: Frame, a: string, b: string) =>
  adjacent(c, f, a, b) && adjacent(c, f, b, a);
export function deviceState(c: Config, f: Frame, id: string): Health {
  const d = f.devices[id];
  if (!d || d.unavailable) return "unknown";
  const states = d.ports.map(portState);
  if (states.length && states.every((s) => s === "down")) return "down";
  if (!states.length || states.includes("unknown")) return "unknown";
  const lost = c.pairs.some(
    ([a, b]) => (id === a || id === b) && !paired(c, f, a, b),
  );
  if (
    states.some((s) => s !== "up") ||
    lost ||
    (d.bgp && !bgpUp(f)) ||
    Object.values(d.acl || {}).some(
      (a) => a.rules.length || a.policy !== "ACCEPT",
    )
  )
    return "warn";
  return "up";
}

export async function api<T>(url: string, method = "GET"): Promise<T> {
  const response = await fetch("/api/" + url, {
    method,
    headers: { "X-NetProbe": "confirm" },
  });
  if (!response.ok) {
    const message = await response.json().catch(() => null);
    throw Error(
      typeof message?.detail === "string"
        ? message.detail
        : "Yêu cầu không thành công.",
    );
  }
  return response.json();
}
