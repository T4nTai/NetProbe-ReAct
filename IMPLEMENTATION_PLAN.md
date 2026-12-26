# Kế hoạch triển khai Dự án — Đề tài B2: ReAct Agent định vị nguyên nhân sự cố mạng

Kế hoạch này cụ thể hóa proposal [Group1_B2_Proposal.pdf](Group1_B2_Proposal.pdf) thành lộ trình kỹ thuật rõ ràng, đảm bảo tiến độ, tính công bằng thực nghiệm và khả năng demo thực tế.

> [!NOTE]
> **Cập nhật 24/12/2026**: dataset chính thức chuyển sang **v5** và **A2 chính thức là `agent.graph.ReActAgent`**. Xem [mục 4](#4-trạng-thái-hiện-tại--quyết-định-đã-chốt-24122026) để biết trạng thái và các việc còn lại.

---

## 1. Kiến trúc & Cấu trúc thư mục dự án đề xuất

```text
Big-Project/
├── lab/                          # Hạ tầng Containerlab + FRRouting
│   ├── topology.clab.yml         # 6 router FRR (R1-R5, ISP), 1 switch SW1, 4 host
│   ├── configs/                  # Cấu hình chuẩn ban đầu (FRR, IP, OSPF cost, BGP)
│   └── scripts/                  # deploy.sh, reset_lab.sh, health_check.sh
├── datagen/                      # Pipeline gieo lỗi & sinh dataset
│   ├── injectors/                # 9 module gieo lỗi (bao gồm no_fault)
│   ├── noise_gen.py              # Sinh log nhiễu 3 mức (v5: N0=200, N1=500, N2=5000 dòng)
│   ├── collector.py              # Thu thập logs, vtysh, ip link, iptables, probes
│   ├── alert_gen.py              # Sinh alert.json theo triệu chứng người dùng
│   └── generate_dataset.py       # Chạy batch, gắn evidence_id, chia 30% dev / 70% test
├── tools/                        # 10 tool chỉ đọc (dùng chung cho mọi agent/baseline)
│   ├── schemas.py                # Pydantic schema cho input/output & evidence ID
│   ├── replay_backend.py         # Đọc từ snapshot/probe đã lưu (đánh giá)
│   ├── live_backend.py           # Chạy lệnh thật qua docker exec (demo)
│   └── network_tools.py          # 10 tool chuẩn hóa (search_logs, get_topology, ...)
├── baselines/                    # Đối chứng nội bộ & đối chứng ngoài
│   ├── h0_hot_device.py          # H0: thiết bị nhiều log bất thường nhất
│   ├── b0_playbook.py            # B0: cây quyết định cố định
│   ├── b1_single_shot.py         # B1 & B1-log: LLM đọc toàn bộ một lần
│   └── e2_static_analyzer.py     # E2: Batfish-Static / phân tích tĩnh cấu hình
├── agent/                        # Hệ thống đề xuất (A2)
│   ├── prompts.py                # System prompt bối cảnh lab (topology, IP, cost chuẩn)
│   ├── graph.py                  # LangGraph ReAct (Thought → Action → Observation), kiểm tra ≤15 calls & evidence ID
│   ├── llm.py                    # Client LLM dùng chung (OpenAI-compatible, cấu hình qua .env)
│   └── e1_nika.py                # E1: tái triển khai NIKA-ReAct (đối chứng ngoài)
├── eval/                         # Đánh giá thống nhất
│   ├── evaluator.py              # Chấm Accuracy, NIKA 3-tier, NetOpsBench, Safety
│   ├── run_benchmark.py          # Chạy batch 7 cấu hình × 3 runs (N1) × N0/N1/N2, --workers/--resume
│   └── report_plots.py           # Xuất bảng kết quả, confusion matrix, biểu đồ
├── demo/                         # Giao diện/CLI demo chế độ Live & Replay
└── data/                         # Dataset sinh ra (dev/, test/) — gitignore nếu nặng
```

---

## 2. Lộ trình triển khai (6 Giai đoạn)

```mermaid
flowchart LR
    P1["GĐ 1: Dựng Lab\n(Containerlab + FRR)"] --> P2["GĐ 2: Sinh Dataset\n(9 lỗi + N0/N1/N2)"]
    P2 --> P3["GĐ 3: 10 Tools\n& Evaluator"]
    P3 --> P4["GĐ 4: Baselines nội bộ\n& Agent A2"]
    P4 --> P5["GĐ 5: Đối chứng ngoài\n(E1 & E2)"]
    P5 --> P6["GĐ 6: Benchmark,\nPhân tích & Demo Live"]
```

### Giai đoạn 1: Dựng Lab & Chuẩn hóa Baseline mạng (Tuần 1–2)
**Mục tiêu**: Có môi trường lab chạy ổn định, tái tạo nhanh trạng thái sạch.
- Thiết lập môi trường chạy Containerlab (Linux VM hoặc WSL2 trên Windows + Docker).
- Thiết kế và triển khai `topology.clab.yml`:
  - 6 router FRR (`R1–R5`, `ISP`), 1 Linux bridge (`SW1`), 4 host (`H1–H4`).
  - Vùng 1: segment `SW1` (`R1, R2, R3`) chỉ có 1 đường; Vùng 2: tam giác `R1–R4–R5` có đường dự phòng.
  - OSPF area 0 (AS 65001) giữa `R1–R5`; eBGP giữa `R1–ISP` (AS 65100).
- Tài liệu hóa **bản thiết kế chuẩn** (IP plan, OSPF cost/MTU/timer chuẩn, BGP ASN/peer) để dùng làm bối cảnh cho system prompt.
- Viết `health_check.sh` (verify hội tụ OSPF/BGP và `ping` thông suốt mọi cặp host) và `reset_lab.sh`.

> [!TIP]
> **Mốc nghiệm thu GĐ 1**: Chạy `deploy.sh` → mọi host ping nhau 100%, bảng định tuyến đúng thiết kế; `reset_lab.sh` khôi phục trạng thái sạch trong < 30 giây.

---

### Giai đoạn 2: Pipeline Gieo lỗi, Sinh nhiễu & Tạo Dataset (Tuần 2–4)
**Mục tiêu**: Tự động sinh hoàn chỉnh tập dữ liệu `dev` (30%) và `test` (70%) có nhãn sạch.
- Định nghĩa format dữ liệu chuẩn:
  - Gắn **`evidence_id` duy nhất** cho mọi dòng log (`log:<device>:<line_no>`) và mọi bản ghi snapshot/probe (`snap:<device>:<tool>:<key>`) ngay lúc thu thập để chống hallucination chính xác.
  - Thiết kế `label.json` chứa: `root_cause_node`, `fault_type`, `location_type` (gần/xa), `observability` (có/không log), `difficulty`, `required_evidence_patterns`.
- Cài đặt 9 fault injectors:
  1. `link_down_local`, `link_down_remote`
  2. `ospf_cost_misconfig`, `ospf_mtu_mismatch`, `ospf_timer_mismatch`
  3. `bgp_neighbor_misconfig`, `bgp_tcp_blocked`
  4. `acl_block_traffic`
  5. `no_fault`
- Cài đặt `collector.py` (gom `ospfd`/`bgpd` logs, `ip monitor link`, `vtysh json`, `ip -s -j link`, `iptables -L -n -v`, `ping`/`traceroute`) và `noise_gen.py` (bơm nhiễu có kiểm soát ở 3 mức `N0`, `N1`, `N2`; dataset v5 dùng `200 / 500 / 5.000` dòng mỗi incident).
- Chạy sinh dữ liệu và viết script QA kiểm tra không có incident bị lỗi thu thập.
  - **Đã chốt (v5)**: 117 incidents = 36 `dev` + 81 `test` (9 nhóm × 4/9), tách dev/test theo nhóm cấu hình (0 trùng), QA 0 lỗi. Chi tiết: [docs/dataset_v5.md](docs/dataset_v5.md). Các bản v1–v4 bị rò rỉ dữ liệu nên không dùng cho số liệu chính thức.

> [!IMPORTANT]
> **Quy tắc vàng**: Sau khi chia `dev`/`test`, **khóa chặt tập `test`**. Mọi bước tinh chỉnh prompt, tool và debug chỉ được thực hiện trên tập `dev`.

---

### Giai đoạn 3: Bộ 10 Tool chỉ đọc & Khung Evaluator thống nhất (Tuần 4–5)
**Mục tiêu**: Xây dựng lớp giao tiếp tool và hệ thống chấm điểm dùng chung cho mọi cấu hình.
- Cài đặt 10 tool chỉ đọc: `search_logs`, `get_topology`, `get_interface_status`, `get_ospf_neighbors`, `get_ospf_interface`, `get_bgp_summary`, `get_routes`, `get_acl`, `ping`, `traceroute`.
  - Thiết kế `search_logs` hỗ trợ lọc theo `device`, `keyword/regex`, `time_window`, `limit` để xử lý hiệu quả ở mức nhiễu `N2`.
- Cài đặt 2 backend: `ReplayBackend` (đọc file incident) và `LiveBackend` (`docker exec`).
- Chuẩn hóa JSON Output Schema (`fault_type`, `candidates`, `evidence`, `ruled_out`, `recommended_actions`).
- Cài đặt `evaluator.py` tính tự động:
  - Bộ chỉ số chính: Root-cause accuracy (top-1 node + fault_type), Localization (top-1/top-3), Fault-type accuracy + confusion matrix.
  - Bộ chỉ số chuẩn quốc tế: NIKA 3-tier (`detection / localization / RCA`) và NetOpsBench (`diagnosis score`, `fault-detection F1`).
  - Hiệu quả & An toàn: số tool calls, thời gian, token, tỉ lệ báo động giả/bỏ sót, tỉ lệ bằng chứng bịa (kiểm tra ID tồn tại), và bộ rule/rubric kiểm tra hành động nguy hiểm.

---

### Giai đoạn 4: Baselines nội bộ & Hệ thống đề xuất A2 (Tuần 5–7)
**Mục tiêu**: Hoàn thiện `H0, B0, B1, B1-log` và tối ưu `A2` trên tập `dev`.
- Triển khai các đối chứng nội bộ:
  - `H0` (Hot Device): đếm log bất thường theo thiết bị.
  - `B0` (Playbook cố định): cây quyết định `ping → route → OSPF → interface → BGP → ACL`.
  - `B1` & `B1-log`: gom toàn bộ snapshot/log vào 1 prompt (có chính sách xử lý rõ ràng khi log `N2` lớn).
- Triển khai `A2` (LangGraph ReAct Agent):
  - Vòng lặp *Thought → Action → Observation*, giới hạn cứng 15 tool calls.
  - System prompt cung cấp bối cảnh lab + hướng dẫn tư duy loại trừ giả thuyết (kiểm tra lỗi phía xa trên `SW1`, kiểm tra `ping`/`traceroute`/`acl`/`ospf cost` khi không có log).
  - Ép ràng buộc output JSON + trích dẫn `evidence_id` thật + nhánh `no_fault`/escalate khi thiếu bằng chứng.
- Đánh giá vòng lặp trên tập `dev`, phân tích lỗi sai của `A2` để tinh chỉnh prompt và mô tả tool.

---

### Giai đoạn 5: Đối chứng ngoài E1 & E2 (Tuần 7–8)
**Mục tiêu**: Tái triển khai công bằng hai phương pháp đại diện từ bên ngoài.
- **`E1` (NIKA-ReAct)**:
  - Triển khai theo đúng protocol NIKA (ReAct + LangGraph, phân tầng detection → localization → RCA), map vào cùng bộ 10 tool và output schema.
  - Đảm bảo ghi nhận rõ điểm khác biệt thiết kế giữa `A2` và `E1` (ví dụ: chiến lược prompt/workflow) để giải thích kết quả ở báo cáo.
- **`E2` (Batfish-Static / Static Analyzer)**:
  - Kiểm tra tính khả thi của Batfish với FRR + `iptables` trong tối đa 2–3 ngày đầu giai đoạn; nếu chuyển đổi định dạng quá phức tạp, sử dụng bộ **Static Config/State Analyzer** kiểm tra các bất biến thiết kế (OSPF cost/MTU/timer/area, BGP neighbor, route, ACL) trên đúng tập dữ liệu snapshot mà `A2` được phép đọc.

---

### Giai đoạn 6: Thực nghiệm chính thức, Phân tích & Demo Live (Tuần 8–10)
**Mục tiêu**: Thu số liệu hoàn chỉnh, làm báo cáo và sẵn sàng demo trực tiếp.
- Chạy benchmark trên tập `test`:
  - Toàn bộ 7 cấu hình (`H0, B0, B1, B1-log, A2, E1, E2`) ở `N0`, `N1` (chạy 3 lần với `temperature=0`, tính trung bình ± độ lệch chuẩn), `N2`.
- Tổng hợp kết quả theo các lát cắt yêu cầu trong proposal:
  - Theo vị trí lỗi (*gần* vs *phía xa*).
  - Theo khả năng quan sát (*có log* vs *không log*).
  - Theo mức nhiễu (`N0 → N1 → N2`) và độ khó.
  - So sánh chi phí (token/latency/tool calls), độ an toàn (hành động nguy hiểm = 0) và tỉ lệ bịa bằng chứng (= 0).
- Xây dựng kịch bản **Demo Live**: gieo trực tiếp 2–3 sự cố tiêu biểu (1 lỗi phía xa trên `SW1`, 1 lỗi không sinh log như `acl_block_traffic` hoặc `ospf_cost_misconfig`) vào Containerlab đang chạy → cho `A2` chạy `LiveBackend` chẩn đoán theo thời gian thực.

---

## 3. Cấu hình kỹ thuật đã chốt & Phân công cho nhóm 2 thành viên

### 3.1 Cấu hình kỹ thuật đã chốt

| Hạng mục | Cấu hình đã chốt | Lưu ý kỹ thuật |
| :--- | :--- | :--- |
| **Môi trường Lab** | **1 máy Linux riêng** (Docker + Containerlab) | Chạy native ổn định nhất cho FRR, Linux bridge `SW1`, `iptables` và `ip monitor`. |
| **LLM Backbone** | **Họ DeepSeek qua API tương thích OpenAI** (hiện dùng `deepseek-v4.1-flash-1214`) | Cấu hình qua `.env` (`DEEPSEEK_BASE_URL`, `LLM_MODEL`, `LLM_THINKING=disabled`, `LLM_TEMPERATURE=0`). Mọi hệ thống LLM (`B1`, `B1-log`, `A2`, `E1`) phải dùng **cùng một model và cùng cấu hình** cho bảng kết quả chính thức. |
| **Xử lý tràn context (`B1` ở `N2`)** | Giới hạn token đầu vào + ghi log rõ chính sách cắt | Ở `N2 ≈ 5.000` dòng log, cần đếm token trước khi gọi `B1`; nếu vượt context window của `deepseek-chat` thì ưu tiên giữ cửa sổ log quanh timestamp của `alert` và ghi nhận minh bạch trong báo cáo. |
| **Chạy Batch & Resilience** | Lưu checkpoint theo `incident_id` + retry/backoff | Tránh chạy lại từ đầu nếu gặp timeout/rate-limit trong quá trình benchmark 3× lặp lại. |
| **Cỡ tập dữ liệu** | **Dataset v5: 117 incidents (36 dev / 81 test)** | Mức nhiễu `N0/N1/N2 = 200/500/5.000` dòng. Lỗi phía xa luôn ở `SW1` nên cần báo cáo thêm độ chính xác đến cổng (xem [docs/dataset_v5.md](docs/dataset_v5.md)). |
| **Phương án `E2`** | Batfish-Static hoặc Static Analyzer tự viết | Thử nghiệm Batfish tối đa 2 ngày; nếu vướng `iptables`/FRR thì chuyển sang Static Analyzer dựa trên snapshot (vẫn đảm bảo công bằng dữ liệu). |

### 3.2 Phân công song song cho 2 thành viên

Để 2 người làm song song mà không phải chờ nhau, **tuần đầu tiên hai bạn chốt chung Data Contract** (cấu trúc thư mục 1 incident, format `alert.json`, `label.json`, `evidence_id` và JSON snapshot), sau đó tách nhánh:

| Giai đoạn | Thành viên 1 (Network Lab & Data) | Thành viên 2 (Tools, Agent & Eval) |
| :--- | :--- | :--- |
| **Tuần 1–2** | Dựng `topology.clab.yml`, cấu hình chuẩn FRR (`R1–R5, ISP`), `SW1`, `H1–H4`, `reset_lab.sh`, `health_check.sh`. | Tạo 2–3 mock incident theo Data Contract; code `tools/schemas.py`, `ReplayBackend`, 10 tool chỉ đọc và `evaluator.py`. |
| **Tuần 2–4** | Code 9 fault injectors, `collector.py`, `noise_gen.py` (`N0/N1/N2`), `alert_gen.py`; sinh bộ dataset `dev`/`test` và chạy QA. | Code & test các baseline nội bộ (`H0`, `B0`, `B1`, `B1-log`) trên mock data rồi chạy thử trên tập `dev` ngay khi có. |
| **Tuần 5–7** | Code `LiveBackend` (`docker exec`), kiểm thử trực tiếp trên Containerlab; triển khai `E2` (Batfish / Static Analyzer). | Code & tinh chỉnh Agent `A2` (LangGraph + DeepSeek `deepseek-chat`) và `E1` (NIKA-ReAct) trên tập `dev`. |
| **Tuần 8–10** | Hỗ trợ chạy benchmark, dựng kịch bản Demo Live trên máy Linux, kiểm tra định tính kết quả mạng. | Chạy batch benchmark chính thức trên tập `test` (`N0/N1/N2`, 3 runs `N1`), xuất bảng/biểu đồ và hoàn thiện báo cáo. |

---

## 4. Trạng thái hiện tại & quyết định đã chốt (24/12/2026)

### 4.1 Quyết định đã chốt

| Hạng mục | Quyết định |
| :--- | :--- |
| **Dataset** | Dùng **v5** cho toàn bộ số liệu chính thức (`data/releases/b2_dataset_v5.zip`, PR #11). Dữ liệu v4 chỉ để tham khảo. |
| **A2 chính thức** | Duy nhất **LangGraph ReAct của Nguyễn Tấn An** tại `agent.graph.ReActAgent`, phiên bản `react-verified-v3`. Dùng tên hệ thống `A2` trong runner. Xem [quy tắc kiểm chứng](docs/data_contract.md#hợp-đồng-của-a2-chính-thức). |
| **Số cấu hình** | Giữ đủ **7 cấu hình**: `H0, B0, B1, B1-log, A2, E1, E2`. **E1 không bị bỏ** (`agent/e1_nika.py`, PR #9). |
| **B1 / B1-log** | **Đầu vào giới hạn, cố định cho mọi incident**: B1 đọc cảnh báo, topology, 6 bảng của R1, ping/traceroute H1→H4 và 300 dòng log (15 lượt); B1-log chỉ đọc 300 dòng log (6 lượt). Bản cũ đọc toàn bộ snapshot đạt 100% nên không phân biệt được các hệ thống. |
| **Giao thức chạy** | Mỗi hệ thống LLM: `N0 ×1`, `N1 ×3`, `N2 ×1` = 180 lượt trên dev; hệ thống không dùng LLM: 108 lượt. Tập `test` chỉ chạy **một lần** sau khi chốt cấu hình. |

### 4.2 Kết quả lịch sử trên `dev` v5 (mốc `ef41694`, RCA %)

Bảng dưới ghi nhận cấu hình trước khi siết kiểm chứng và cập nhật evaluator.
Kết quả của A2 sau khi bổ sung kiểm tra `no_fault` được ghi riêng bên dưới.

| Hệ thống | N0 | N1 (TB ± SD, 3 runs) | N2 | Trạng thái |
| :--- | ---: | ---: | ---: | :--- |
| `A2` | 100 | 100 ± 0 | 100 | ✅ 180/180 sau tinh chỉnh (bản trước 177/180), 0 bằng chứng bịa, 0 hành động nguy hiểm |
| `B0` | 100 | 100 | 100 | ✅ |
| `E2` | 100 | 100 | 100 | ✅ |
| `H0` | 38,9 | 33,3 | 27,8 | ✅ |
| `E1` | 100 | 100 | 97,22 | ✅ 179/180, không trích dẫn evidence ID |
| `B1` | 88,89 | 92,59 ± 1,60 | 63,89 | ✅ 155/180, đầu vào giới hạn (15 lượt đọc) |
| `B1-log` | 69,44 | 65,74 ± 1,60 | 13,89 | ✅ 101/180, chỉ 300 dòng log (6 lượt đọc) |

Tinh chỉnh A2 (25/12/2026): bản trước sai 3 ca (đúng thiết bị nhưng nhầm loại lỗi) và có 16 lượt trích dẫn evidence ID không hợp lệ. Đã thêm hướng dẫn chọn loại lỗi theo cơ chế và bộ kiểm tra câu trả lời trong `agent/graph.py` (evidence ID phải đã xuất hiện trong kết quả tool; `link_down_remote` chỉ ở sw1, `link_down_local` chỉ ở router). Bộ kiểm tra trả lại 14 lần trong 180 lượt và A2 đều tự sửa được. Prompt của E1 không đổi.

#### Kiểm tra no_fault trên dev v5

Sau [đợt kiểm tra ngoại tuyến v2](docs/verified_v2_dev.md), nhóm đo riêng A2 bằng LLM
trên 36 incident theo giao thức ở mục 4.1. Với evaluator v3, `react-verified-v3` đạt
180/180 RCA, đúng thiết bị kèm cổng ở 140/140 lượt có nhãn cổng. Trong 20 lượt mạng
khỏe (4 incident lặp lại), số lượt trích ping thành công tăng từ 12 lên 20. Số lượt
loại trừ ACL mà không dẫn bảng ACL giảm từ 18 xuống 0. Chỉ 2 lượt thực sự kiểm tra
ACL. Cả 20 lượt dùng hết 15 công cụ và có tổng cộng 59 yêu cầu bị từ chối vì hết
ngân sách, tăng từ 23 ở v2. Cần theo dõi riêng chỉ số này khi điều chỉnh cách dùng tool.

### 4.3 Chốt A2 trên test v5

Đã chốt `react-verified-v3` và chấm bằng evaluator v3 trên 81 incident. A2 đúng RCA
80/81 lượt N0, 240/243 lượt N1 và 78/81 lượt N2. Tổng cộng A2 đúng 398/405 lượt
(98,27%) và đúng cả thiết bị lẫn cổng ở 304/315 lượt có nhãn cổng. Cả 44 kết luận
`no_fault` đều trích dẫn ping thành công. Giữ nguyên kết quả này khi so sánh các hệ thống.

### 4.4 Việc còn lại

1. Hoàn thành đánh giá sáu hệ thống còn lại trên test v5 theo giao thức chung. Giữ riêng kết quả cũ.
2. Phân tích lỗi theo các lát cắt ở Giai đoạn 6, kèm độ chính xác đến cổng.
3. Demo Live trên lab với `A2` và hoàn thiện báo cáo cuối kỳ.
