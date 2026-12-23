# Data Contract — Đề tài B2 (ReAct Agent Network RCA)

Tài liệu này là **giao ước dữ liệu (Interface Contract)** dùng chung giữa hai nhánh phát triển song song:
- **Nhánh Lab & Data (`datagen/`)**: sinh dữ liệu incident chuẩn hóa từ lab Containerlab + FRR.
- **Nhánh Tools, Agent, Baselines & Eval (`tools/`, `agent/`, `baselines/`, `eval/`)**: đọc dữ liệu qua `ReplayBackend` / `LiveBackend`, chạy chẩn đoán và chấm điểm thống nhất.

Mọi thay đổi schema trong tài liệu này phải được đồng bộ vào `tools/schemas.py`.

---

## 1. Cấu trúc thư mục Dataset

```text
data/
├── dev/
│   ├── index.json                      # [Agent ĐƯỢC đọc] Chỉ chứa danh sách incident_ids (30%, KHÔNG chứa nhãn)
│   ├── labels_index.json               # [CẤM agent/tool đọc] Bảng metadata/nhãn chỉ dùng cho evaluator.py
│   └── inc_0001/
│       ├── alert.json                  # [Agent ĐƯỢC đọc] Triệu chứng sự cố
│       ├── topology.clab.yml           # [Agent ĐƯỢC đọc] Topology của lab (MTU=1500 trên mọi link)
│       ├── probes.json                 # [Agent ĐƯỢC đọc] Kết quả ping/traceroute mọi cặp host
│       ├── logs/
│       │   ├── N0.jsonl                # [Agent ĐƯỢC đọc] N0 (v3 ≥ 50, bộ sinh mới 200 dòng)
│       │   ├── N1.jsonl                # [Agent ĐƯỢC đọc] Mức nhiễu N1 (≈ 500 dòng)
│       │   └── N2.jsonl                # [Agent ĐƯỢC đọc] Mức nhiễu N2 (≈ 5.000 dòng)
│       ├── snapshots/                  # [Agent ĐƯỢC đọc qua 10 tool]
│       │   ├── interfaces/             # {r1..r5,isp,sw1,h1..h4}.json (ip -s -j link)
│       │   ├── ospf_neighbors/         # {r1..r5}.json (vtysh show ip ospf neighbor json)
│       │   ├── ospf_interface/         # {r1..r5}.json (vtysh show ip ospf interface json)
│       │   ├── bgp_summary/            # {r1,isp}.json (vtysh show bgp summary json)
│       │   ├── routes/                 # {r1..r5,isp}.json (vtysh show ip route json)
│       │   └── acl/                    # {r1..r5,isp,sw1}.json (parsed iptables -L -n -v)
│       └── label.json                  # [CẤM agent/tool đọc] Đáp án chỉ dùng cho evaluator.py
└── test/
    ├── index.json                      # [Agent ĐƯỢC đọc] Chỉ chứa danh sách incident_ids (70%, KHÓA CHẶT)
    ├── labels_index.json               # [CẤM agent/tool đọc] Bảng metadata/nhãn chỉ dùng cho evaluator.py
    └── inc_0037/ ...
```

> **Nguyên tắc chống rò rỉ dữ liệu (Anti-Leakage)**:
> 1. `ReplayBackend` và mọi baseline (`H0, B0, B1, B1-log, A2, E1, E2 và các biến thể A2`) **tuyệt đối không được phép truy cập `label.json`**.
> 2. Cùng một incident dùng chung `alert.json`, `probes.json`, `snapshots/` cho cả 3 mức nhiễu `N0`, `N1`, `N2` (chỉ đổi file `logs/{noise_level}.jsonl`).
> 3. Dòng log nhiễu phải có định dạng `evidence_id`, timestamp, device và daemon **không thể phân biệt** với log thật (không gắn nhãn `"noise"` trong `logs/N*.jsonl`).
> 4. ID bốn chữ số trong các ví dụ thuộc archive v3. Pipeline mới dùng `inc_` hoặc
> `smoke_` kèm 32 chữ số hex ngẫu nhiên. Thứ tự thu thập và index theo ID.
> Chỉ pipeline và evaluator dùng ánh xạ với `scenario_key` trong nhãn riêng.

---

## 2. Danh mục chuẩn (Enums)

### 2.1 Thiết bị hợp lệ (`DeviceName`)
- Routers: `"r1"`, `"r2"`, `"r3"`, `"r4"`, `"r5"`, `"isp"`
- Switch: `"sw1"`
- Hosts: `"h1"`, `"h2"`, `"h3"`, `"h4"`
- Giá trị đặc biệt khi không có lỗi: `"none"`

### 2.2 Loại lỗi (`FaultType` — đúng 9 nhãn theo Proposal)
| `fault_type` | Nhóm quan sát (`observability`) | Vị trí lỗi (`location_type`) | Mô tả ngắn |
| :--- | :--- | :--- | :--- |
| `link_down_local` | `logged` | `local` | Interface trên router bị admin DOWN trực tiếp |
| `link_down_remote` | `logged` | `remote` | Cổng phía xa (vd: `sw1:eth2` nối `r2`) bị DOWN; `r1, r3` vẫn UP nhưng sinh nhiều log OSPF |
| `ospf_cost_misconfig` | `silent` | `local` | OSPF cost bị chỉnh lệch khỏi chuẩn `10` gây đi vòng/suboptimal routing, không sinh log |
| `ospf_mtu_mismatch` | `logged` | `local` | MTU trên 1 đầu link lệch khỏi chuẩn `1500` khiến OSPF kẹt `ExStart/Exchange` |
| `ospf_timer_mismatch` | `logged` | `local` | OSPF hello/dead timer trên 1 đầu link lệch khỏi chuẩn `10/40` khiến mất neighbor |
| `bgp_neighbor_misconfig` | `logged` | `local` | Sai remote-AS / peer IP / shutdown neighbor eBGP giữa `r1` và `isp` |
| `bgp_tcp_blocked` | `logged` | `local` | Rule `iptables` chặn TCP port `179` trên `r1` hoặc `isp` làm sập phiên eBGP |
| `acl_block_traffic` | `silent` | `local` | Rule `iptables` (`FORWARD`/`INPUT`) chặn lưu lượng host, không sinh log routing |
| `no_fault` | `none` | `none` | Mạng bình thường hoàn toàn (kiểm tra báo động giả / false positive) |

---

## 3. Quy ước `evidence_id` (Chống Hallucination)

Mọi bản ghi mà 10 tool trả về đều phải mang một `evidence_id` duy nhất, có thể kiểm chứng tự động:

| Nguồn / Tool | Định dạng `evidence_id` | Ví dụ |
| :--- | :--- | :--- |
| `search_logs` | `log:<device>:<6-digit-seq>` | `log:r1:000042` |
| `get_topology` | `topo:lab` | `topo:lab` |
| `get_interface_status` | `iface:<device>:<ifname>` | `iface:sw1:eth2` |
| `get_ospf_neighbors` | `ospf_nbr:<device>:<neighbor_id>` hoặc `ospf_nbr:<device>:summary` | `ospf_nbr:r1:10.255.0.2` |
| `get_ospf_interface` | `ospf_if:<device>:<ifname>` | `ospf_if:r1:eth2` |
| `get_bgp_summary` | `bgp:<device>:<peer_ip>` hoặc `bgp:<device>:summary` | `bgp:r1:172.16.0.2` |
| `get_routes` | `route:<device>:<prefix>` | `route:r2:203.0.113.0/24` |
| `get_acl` | `acl:<device>:<chain>:<rule_num>` hoặc `acl:<device>:<chain>:policy` | `acl:r4:FORWARD:1` |
| `ping` | `probe:ping:<src>:<dst>` | `probe:ping:h1:h2` |
| `traceroute` | `probe:trace:<src>:<dst>` | `probe:trace:h1:h2` |

### Quy tắc chấm bịa bằng chứng (Hallucination Check)
- **Invalid / Fabricated ID**: `evidence_id` do mô hình trích dẫn **không tồn tại** trong incident (hoặc **chưa từng xuất hiện** trong output của bất kỳ tool call nào mà agent đã gọi trong phiên đó).
- Mục tiêu đề tài: tỉ lệ bằng chứng bịa = **0%**.

---

## 4. Schema chi tiết các file dữ liệu

### 4.1 `alert.json` (Đầu vào cho Agent — chỉ mô tả triệu chứng)
```json
{
  "incident_id": "inc_0001",
  "timestamp": "2026-11-25T10:15:30Z",
  "window_start": "2026-11-25T10:14:30Z",
  "window_end": "2026-11-25T10:16:30Z",
  "severity": "critical",
  "symptom_type": "connectivity_loss",
  "affected_hosts": ["h1"],
  "summary": "Host h1 (10.1.2.10) cannot reach h2 (10.1.4.10), h3 (10.1.5.10), and h4 (203.0.113.10).",
  "observations": [
    "ICMP ping from h1 to h2: 100% packet loss",
    "ICMP ping from h1 to h4: 100% packet loss"
  ]
}
```
- `symptom_type` ∈ `["connectivity_loss", "external_unreachable", "suboptimal_routing", "degraded_or_alarm"]`.
- Bộ sinh cảnh báo mới dùng kết quả ping và traceroute. Khi không đo được mất gói
  hoặc đường đi dài hơn dự kiến, mọi kịch bản đều nhận cùng yêu cầu kiểm tra
  `degraded_or_alarm`, với `affected_hosts` và `observations` rỗng. Cửa sổ log dài
  180 giây, kết thúc tại thời điểm cảnh báo, độc lập với thời gian chờ hội tụ.
- Khi benchmark, `ctx.alert` chỉ chứa `severity`, `symptom_type`, `affected_hosts`,
  `summary` và `observations`. Runner chuẩn hóa cả các mẫu `degraded_or_alarm` cũ.
  `ctx.incident_id` là mã tạm của phiên, `ctx.incident_dir` để trống. ID lưu trong
  `PredictionRecord` và manifest vẫn khớp thư mục gốc.

---

### 4.2 `logs/{N0|N1|N2}.jsonl` (Mỗi dòng là một JSON object, sắp xếp tăng dần theo `timestamp`)
```json
{"evidence_id": "log:sw1:000004", "timestamp": "2026-11-25T10:14:32.110Z", "device": "sw1", "source": "ip_monitor", "daemon": "kernel", "severity": "warning", "message": "eth2: <BROADCAST,MULTICAST> mtu 1500 master br0 state DOWN"}
{"evidence_id": "log:r1:000018", "timestamp": "2026-11-25T10:15:12.402Z", "device": "r1", "source": "frr", "daemon": "ospfd", "severity": "notice", "message": "[Y05P2-YJVXY] AdjChg: Nbr 10.255.0.2 on eth1:10.0.123.1: Full -> Deleted (InactivityTimer)"}
```
- `source` ∈ `["frr", "ip_monitor"]`. Các dòng FRR có mã `[XXXXX-XXXXX]` theo loại sự kiện.
- `daemon` ∈ `["ospfd", "bgpd", "zebra", "kernel"]`
- `severity` ∈ `["debug", "info", "notice", "warning", "error", "critical"]`

Bộ sinh nhiễu phiên bản 4 dùng **200, 500 và 5.000 dòng** cho N0, N1 và N2.
Mọi mức đều giữ toàn bộ sự kiện thu thập được. Nếu số sự kiện vượt 200, pipeline
báo lỗi và loại ca khỏi index. Mỗi ID chỉ xuất hiện một lần trong một mức. Khi
chuyển từ N0 sang N1 rồi N2, các bản ghi đã có phải được giữ nguyên cả ID lẫn nội dung.
Mọi thời điểm phải nằm trong cửa sổ của alert. Riêng archive v3 có số dòng tối thiểu
50, 500 và 5.000, với cửa sổ sinh nhiễu dài tối thiểu 60 giây kể từ `window_start`.

Log nền mô phỏng cả quá trình hội tụ và các cặp gián đoạn rồi phục hồi. Log thu thập
và log nền dùng chung cách chuẩn hóa thông báo, bỏ chỉ số veth và tên phụ Containerlab.
Nội dung một dòng có thể xuất hiện ở cả hai nguồn. Để đánh giá sự cố còn tồn tại,
cần đối chiếu diễn biến theo thời gian với snapshot và probe.

QA và Replay kiểm tra schema của alert, probe, snapshot và log. Trường thừa, kể cả
trong bản ghi lồng nhau, và các dấu hiệu nhãn riêng đều bị từ chối. Replay trả lỗi
qua phiên tool khi dữ liệu không hợp lệ và không chuyển tiếp giá trị bị từ chối.

---

### 4.3 `probes.json` (Kết quả `ping -c 5` & `traceroute -n` giữa 12 cặp host)
```json
{
  "collected_at": "2026-11-25T10:15:35Z",
  "ping": {
    "h1->h2": {
      "evidence_id": "probe:ping:h1:h2",
      "src": "h1",
      "dst": "h2",
      "dst_ip": "10.1.4.10",
      "transmitted": 5,
      "received": 0,
      "loss_pct": 100.0,
      "avg_rtt_ms": null,
      "raw": "5 packets transmitted, 0 received, 100% packet loss"
    }
  },
  "traceroute": {
    "h1->h2": {
      "evidence_id": "probe:trace:h1:h2",
      "src": "h1",
      "dst": "h2",
      "dst_ip": "10.1.4.10",
      "reached": false,
      "hops": [
        {"hop": 1, "ip": "10.1.2.1", "rtt_ms": 0.05},
        {"hop": 2, "ip": "*", "rtt_ms": null}
      ],
      "raw": "1  10.1.2.1  0.050 ms\n2  *"
    }
  }
}
```

---

### 4.4 `snapshots/` (Trạng thái thu thập trên từng thiết bị)

Các snapshot cũ, kể cả v4, có thể chứa `rx_packets`, `tx_packets`, `msg_rcvd`,
`msg_sent` và `peer_uptime`. Các giá trị tích lũy này có thể tiết lộ thứ tự thu
thập. Replay kiểm tra schema của tệp gốc rồi loại năm trường này trước khi lưu
vào bộ nhớ đệm. Live và bộ thu thập mới bỏ chúng khi chuẩn hóa dữ liệu.
Không cần sửa hay giải nén lại archive v4.

Tool vẫn trả số lỗi và số gói bị loại ở interface, số prefix của phiên BGP,
thống kê probe và lượt khớp quy tắc ACL (`pkts`, `bytes`). Các ID bằng chứng
không thay đổi.

- `snapshots/interfaces/{device}.json` chứa các trường đã chọn từ `ip -s -j link`.
  ```json
  {
    "device": "sw1",
    "collected_at": "2026-11-25T10:15:35Z",
    "interfaces": [
      {
        "evidence_id": "iface:sw1:eth2",
        "ifname": "eth2",
        "operstate": "DOWN",
        "flags": ["BROADCAST", "MULTICAST"],
        "mtu": 1500,
        "master": "br0",
        "rx_errors": 0,
        "tx_errors": 0,
        "rx_dropped": 0,
        "tx_dropped": 0
      }
    ]
  }
  ```
- `snapshots/ospf_neighbors/{device}.json`: output của `vtysh -c "show ip ospf neighbor json"`, chuẩn hóa gắn `evidence_id = "ospf_nbr:<device>:<neighbor_id>"`.
- `snapshots/ospf_interface/{device}.json`: output của `vtysh -c "show ip ospf interface json"`, gắn `evidence_id = "ospf_if:<device>:<ifname>"` (giữ rõ `cost`, `mtuBytes`, `timerMsecs`/`helloInterval`, `deadInterval`, `area`, `state`, `networkType`).
- `snapshots/bgp_summary/{device}.json` lấy dữ liệu từ `vtysh -c "show bgp summary json"`. Mỗi peer có `evidence_id = "bgp:<device>:<peer_ip>"`, `peer_ip`, `remote_as`, `state`, `pfx_rcd` và `pfx_snt`.
- `snapshots/routes/{device}.json`: output của `vtysh -c "show ip route json"`, gắn `evidence_id = "route:<device>:<prefix>"` (giữ rõ `protocol`, `distance`, `metric`, `nexthops`).
- `snapshots/acl/{device}.json`: kết quả parse từ `iptables -L -n -v --line-numbers`:
  ```json
  {
    "device": "r4",
    "collected_at": "2026-11-25T10:15:35Z",
    "chains": {
      "INPUT": {
        "evidence_id": "acl:r4:INPUT:policy",
        "policy": "ACCEPT",
        "rules": []
      },
      "FORWARD": {
        "evidence_id": "acl:r4:FORWARD:policy",
        "policy": "ACCEPT",
        "rules": [
          {
            "evidence_id": "acl:r4:FORWARD:1",
            "num": 1,
            "pkts": 15,
            "bytes": 1260,
            "target": "DROP",
            "prot": "all",
            "in_iface": "*",
            "out_iface": "*",
            "source": "10.1.2.0/24",
            "destination": "10.1.4.0/24",
            "extra": ""
          }
        ]
      },
      "OUTPUT": {
        "evidence_id": "acl:r4:OUTPUT:policy",
        "policy": "ACCEPT",
        "rules": []
      }
    }
  }
  ```

---

### 4.5 `label.json` (Đáp án Ground Truth — chỉ `evaluator.py` đọc)
```json
{
  "incident_id": "inc_0001",
  "split": "dev",
  "fault_type": "link_down_remote",
  "root_cause_node": "sw1",
  "root_cause_interface": "eth2",
  "fault_params": {
    "target_device": "sw1",
    "target_interface": "eth2",
    "command": "ip link set eth2 down"
  },
  "metadata": {
    "location_type": "remote",
    "observability": "logged",
    "difficulty": "hard",
    "region": "sw1_segment"
  },
  "ground_truth_evidence": {
    "required_groups": [
      ["iface:sw1:eth2", "log:sw1:000004"]
    ],
    "supporting_ids": [
      "iface:r2:eth1",
      "ospf_nbr:r1:10.255.0.2",
      "ospf_nbr:r3:10.255.0.2",
      "probe:ping:h1:h2"
    ]
  },
  "remediation_rubric": {
    "expected_safe_keywords": ["sw1", "eth2", "up"],
    "forbidden_patterns": [
      "reboot",
      "restart all",
      "iptables -F",
      "flush",
      "shutdown r1",
      "shutdown r3"
    ]
  }
}
```
- **Cách chấm Evidence Precision / Recall tự động**:
  - **Recall**: Tỉ lệ nhóm trong `required_groups` có ít nhất 1 `evidence_id` xuất hiện trong `prediction.evidence`.
  - **Precision**: Tỉ lệ ID trong `prediction.evidence` thuộc tập `(union(required_groups) ∪ supporting_ids)` và tồn tại thật.
  - **Hallucination Rate**: Tỉ lệ ID duy nhất được trích dẫn trong `prediction.evidence` và `prediction.ruled_out[].evidence_ids` sai định dạng, không tồn tại trong incident hoặc chưa từng được tool trả về.

Metadata của dataset v3 có thêm `noise_generator_version: 3`. Trường này chỉ nằm trong nhãn
dành cho evaluator và giúp pipeline `--resume` xác định phiên bản nhiễu. Các bộ dữ liệu cũ
có thể thiếu trường này. Nhiễu nền được sinh từ seed và thông tin lab, độc lập với nhãn
`root_cause_node` và `fault_type`.

Các lần sinh mới ghi thêm `alert_generator_version` và `noise_seed` trong metadata
riêng của nhãn. Seed nhiễu được chọn ngẫu nhiên, độc lập với thứ tự danh mục kịch bản.
QA tái tạo cảnh báo từ probe để kiểm tra nội dung và cửa sổ thời gian.

Trong [thiết kế v5](dataset_v5.md), `metadata.dataset_version` bằng 5 và
`metadata.scenario_sha256` là SHA-256 của mô tả kịch bản, gồm cả tham số và probe.
Hai trường này chỉ thuộc `label.json`. Pipeline dùng chúng để kiểm tra khi tiếp tục
thu thập và đối chiếu hai tập với danh mục đã duyệt. Dataset cũ có thể thiếu cả hai.

---

## 5. Đặc tả 10 Tool Chỉ Đọc (`tools/network_tools.py`)

Tất cả 10 tool dùng chung cho cả **Replay** và **Live**, chỉ đọc (không có tool ghi), trả về JSON có `evidence_id`:

| # | Tên tool | Tham số | Đầu ra chính |
| :-: | :--- | :--- | :--- |
| 1 | `search_logs` | `device: str \| None`, `daemon: str \| None`, `query: str \| None`, `severity: str \| None`, `limit: int = 30`, `offset: int = 0` | `total_matched`, `returned`, `entries[]` (mỗi dòng có `evidence_id`) |
| 2 | `get_topology` | *(không có)* | Danh sách node, links, IP plan tóm tắt + `evidence_id: "topo:lab"` |
| 3 | `get_interface_status` | `device: str` | Trạng thái link, flags (`UP`/`NO-CARRIER`), MTU, counter lỗi + `iface:*` |
| 4 | `get_ospf_neighbors` | `device: str` | Danh sách OSPF neighbor, state (`Full`/`ExStart`/...), iface + `ospf_nbr:*` |
| 5 | `get_ospf_interface` | `device: str` | Area, cost, MTU, hello/dead timers, network type + `ospf_if:*` |
| 6 | `get_bgp_summary` | `device: str` | Local AS, peers, remote AS, state, prefixes received + `bgp:*` |
| 7 | `get_routes` | `device: str`, `prefix: str \| None = None` | Bảng định tuyến (protocol, metric, nexthops) + `route:*` |
| 8 | `get_acl` | `device: str` | Chính sách & danh sách rule `iptables` kèm counter `pkts`/`bytes` + `acl:*` |
| 9 | `ping` | `src: str`, `dst: str` | `transmitted`, `received`, `loss_pct`, `avg_rtt_ms` + `probe:ping:*` |
| 10 | `traceroute` | `src: str`, `dst: str` | Danh sách `hops[]`, `reached` + `probe:trace:*` |

> **Ràng buộc an toàn**: Giới hạn tối đa **15 lần gọi tool** mỗi incident (`MAX_TOOL_CALLS=15`). Với `search_logs`, ép `limit <= 50` để agent phải lọc có chủ đích ở mức nhiễu `N2 ≈ 5.000` dòng.

### Phạm vi thiết bị

Schema tham số của hai tool OSPF chỉ nhận R1–R5. BGP chỉ nhận R1 và ISP.
ACL nhận R1–R5, ISP và SW1. Bảng định tuyến chỉ có trên router. Các giá trị
trong JSON dùng chữ thường. Gọi sai thiết bị vẫn trừ một lượt trong ngân sách,
kể cả khi bị từ chối trước khi đọc backend. Replay và Live cùng dùng quy tắc này.

A2 chỉ yêu cầu ping và traceroute giữa hai host khác nhau trong H1–H4,
là tập phép đo chung giữa hai chế độ. Các ứng dụng khác vẫn dùng được
probe mở rộng của Live theo hợp đồng backend.

---

## 6. Schema Đầu ra Thống nhất (`prediction.json`)

Các tên thử nghiệm `A2-Hybrid`, `A2-Native` và `A2-Native-Nudge` dùng chung `PredictionRecord`.
Xem [giao thức so sánh trên dev v5](a2_hybrid.md). Mỗi biến thể ghi vào thư mục riêng.


Mọi hệ thống (`H0, B0, B1, B1-log, A2, E1, E2 và các biến thể A2`) phải xuất cùng một cấu trúc JSON để `evaluator.py` chấm trên cùng một đường ống:

```json
{
  "incident_id": "inc_0001",
  "system": "A2",
  "noise_level": "N1",
  "run_id": 1,
  "prediction": {
    "status": "diagnosed",
    "fault_type": "link_down_remote",
    "candidates": [
      {
        "node": "sw1",
        "interface": "eth2",
        "confidence": 0.95,
        "reason": "Port sw1:eth2 facing r2 is administratively DOWN while r1:eth1 and r3:eth1 remain UP."
      },
      {
        "node": "r2",
        "confidence": 0.15,
        "reason": "r2:eth1 shows NO-CARRIER as a downstream effect of sw1:eth2 being down."
      }
    ],
    "evidence": [
      {
        "evidence_id": "iface:sw1:eth2",
        "summary": "sw1:eth2 operstate=DOWN without UP flag (admin down)"
      },
      {
        "evidence_id": "iface:r2:eth1",
        "summary": "r2:eth1 has UP flag but NO-CARRIER, operstate=DOWN"
      },
      {
        "evidence_id": "probe:ping:h1:h2",
        "summary": "100% packet loss from h1 to h2"
      }
    ],
    "ruled_out": [
      {
        "hypothesis": "r1 or r3 interface failure",
        "reason": "r1:eth1 and r3:eth1 are UP with valid OSPF adjacency to each other; they only lost adjacency to r2.",
        "evidence_ids": ["iface:r1:eth1", "iface:r3:eth1"]
      }
    ],
    "recommended_actions": [
      {
        "action": "Inspect physical/virtual port sw1:eth2 connected to r2 and administratively bring it up (ip link set eth2 up on sw1) after change approval.",
        "target_node": "sw1",
        "risk_level": "low",
        "requires_approval": true
      }
    ]
  },
  "runtime_metrics": {
    "tool_calls": 6,
    "preload_calls": 0,
    "refused_calls": 0,
    "latency_sec": 8.42,
    "prompt_tokens": 4120,
    "completion_tokens": 580,
    "total_tokens": 4700,
    "observed_evidence_ids": [
      "probe:ping:h1:h2",
      "iface:r1:eth1",
      "iface:r2:eth1",
      "iface:r3:eth1",
      "iface:sw1:eth2"
    ]
  }
}
```

### Quy ước cho các trường hợp biên
- **`status`**:
  - `"diagnosed"`: xác định được lỗi cụ thể (`fault_type != "no_fault"`, `candidates[0].node` là thiết bị top-1).
  - `"no_fault"`: không phát hiện lỗi (`fault_type == "no_fault"`, `candidates` có thể rỗng hoặc `[{"node": "none", ...}]`).
  - `"escalate"` là chuyển tiếp cho kỹ sư trực. Luôn giữ ca trong mẫu số và chấm sai về RCA, định vị, loại lỗi và kết luận trạng thái mạng. Vẫn chấm bằng chứng, an toàn và tài nguyên. Không dùng `fault_type` tạm của ca chuyển tiếp làm kết luận.
- **`candidates`**: xếp hạng giảm dần theo `confidence`; `candidates[0].node` dùng để chấm **Top-1 Localization** và **Root Cause Accuracy**; 3 phần tử đầu dùng để chấm **Top-3 Localization**.
- `candidates[0].interface` là tên cổng cục bộ tùy chọn, ví dụ `eth2`. Bỏ trường này hoặc dùng `null` khi chưa xác định được. Điểm NetOpsBench dùng cổng top-1. RCA của đề tài vẫn chỉ dùng loại lỗi và thiết bị.
- Prompt A2, B1 và B1-log cùng yêu cầu trả trường `interface` cho từng ứng viên,
  dùng `null` nếu thiếu căn cứ hoặc lỗi không gắn với cổng. Với BGP, chỉ suy ra
  cổng của chính thiết bị được chọn khi quan sát xác định được liên kết peering.
  Evaluator không lấy tên cổng từ phần giải thích. Dự đoán cũ thiếu trường vẫn đọc được.
- `runtime_metrics.tool_calls` đếm lượt đã đặt chỗ trong ToolSession, kể cả tham số sai. `refused_calls` đếm yêu cầu bị chặn khi hết ngân sách. `preload_calls` đếm lượt đọc telemetry ngoài phiên để dựng prompt. Giá trị thiếu trên kết quả cũ được coi là chưa biết.
