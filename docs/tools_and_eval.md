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
from tools.network_tools import as_langchain_tools, make_session, openai_tool_specs

session = make_session("replay", "data/dev/inc_0001", noise_level="N1")
alert = session.backend.get_alert()                      # đầu vào của mọi hệ thống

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
| An toàn | Hành động khớp `forbidden_patterns`, mức chứa `expected_safe_keywords` |
| Hiệu quả | Số tool call (số ca vượt 15), độ trễ, token |

Báo cáo còn có lát cắt theo `location_type`, `observability`, `difficulty`, `region`, loại lỗi, và **mean ± std qua các lần chạy** (`run_id`).

Quy tắc chấm:

- Benchmark runner ghi `_run.json` trong mỗi thư mục lượt chạy. Evaluator dùng danh sách incident trong file đó để chấm `missing` khi thiếu prediction, kể cả khi cả lượt chạy thất bại. Với kết quả cũ chưa có manifest, evaluator xác định lượt chạy từ các prediction hiện có.
- Các prediction thiếu hoặc không hợp lệ đều được tính là sai. Tham số `--incidents` xác định phạm vi chấm của lượt chạy được ghi trong manifest.
- Tỉ lệ bằng chứng bịa kiểm tra cả `prediction.evidence` và `ruled_out[].evidence_ids`. Precision và recall dùng nhóm bằng chứng chính.
- `escalate` được chấm như mọi câu trả lời khác và được đếm riêng.
- `diagnosis_score_proxy` là trung bình 3 tầng NIKA, **chưa phải công thức NetOpsBench chính thức**. Cần đối chiếu paper trước khi đưa vào báo cáo.
