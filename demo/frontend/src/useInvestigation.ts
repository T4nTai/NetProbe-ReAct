import { useEffect, useRef, useState } from "react";
import { api, type Config, type Frame, type Result } from "./model";

export type Call = Result["calls"][number];
type Check = Pick<Call, "tool" | "args">;
export const devices = (call?: Check) =>
  call
    ? [call.args.device, call.args.src, call.args.dst].filter(
        (v) => typeof v === "string" && !!v,
      )
    : [];

export function traceLinks(c: Config, frame: Frame, call?: Check) {
  if (!call || call.tool !== "traceroute") return [];
  const { src, dst } = call.args;
  const observed = frame.observations?.[
    ("evidence_ids" in call && (call as Call).evidence_ids[0]) || ""
  ] as { hops?: { ip?: string; hop: number }[] } | undefined;
  const hops =
    observed?.hops || frame.devices[src]?.probes?.[dst]?.trace.hops || [];
  const ips = new Map<string, string>();
  const edges = new Map<string, number>();
  c.links.forEach((link, i) => {
    const [a, b] = [link.a, link.b].map((s) => s.split(":")[0]);
    edges.set(a + "-" + b, i);
    edges.set(b + "-" + a, i);
    if (link.a_ip) ips.set(link.a_ip.split("/")[0], a);
    if (link.b_ip) ips.set(link.b_ip.split("/")[0], b);
  });
  let prev: string | undefined = src,
    number = 0;
  const ids: number[] = [];
  for (const hop of hops) {
    const node = hop.ip && ips.get(hop.ip);
    if (prev && node && hop.hop === number + 1 && prev !== node) {
      const edge = edges.get(prev + "-" + node);
      if (edge !== undefined) ids.push(edge);
      else {
        // A layer-2 switch has no hop in the trace. Only bridge adjacent measured routers.
        const left = edges.get(prev + "-sw1"),
          right = edges.get("sw1-" + node);
        if (left !== undefined && right !== undefined) ids.push(left, right);
      }
    }
    prev = node;
    number = hop.hop;
  }
  return ids;
}

export function useInvestigation(
  incident: string,
  noise: string,
  scope: string,
) {
  const [capture, freeze] = useState<{
    frame: Frame;
    timestamp: string;
    mode: string;
  }>();
  const [results, save] = useState<Record<string, Result>>({});
  const [selected, select] = useState("");
  const [busy, setBusy] = useState("");
  const [error, fail] = useState("");
  const [calls, update] = useState<Call[]>([]);
  const [focus, highlight] = useState<Check>();
  const [usage, measure] = useState({ inputs: 0, outputs: 0, llmCalls: 0 });
  const [phase, setPhase] = useState("");
  const [elapsed, tick] = useState(0);
  const [paused, pause] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [archive, load] = useState<Result>();
  const [runId, setRun] = useState(1);
  const ws = useRef<WebSocket | null>(null),
    seq = useRef(0);
  const path = incident + "/" + noise;
  function cancel() {
    seq.current++;
    ws.current?.close();
    ws.current = null;
    setBusy("");
    freeze(undefined);
    load(undefined);
    update([]);
    highlight(undefined);
    pause(false);
  }
  useEffect(() => {
    cancel();
    save({});
    select("");
    fail("");
    setRun(1);
    return () => {
      seq.current++;
      ws.current?.close();
    };
  }, [scope, incident, noise]);
  useEffect(() => {
    if (busy !== "A2") return;
    const start = Date.now();
    const id = setInterval(() => tick((Date.now() - start) / 1000), 500);
    return () => clearInterval(id);
  }, [busy]);
  function finish(result: Result) {
    const key = result.record.system;
    save((old) => ({ ...old, [key]: result }));
    select(key);
    load(undefined);
    setBusy("");
    highlight(undefined);
    pause(false);
  }
  useEffect(() => {
    if (!archive || paused) return;
    const id = setTimeout(() => {
      if (calls.length >= archive.calls.length) finish(archive);
      else {
        const next = archive.calls[calls.length];
        highlight(next);
        update([...calls, next]);
      }
    }, 780 / speed);
    return () => clearTimeout(id);
  }, [archive, paused, speed, calls]);
  async function run(system: string) {
    if (busy) return;
    const current = ++seq.current;
    const live = system === "snapshot" || system === "direct";
    if (live) {
      freeze(undefined);
      save({});
      select("");
    }
    setBusy(live ? "A2" : system);
    fail("");
    update([]);
    highlight(undefined);
    tick(0);
    measure({ inputs: 0, outputs: 0, llmCalls: 0 });
    setPhase("Đang kết nối…");
    const local = (s: string) =>
      api<Result>("diagnose/" + path + "/" + s, "POST");
    const saved = () => api<Result>("playback/" + path + "/" + runId);
    try {
      if (system === "A2" || live) {
        const socket = new WebSocket(
          (location.protocol === "https:" ? "wss://" : "ws://") +
            location.host +
            (live ? "/api/live-a2/" + system : "/api/investigate/" + path),
        );
        ws.current = socket;
        socket.onopen = () => {
          if (seq.current === current) socket.send("start");
        };
        socket.onmessage = (e) => {
          if (seq.current !== current) return;
          const msg = JSON.parse(e.data);
          switch (msg.type) {
            case "collecting":
              setPhase(
                system === "snapshot"
                  ? "Đang đo 12 đường đi và thu thập trạng thái lab…"
                  : "Đang kiểm tra trạng thái lab…",
              );
              break;
            case "captured":
              freeze(msg);
              break;
            case "thinking":
              setPhase("Đang phân tích · lượt " + msg.round);
              break;
            case "usage":
              measure(msg);
              break;
            case "checking":
              highlight(msg);
              setPhase("Đang kiểm tra");
              break;
            case "call":
              if (msg.observation) {
                freeze((old) => {
                  if (!old) return old;
                  const observations = { ...old.frame.observations };
                  for (const id of msg.call.evidence_ids)
                    observations[id] = msg.observation;
                  return { ...old, frame: { ...old.frame, observations } };
                });
              }
              update((old) => [...old, msg.call]);
              highlight(msg.call);
              break;
            case "done":
              ws.current = null;
              finish(msg.result);
              break;
            case "error":
              ws.current = null;
              cancel();
              fail(msg.message);
              break;
          }
        };
        socket.onclose = () => {
          if (seq.current === current && ws.current === socket) {
            cancel();
            fail("Mất kết nối A2. Kiểm tra máy chủ trước khi chạy lại.");
          }
        };
        return;
      }
      if (system === "playback") {
        const result = await saved();
        if (current === seq.current) load(result);
      } else if (system === "compare") {
        const [H0, E2, A2] = await Promise.all([
          local("H0"),
          local("E2"),
          results.A2 &&
          (results.A2.source === "api" || results.A2.record.run_id === runId)
            ? results.A2
            : saved(),
        ]);
        if (current === seq.current) {
          save({ H0, E2, A2 });
          finish(A2);
        }
      } else {
        const result = await local(system);
        if (current === seq.current) finish(result);
      }
    } catch (e) {
      if (seq.current === current) {
        cancel();
        fail((e as Error).message);
      }
    }
  }
  const result = busy ? undefined : results[selected];
  const history = result?.calls || calls;
  const cause =
    result?.record.prediction.status === "diagnosed"
      ? result.record.prediction.candidates[0]?.node
      : undefined;
  return {
    capture,
    results,
    result,
    busy,
    error,
    history,
    focus,
    highlight,
    usage,
    phase,
    elapsed,
    cause,
    visited: [...new Set(history.filter((c) => c.ok).flatMap(devices))],
    runId,
    setRun,
    run,
    cancel,
    speed,
    setSpeed,
    paused,
    pause,
    archive,
    skip: () => archive && finish(archive),
    choose: (s: string) => {
      select(s);
      highlight(undefined);
      fail("");
    },
  };
}
export type Investigation = ReturnType<typeof useInvestigation>;
