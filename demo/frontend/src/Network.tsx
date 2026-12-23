import { useEffect, useState, useCallback, useRef } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  Handle,
  Position,
  Background,
  BackgroundVariant,
  BaseEdge,
  type EdgeProps,
  type NodeProps,
  type Node,
  type Edge,
  useNodesState,
  useOnViewportChange,
} from "@xyflow/react";
import {
  Plus,
  Minus,
  Scan,
  Maximize2,
  Minimize2,
  RotateCcw,
  Settings2,
  Check,
} from "lucide-react";
import {
  kind,
  short,
  upper,
  deviceState,
  linkState,
  titles,
  type Config,
  type Frame,
  type Health,
  type Link,
} from "./model";

const coords: Record<string, number[]> = {
  h1: [60, 54],
  r2: [264, 54],
  r3: [60, 226],
  sw1: [264, 226],
  h4: [60, 398],
  isp: [264, 398],
  r1: [468, 226],
  r4: [667, 54],
  r5: [667, 398],
  h2: [871, 54],
  h3: [871, 398],
};

export function DeviceArt({ id }: { id: string }) {
  const type = kind(id);
  return (
    <svg
      width="66"
      height="60"
      viewBox="0 0 72 64"
      aria-hidden="true"
      className={"device-art " + type}
    >
      {type === "router" ? (
        <>
          <path fill="var(--deep)" d="M6 20h60v23c0 19-60 19-60 0z" />
          <path fill="var(--main)" d="M6 19h60v19c0 20-60 20-60 0z" />
          <ellipse
            fill="var(--top)"
            stroke="var(--light)"
            cx="36"
            cy="20"
            rx="30"
            ry="15"
          />
          <path
            fill="white"
            d="M12 20l9-5v3h11v4H21v3zm48 0-9-5v3H40v4h11v3zM34 8h4v5h6l-8 5-8-5h6zm0 24h4v-5h6l-8-5-8 5h6z"
          />
          <path
            d="M15 42l7 2"
            stroke="#c4ebff"
            strokeWidth="2.5"
            strokeLinecap="round"
          />
          <circle cx="54" cy="43" r="1.6" fill="#80fff7" />
        </>
      ) : type === "switch" ? (
        <>
          <path d="M4 25L16 11H56L68 25V47L64 51H8L4 47Z" fill="var(--deep)" />
          <path
            d="M4 25L16 10H56L68 25Z"
            fill="var(--top)"
            stroke="var(--light)"
          />
          <rect x="4" y="25" width="64" height="23" rx="4" fill="var(--main)" />
          <path
            d="M23 17h25m-4-3 5 3-5 3M27 20l-5-3 5-3"
            fill="none"
            stroke="white"
            strokeWidth="2"
          />
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <g key={i}>
              <rect
                x={10 + i * 9}
                y="32"
                width="7"
                height="7"
                rx="1"
                fill="#084655"
              />
              <path
                stroke="#87ffdf"
                strokeWidth="2"
                d={"M" + (11 + i * 9) + " 42h4"}
              />
            </g>
          ))}
        </>
      ) : type === "isp" ? (
        <>
          <path
            d="M19 53a16 16 0 0 1-3-32A21 21 0 0 1 56 24a15 15 0 0 1-2 29Z"
            fill="var(--deep)"
          />
          <path
            d="M19 49a15 15 0 0 1-3-30A21 21 0 0 1 56 22a14 14 0 0 1-2 27Z"
            fill="var(--main)"
            stroke="var(--light)"
          />
          <g stroke="#fff" strokeWidth="2" fill="none">
            <circle cx="36" cy="30" r="12" />
            <ellipse cx="36" cy="30" rx="5" ry="12" />
            <path d="M24 30h24M26 24h20M26 36h20" />
          </g>
        </>
      ) : (
        <>
          <path d="M30 41h12l2 11 9 2v3H19v-3l9-2Z" fill="#7085a0" />
          <rect x="6" y="7" width="60" height="39" rx="5" fill="#30445f" />
          <rect x="10" y="11" width="52" height="30" rx="2" fill="#c5d8f3" />
          <path d="M10 39l40-28h12v30H10Z" fill="#adc9ee" />
          <path
            d="m19 19 5 5-5 5m9 0h9"
            fill="none"
            stroke="#324d73"
            strokeWidth="2.6"
            strokeLinecap="round"
          />
        </>
      )}
    </svg>
  );
}

type DeviceData = {
  status: Health;
  active: boolean;
  visited: boolean;
  checking: boolean;
  cause: boolean;
  target: boolean;
};
type WireData = {
  link: Link;
  health: Health;
  labels: string;
  active: boolean;
  traced: boolean;
};
type DeviceNode = Node<DeviceData, "device">;
type Wire = Edge<WireData, "wire">;
function NodeView({ id, data }: NodeProps<DeviceNode>) {
  return (
    <div
      className={
        "unit " +
        data.status +
        (data.active ? " active" : "") +
        (data.visited ? " visited" : "") +
        (data.checking ? " checking" : "") +
        (data.cause ? " cause" : "") +
        (data.target ? " target" : "")
      }
      title={
        upper(id) +
        " · " +
        titles[data.status] +
        (data.cause ? " · Nghi vấn hàng đầu" : "")
      }
    >
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <DeviceArt id={id} />
      <i className="signal" />
      <b>{upper(id)}</b>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  );
}
function WireView({
  sourceX: x,
  sourceY: y,
  targetX: u,
  targetY: v,
  data,
}: EdgeProps<Wire>) {
  const { link, health, labels, active } = data!;
  const bgp = link.a === "r1:eth4";
  const dx = u - x,
    dy = v - y,
    len = Math.hypot(dx, dy);
  const vertical = Math.abs(dx) < 24;
  const path = "M" + x + " " + y + " L" + u + " " + v;
  function label(text: string, t: number, ox = 0, oy = 0) {
    const w = text.length * 7.35 + 15;
    return (
      <g
        className="wire-label"
        key={t}
        transform={
          "translate(" + (x + dx * t + ox) + " " + (y + dy * t + oy) + ")"
        }
      >
        <rect x={-w / 2} y="-11" width={w} height="22" rx="6" />
        <text textAnchor="middle" y="4">
          {text}
        </text>
      </g>
    );
  }
  return (
    <g
      className={
        "wire " +
        health +
        (bgp ? " bgp" : "") +
        (active ? " active" : "") +
        (data?.traced ? " traced" : "")
      }
    >
      <title>
        {short(link.a)} ↔ {short(link.b)} · {link.subnet}
      </title>
      <BaseEdge path={path} interactionWidth={22} />
      {len > 144 &&
        labels === "subnet" &&
        label(link.subnet, 0.5, 0, vertical ? 12 : 0)}
      {labels === "ports" &&
        len > 150 &&
        [link.a, link.b].map((end, i) =>
          label(end.split(":")[1], i === 0 ? 0.31 : 0.69, vertical ? 36 : 0, 0),
        )}
      {bgp && labels !== "ports" && len > 175 && (
        <text
          className="bgp-name"
          textAnchor="middle"
          x={(x + u) / 2}
          y={(y + v) / 2 - 20}
        >
          eBGP
        </text>
      )}
    </g>
  );
}
const nodeTypes = { device: NodeView },
  edgeTypes = { wire: WireView };
type Props = {
  config: Config;
  frame: Frame;
  selected: string;
  edge: number;
  choose: (id: string) => void;
  wire: (i: number) => void;
  target?: string;
  visited: string[];
  checking?: string[];
  cause?: string;
  traced?: number[];
};
function Canvas({
  config: c,
  frame: f,
  selected,
  edge,
  choose,
  wire,
  target,
  visited,
  checking,
  cause,
  traced,
}: Props) {
  const [labels, setLabels] = useState("subnet");
  const [menu, setMenu] = useState(false);
  const [expanded, expand] = useState(false);
  const [zoom, setZoom] = useState(100);
  const [nodes, setNodes, onNodesChange] = useNodesState<DeviceNode>([]);
  const { fitView, zoomIn, zoomOut } = useReactFlow();
  const container = useRef<HTMLDivElement>(null);
  const fit = useCallback(() => {
    void fitView({ padding: 0.09, duration: 190, maxZoom: 1.38 });
  }, [fitView]);
  useOnViewportChange({ onChange: (v) => setZoom(Math.round(v.zoom * 100)) });
  const update = useCallback(
    (old: DeviceNode[]) =>
      Object.keys(c.nodes).map((id): DeviceNode => {
        const [x, y] = coords[id];
        return {
          position: { x: x - 35, y: y - 32 },
          ...old.find((n) => n.id === id),
          id,
          type: "device",
          ariaLabel: upper(id) + " " + titles[deviceState(c, f, id)],
          data: {
            active: id === selected && edge < 0,
            visited: visited.includes(id),
            checking: !!checking?.includes(id),
            cause: cause === id,
            target: id === target,
            status: deviceState(c, f, id),
          },
        };
      }),
    [c, f, selected, edge, target, visited, checking, cause],
  );
  useEffect(() => setNodes(update), [update, setNodes]);
  useEffect(() => {
    let timer: number;
    const observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = window.setTimeout(fit, 100);
    });
    observer.observe(container.current!);
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") expand(false);
    };
    document.addEventListener("keydown", key);
    return () => {
      observer.disconnect();
      clearTimeout(timer);
      document.removeEventListener("keydown", key);
    };
  }, [fit]);
  const edges: Wire[] = c.links.map((link, i) => ({
    id: String(i),
    type: "wire",
    source: link.a.split(":")[0],
    target: link.b.split(":")[0],
    ariaLabel: short(link.a) + " ↔ " + short(link.b),
    data: {
      link,
      labels,
      health: linkState(link, f),
      active: edge === i,
      traced: !!traced?.includes(i),
    },
  }));
  return (
    <div ref={container} className={"canvas" + (expanded ? " expanded" : "")}>
      <div className="map-options">
        <button
          className="boxbtn"
          aria-expanded={menu}
          onClick={() => setMenu(!menu)}
        >
          <Settings2 /> Hiển thị
        </button>
        <button
          className="boxbtn"
          title={expanded ? "Thu nhỏ" : "Toàn màn hình"}
          onClick={() => expand(!expanded)}
        >
          {expanded ? <Minimize2 /> : <Maximize2 />}
        </button>
        {menu && (
          <div className="popover">
            {[
              ["subnet", "Địa chỉ mạng"],
              ["ports", "Tên cổng"],
              ["none", "Ẩn nhãn"],
            ].map(([v, t]) => (
              <button
                key={v}
                onClick={() => {
                  setLabels(v);
                  setMenu(false);
                }}
              >
                {t}
                {labels === v && <Check />}
              </button>
            ))}
          </div>
        )}
      </div>
      <ReactFlow<DeviceNode, Wire>
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        onPaneClick={() => setMenu(false)}
        onNodeClick={(_, n) => choose(n.id)}
        onEdgeClick={(_, e) => wire(Number(e.id))}
        nodesConnectable={false}
        elementsSelectable={false}
        deleteKeyCode={null}
        minZoom={0.23}
        maxZoom={2.2}
        zoomOnDoubleClick={false}
        preventScrolling={false}
        defaultEdgeOptions={{ focusable: true }}
        fitView
        fitViewOptions={{ padding: 0.09, maxZoom: 1.38 }}
      >
        <Background
          variant={BackgroundVariant.Dots}
          color="var(--dots)"
          gap={19}
          size={1.2}
        />
      </ReactFlow>
      <div className="map-zoom">
        <button title="Thu nhỏ sơ đồ" onClick={() => zoomOut()}>
          <Minus />
        </button>
        <span>{zoom}%</span>
        <button title="Phóng to" onClick={() => zoomIn()}>
          <Plus />
        </button>
        <button title="Vừa khung" onClick={fit}>
          <Scan />
        </button>
        <button
          title="Đặt lại bố cục"
          onClick={() => {
            setNodes(update([]));
            requestAnimationFrame(fit);
          }}
        >
          <RotateCcw />
        </button>
      </div>
      <div className="legend">
        <span>Hoạt động</span>
        <span>Cảnh báo</span>
        <span>Mất kết nối</span>
      </div>
    </div>
  );
}
export function Network(props: Props) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}
