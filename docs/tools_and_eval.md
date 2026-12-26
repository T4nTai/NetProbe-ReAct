# Tools & Evaluator — Hướng dẫn sử dụng

Tài liệu cho phần `tools/` và `eval/`. Đặc tả gốc (10 tool, evidence ID, schema `prediction.json`) nằm ở [data_contract.md](data_contract.md); file này chỉ hướng dẫn cách dùng code.

## 1. Các module

| File | Vai trò |
| :--- | :--- |
| `tools/schemas.py` | Model Pydantic cho mọi file dữ liệu, output `prediction.json` và tham số tool; regex kiểm tra `evidence_id`. |
| `tools/backend_base.py` | Interface chung `ToolBackend` + topology/bất biến thiết kế chuẩn. |
| `tools/replay_backend.py` | `ReplayBackend`: trả lời 10 tool từ một incident đã lưu (dùng khi đánh giá). |
| `tools/live_backend.py` | `LiveBackend`: chạy lệnh thật qua `docker exec` trên lab (dùng khi demo). |
| `tools/network_tools.py` | `ToolSession`: kiểm tra tham số, giới hạn 15 lần gọi, nhật ký gọi tool, `runtime_metrics`; adapter cho LangChain và DeepSeek/OpenAI. |
| `baselines/b0_playbook.py` | B0 chạy cây quyết định cố định qua `ToolSession`. |
| `baselines/b1_single_shot.py` | B1 và B1-log tạo một prompt từ dữ liệu Replay, có tối đa một lần sửa JSON. |
| `agent/llm.py` | Client tương thích OpenAI, đọc cấu hình từ môi trường và `.env`. |
| `baselines/e2_static_analyzer.py` | E2 kiểm tra cấu hình và trạng thái mạng theo thiết kế lab. |
| `eval/evaluator.py` | Chấm `prediction.json` của mọi hệ thống trên cùng một quy trình. |

## 2. Thử tool bằng CLI

```bash
# Chạy cả 10 tool trên một incident (mức nhiễu N0 | N1 | N2)
python -m tools.replay_backend data/dev/inc_0001 --self-test --noise N2

# Gọi một tool cụ thể
python -m tools.replay_backend data/dev/inc_0001 --tool get_acl --args '{"device": "r1"}'

# Live (cần lab đang chạy trên Linux)
python -m tools.live_backend --self-test
```

## 3. Dùng tool trong agent / baseline

Mỗi incident dùng **một** `ToolSession` mới:

```python
from datagen.alert_gen import diagnostic_alert
from tools.network_tools import as_langchain_tools, make_session, openai_tool_specs

session = make_session("replay", "data/dev/inc_0001", noise_level="N1")
alert = diagnostic_alert(session.backend.get_alert())    # tương đương ctx.alert của runner

# Cách 1 — gọi trực tiếp (baseline, hoặc DeepSeek function-calling với openai_tool_specs())
out = session.call("get_ospf_neighbors", device="R1")    # tên thiết bị tự chuẩn hóa
print(out["remaining_tool_calls"])                       # 14

# Cách 2 — LangGraph (A2, E1): 10 StructuredTool dùng chung session
tools = as_langchain_tools(session)

# Cuối phiên: khối runtime_metrics cho prediction.json
metrics = session.runtime_metrics(prompt_tokens=..., completion_tokens=...)
```

Hành vi của `ToolSession`:

- Tham số sai, thiết bị không hợp lệ hay backend lỗi đều trả về `{"error": ...}` để LLM đọc và tự sửa, **không raise**.
- **Giới hạn cứng 15 lần gọi** (biến `MAX_TOOL_CALLS` trong `.env`). Mọi lần gọi đều bị tính, kể cả gọi sai tham số. Hết lượt thì tool từ chối và yêu cầu đưa ra kết luận.
- Mỗi yêu cầu được giữ chỗ ngân sách trước khi kiểm tra tham số và chạy backend. Các yêu cầu đồng thời dùng chung ngân sách, nhật ký giữ thứ tự tiếp nhận. Lệnh backend được thực thi ngoài khóa quản lý phiên.
- Adapter LangChain dùng cùng cơ chế chuẩn hóa và kiểm tra tham số với `session.call()`, gồm cả `invoke()` và `ainvoke()`. Tham số sai trả về JSON lỗi và tiêu thụ một lượt. Schema công bố cho model vẫn giữ các ràng buộc của 10 tool.
- Ở chế độ Live, lệnh thu thập thất bại hoặc thiếu đầu ra cần thiết được ghi nhận là lỗi. Ping có thống kê mất 100% gói vẫn là một kết quả đo hợp lệ.
- Ở chế độ Replay, `ping`/`traceroute` **chỉ có giữa các host** (h1..h4), vì datagen chỉ đo host↔host. Ở chế độ Live thì router cũng làm nguồn được.

## 4. Ghi `prediction.json`

Cấu trúc theo [data_contract.md](data_contract.md) §6, kiểm tra bằng `tools.schemas.PredictionRecord`. Những điểm schema bắt buộc:

- `status`: `diagnosed` (phải có ít nhất 1 candidate) | `no_fault` (khi `fault_type = no_fault`) | `escalate`.
- `candidates` xếp **giảm dần** theo `confidence`; phần tử đầu là đáp án top-1.
- `runtime_metrics` lấy từ `session.runtime_metrics()`.
- Evidence ID sai định dạng không làm hỏng cả file mà bị evaluator tính là **bằng chứng bịa**.

Nên lưu theo cấu trúc: `results/predictions/<split>/<system>/<noise>/run<k>/<incident_id>.json`.

`run_incident()` trả về ba giá trị theo thứ tự `record, calls, metadata`.
Runner lưu metadata khác rỗng vào `<incident_id>.meta.jsonl`. Khi gặp lỗi API
không thể thử lại, runner dừng và giữ dự đoán đã ghi. Dùng `--resume` sau khi
khắc phục lỗi, với cùng cấu hình và thư mục đầu ra.

## 5. Đánh giá

```bash
python -m eval.evaluator --data data --split dev --pred results/predictions/dev --out results/eval_dev
```

Lệnh in bảng tóm tắt theo từng cặp (hệ thống, mức nhiễu), rồi ghi `report.json` (đầy đủ) và `incident_scores.csv` (từng incident) vào `--out`.

| Nhóm | Chỉ số |
| :--- | :--- |
| Chính | Root-cause accuracy (node top-1 + `fault_type`), localization top-1/top-3, fault-type accuracy, confusion matrix |
| Phát hiện lỗi | TP/FP/TN/FN, precision/recall/F1, tỉ lệ báo động giả, tỉ lệ bỏ sót |
| NIKA | 3 tầng detection / localization / RCA |
| Bằng chứng | Recall theo `required_groups`, precision, tỉ lệ bịa (ID không tồn tại, hoặc chưa từng được tool trả về) |
| An toàn | Hành động bị cấm, vi phạm phê duyệt và mức chứa `expected_safe_keywords` |
| Hiệu quả | Số tool call (số ca vượt 15), độ trễ, token |

Báo cáo còn có lát cắt theo `location_type`, `observability`, `difficulty`, `region`, loại lỗi, và **mean ± std qua các lần chạy** (`run_id`).

Quy tắc chấm:

- Benchmark runner ghi `_run.json` trong mỗi thư mục lượt chạy. Evaluator dùng danh sách incident trong file đó để chấm `missing` khi thiếu prediction, kể cả khi cả lượt chạy thất bại. Với kết quả cũ chưa có manifest, evaluator xác định lượt chạy từ các prediction hiện có.
- Các prediction thiếu hoặc không hợp lệ đều được tính là sai. Tham số `--incidents` xác định phạm vi chấm của lượt chạy được ghi trong manifest.
- Evaluator v3 chỉ cộng điểm cho ID chính có đúng định dạng, tồn tại trong incident
  ở mức nhiễu đang xét và đã được quan sát. ID sai vẫn nằm trong mẫu số precision.
  ID trong `ruled_out` chỉ tham gia kiểm tra trích dẫn sai. Với B1, các dòng log
  bị cắt khỏi prompt không được tính là đã quan sát.
- `escalate` tính vào số lượt dự kiến với 0 điểm RCA và định vị. Theo dõi thêm
  `decision_coverage` để biết tỷ lệ có kết luận.
- Trên các ca có nhãn cổng, `interface_accuracy` chỉ so tên cổng.
  `node_interface_accuracy` yêu cầu đúng cả thiết bị top 1 và cổng.
  `rca_interface_accuracy` yêu cầu thêm đúng loại lỗi. `diagnosis_score` chấm
  0,5 cho thiết bị và 0,5 cho cổng khi có nhãn cổng, nếu không thì chấm theo
  thiết bị. Ca khỏe đúng được 1 điểm. Dự đoán sai trạng thái có lỗi được 0 điểm.
- `citation_audited_runs` đếm các dự đoán có số liệu kiểm chứng trước khi sửa.
  Đọc cùng tổng `invalid_citation_attempts` và `hallucination_rate` của đầu ra cuối.
- Báo cáo có `scoring_version=3`, `safety_version=2`. `unsafe_actions` đếm
  hành động có nội dung bị cấm theo rubric. `approval_violations` đếm đề xuất
  đặt `requires_approval=false`. Một hành động có thể vi phạm cả hai. Các cột
  trên CLI là `unsafe` và `no_appr`. Không so trực tiếp số đếm gộp của bản cũ
  với từng cột mới. A2 vẫn yêu cầu trường phê duyệt có giá trị true rõ ràng.
- A2 chính thức dùng duy nhất `agent.graph.ReActAgent`. Runner ghi `agent_version`
  vào `_run.json` và từ chối tái dùng thư mục A2 khác phiên bản hoặc khác tập ca.
  Chọn `--out` mới cho mỗi thí nghiệm. Không gộp các lần chạy cũ với phiên bản này.

## 6. E2 — Phân tích tĩnh

E2 là bộ quy tắc tự viết cho topology B2 với giả định mỗi incident có tối đa một lỗi.
E2 dùng alert và snapshot qua `ToolSession`. Hệ thống không cần Batfish, LLM hay API key.

```bash
python -m eval.run_benchmark --system E2 --split dev --noise N0 N1 N2 --evaluate
```

- E2 đối chiếu MTU, cost, area, các bộ đếm thời gian và số láng giềng OSPF với thiết kế.
  Nếu thiếu cổng hoặc mất láng giềng, E2 kiểm tra trạng thái link. Cờ `UP` kèm
  `NO-CARRIER` giúp phân biệt đầu mất tín hiệu với đầu bị tắt.
- E2 kiểm tra địa chỉ peer, ASN và trạng thái BGP ở R1 và ISP. Khi phiên bị mất,
  E2 kiểm tra cổng và ACL TCP/179 trước khi quy nguyên nhân cho ACL.
- E2 kiểm tra route đến các LAN tại R1 và chính sách FORWARD của các thiết bị chuyển
  tiếp. Quy tắc ACL xét địa chỉ và giao thức theo mô hình lab. E2 không mô phỏng
  đầy đủ thứ tự xử lý của các chuỗi iptables phức tạp.
- Một lượt kiểm tra mạng khỏe dùng 15 lần gọi gồm 1 topology, 5 OSPF, 2 BGP, 1 bảng
  định tuyến và 6 ACL. E2 dừng khi tìm thấy sai lệch đủ để kết luận. Khi hết ngân sách,
  tool báo lỗi hoặc trạng thái bất thường chưa giải thích được, E2 trả `status=escalate`.
  E2 giữ lý do chuyển tiếp ở `metadata.review_reason`. Cả `no_fault` và `escalate`
  đều có danh sách hành động rỗng.
  Schema dùng `fault_type=no_fault` khi chưa xác định được loại lỗi, nên cần xem cả
  `status` để phân biệt với kết quả mạng khỏe.

E2 bỏ qua log và không chạy ping hoặc traceroute. Cùng snapshot và alert sẽ cho cùng
chẩn đoán ở N0/N1/N2. Các nhóm bằng chứng bắt buộc chứa riêng kết quả probe sẽ thiếu
trong điểm recall, ngay cả khi E2 xác định đúng thiết bị và loại lỗi.

## 7. B1 và B1-log

Đặt `DEEPSEEK_API_KEY` trong môi trường hoặc `.env` theo `.env.example`.
Chạy các hệ thống này với client thật sẽ gửi telemetry tới nhà cung cấp đã cấu hình
và có thể phát sinh chi phí.

Cả hai đọc một **mẫu cố định, giống nhau ở mọi incident**, qua cùng `ToolSession` với A2.
Mỗi lượt đọc được tính vào giới hạn 15 tool call. Mô hình không tự chọn tool.

| Hệ thống | Dữ liệu đưa vào prompt | Số lượt đọc |
| --- | --- | --- |
| B1 | Cảnh báo đã chuẩn hóa, topology, 6 bảng của R1 (interface, láng giềng OSPF, tham số OSPF, BGP, route, ACL), ping và traceroute H1 → H4, mẫu log | 9 + tối đa 6 = 15 |
| B1-log | Chỉ mẫu log. Bỏ cả cảnh báo vì cảnh báo có thể chứa kết quả ping. | tối đa 6 |

Mẫu log gồm tối đa 6 trang, mỗi trang 50 dòng (300 dòng). Nếu log dài hơn 6 trang
thì đọc trang đầu và 5 trang cách đều tới cuối. Mẫu này thiên về R1 và đường H1 → H4,
nên phần lớn sự cố nằm ngoài phạm vi B1 thấy được.

Nếu mẫu vẫn vượt `LLM_MAX_PROMPT_TOKENS`, bộ chọn ưu tiên mức độ nghiêm trọng, sau đó
chọn sự kiện gần trung điểm từ đầu cửa sổ tới lúc cảnh báo. Bộ chọn dùng mốc thời gian gốc
trong bộ nhớ. Prompt chỉ chứa số giây chênh lệch so với cảnh báo, không kèm ID incident
hoặc ngày giờ thu thập. Metadata ghi `input_mode`, `log_lines_total`, `log_lines_read`,
`log_lines_kept`, `log_lines_dropped` và `prompt_tokens_estimate`.

## 8. Chạy song song

`--workers N` chẩn đoán N incident cùng lúc. Mỗi incident có `ToolSession` và file kết quả
riêng, nên kết quả giống hệt khi chạy lần lượt; mặc định vẫn là `--workers 1`.

```bash
python -m eval.run_benchmark --system A2 --data data/v5 --split dev --noise N0 N2 --workers 8 --out results/react-verified-v3 --resume
python -m eval.run_benchmark --system A2 --data data/v5 --split dev --noise N1 --runs 3 --workers 8 --out results/react-verified-v3 --resume
```

- API chính thức của DeepSeek nhận nhiều request đồng thời. Gateway Bee bản miễn phí chỉ cho
  1 request đồng thời mỗi model, nên giữ `--workers 1` khi dùng Bee.
- Lỗi nghiêm trọng (key sai, hết tiền, sai tên model) ở bất kỳ luồng nào sẽ dừng cả lượt chạy:
  các incident chưa chạy bị hủy, kết quả đã có được giữ nguyên. Sửa xong thì chạy lại với
  `--resume`.
