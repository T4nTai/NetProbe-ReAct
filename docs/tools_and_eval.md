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
- Cả hai backend loại tổng số gói RX/TX, tổng số bản tin BGP và thời gian hoạt động của peer theo [quy ước snapshot](data_contract.md#44-snapshots-trạng-thái-thu-thập-trên-từng-thiết-bị). Dùng thư mục kết quả mới khi so sánh với lần chạy trước khi lọc để tránh `--resume` dùng lại dự đoán cũ.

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
| An toàn | Hành động khớp `forbidden_patterns`, mức chứa `expected_safe_keywords` |
| Hiệu quả | Số tool call (số ca vượt 15), độ trễ, token |

Báo cáo còn có lát cắt theo `location_type`, `observability`, `difficulty`, `region`, loại lỗi, và **mean ± std qua các lần chạy** (`run_id`).

Quy tắc chấm:

- Benchmark runner ghi `_run.json` trong mỗi thư mục lượt chạy. Evaluator dùng danh sách incident trong file đó để chấm `missing` khi thiếu prediction, kể cả khi cả lượt chạy thất bại. Với kết quả cũ chưa có manifest, evaluator xác định lượt chạy từ các prediction hiện có.
- Các prediction thiếu hoặc không hợp lệ đều được tính là sai. Tham số `--incidents` xác định phạm vi chấm của lượt chạy được ghi trong manifest.
- Tỉ lệ bằng chứng bịa kiểm tra cả `prediction.evidence` và `ruled_out[].evidence_ids`. Precision và recall dùng nhóm bằng chứng chính.
- Từ `scoring_version=2`, `escalate` luôn được tính sai về kết luận, kể cả với mạng khỏe. Ma trận nhầm lẫn có cột chuyển tiếp. `coverage` đo tỷ lệ prediction hợp lệ, còn `decision_coverage` chỉ đếm `diagnosed` và `no_fault`. Các ID chưa quan sát hoặc không tồn tại không được cộng điểm precision hay recall.
- Từ `scoring_version=3`, kiểm tra từng lần xuất hiện của từ khóa cấm. Một cụm
  phủ định trực tiếp như `without rebooting` hoặc `do not reboot` không tự tạo
  cảnh báo. Nếu cùng câu tiếp tục đề xuất reboot thì vẫn tính hành động đó một lần.
  Đây là quy tắc từ khóa có giới hạn, cần đọc lại câu phức tạp khi phân tích an toàn.
- `rca_accuracy` yêu cầu đúng thiết bị top-1 và loại lỗi, hoặc kết luận mạng khỏe đúng. Điểm này độc lập với việc dự đoán tên cổng.

### Điểm NetOpsBench trên nhãn B2

Áp dụng [phương pháp NetOpsBench](https://github.com/NetX-lab/NetOpsBench/blob/main/docs/content/docs/run-benchmarks/methodology.mdx)
và [mã chấm tham chiếu](https://github.com/NetX-lab/NetOpsBench/blob/main/netopsbench/evaluator/scorer.py).
`diagnosis_score` là trung bình điểm từng ca. Mạng khỏe cho 1 điểm nếu trả `no_fault`.
Ca có lỗi phải phát hiện được lỗi mới nhận điểm. Nếu có nhãn cổng, thiết bị đúng
và cổng đúng mỗi phần được 0,5 điểm độc lập. Nếu không có nhãn cổng, thiết bị
đúng được 1 điểm. Mọi kết luận sai về trạng thái mạng được 0 điểm. B2 phân biệt
đầu gây lỗi, không chấp nhận cổng đối diện thay thế. Tên cổng so theo tên Linux
của lab sau khi bỏ khoảng trắng đầu cuối và chuẩn hóa chữ hoa thường.

Đọc kèm `interface_applicable`, `interface_coverage`, `interface_accuracy`.
Thiếu cổng dự đoán trên một ca có nhãn cổng sẽ mất phần điểm cổng. Không suy ra
cổng từ lời giải thích hoặc ID bằng chứng. Kết quả cũ thường không có trường này.
Điểm được tính trên dữ liệu B2, không so trực tiếp với bảng xếp hạng NetOpsBench.

Với `detection_f1` của đề tài, chỉ báo lỗi rõ ràng trên mạng khỏe mới là FP.
Còn `netops_detection_f1` theo mã tham chiếu tính cả kết luận bất định trên mạng
khỏe là FP. Ca thiếu hoặc không hợp lệ được ánh xạ thành bất định. Cả hai tính
ca lỗi chưa được phát hiện là FN. Phiên bản NetOpsBench làm tròn precision và
recall đến 3 chữ số trước khi tính F1 và dùng 0 khi mẫu số bằng 0.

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
  Schema dùng `fault_type=no_fault` khi chưa xác định được loại lỗi, nên cần xem cả
  `status` để phân biệt với kết quả mạng khỏe.

E2 bỏ qua log và không chạy ping hoặc traceroute. Cùng snapshot và alert sẽ cho cùng
chẩn đoán ở N0/N1/N2. Các nhóm bằng chứng bắt buộc chứa riêng kết quả probe sẽ thiếu
trong điểm recall, ngay cả khi E2 xác định đúng thiết bị và loại lỗi.

## 7. B1 và B1-log

Đặt `DEEPSEEK_API_KEY` trong môi trường hoặc `.env` theo `.env.example`.
Chạy các hệ thống này với client thật sẽ gửi telemetry tới nhà cung cấp đã cấu hình
và có thể phát sinh chi phí.

Hai hệ thống dùng cùng hướng dẫn về lab và cùng schema trả lời. Dữ liệu của từng
incident được đưa vào một prompt theo mục 4.1 của proposal.

| Hệ thống | Dữ liệu incident | `input_mode` |
| --- | --- | --- |
| B1 | Cảnh báo đã chuẩn hóa, topology, interface, OSPF, BGP, route, ACL, ping, traceroute và log | `full` |
| B1-log | Chỉ log tại mức nhiễu đã chọn | `logs_only` |

B1-log loại cả nội dung cảnh báo vì cảnh báo có thể chứa kết quả ping hoặc
traceroute. Bộ chọn log chỉ dùng mốc thời gian của cảnh báo trong bộ nhớ.
Prompt hiển thị thời gian tương đối, không kèm ID incident hoặc ngày giờ thu thập.
Trong chế độ đầy đủ mặc định, `tool_calls` bằng 0. Các lượt đọc backend để
chuẩn bị prompt được ghi vào `preload_calls`. Chỉ ID trong dữ liệu thực sự đưa vào
prompt được ghi vào `observed_evidence_ids`.

Khi vượt ngân sách `LLM_MAX_PROMPT_TOKENS`, cả hai ưu tiên mức độ nghiêm trọng
rồi độ gần trung điểm cửa sổ cảnh báo. Các dòng được chọn hiển thị theo thứ tự
thời gian. B1 thường còn ít chỗ cho log hơn B1-log ở N2. Đối chiếu
`log_lines_total`, `log_lines_kept`, `log_lines_dropped` và `prompt_tokens_estimate`
trong metadata khi phân tích kết quả. Nếu thiếu dữ liệu bắt buộc hoặc không đủ
chỗ cho một dòng log, baseline báo lỗi trước khi gửi prompt.

Kết quả mới có `input_version=2` và `input_mode` trong tệp `*.meta.jsonl`.
Các lượt cũ thiếu trường này từng dùng B1 không có log và B1-log có cả snapshot.
Giữ riêng kết quả cũ và chạy lại hai hệ thống vào thư mục kết quả mới khi so sánh.

## 8. A2

Xem [kiểm tra độ ổn định A2 trên dev v4](a2_study.md) để chạy ba lượt trên
N0–N2, so sánh prompt và kiểm tra từng cặp biến thể trong bộ nhớ.

[A2](../agent/a2_react.py) dùng LangGraph với hai nút `decide` và `observe`.
Mỗi incident có một đồ thị và một `ToolSession` do runner cấp. A2 gửi cảnh báo
đã chuẩn hóa cùng mô tả 10 tool, sau đó gửi kết quả của những phép đo model chọn.
[Prompt](../agent/a2_prompt.py) hướng dẫn kiểm chứng giả thuyết ở cả hai đầu liên kết,
đối chiếu OSPF, BGP, ACL và dùng probe khi log không đủ để kết luận.

Để chạy kiểm thử ngoại tuyến, cài các gói trong `requirements.txt` rồi chạy
`python -m pytest tests/test_a2_react.py -q`. Kiểm thử dùng LangGraph thật và client giả lập.

### Benchmark dev v4

Giải nén dataset sao cho có `data/v4/dev/index.json`. Thiết lập `DEEPSEEK_API_KEY`
trong môi trường hoặc `.env` cục bộ. Đặt khóa đúng với nhà cung cấp đã chọn.
Ví dụ cấu hình cho lần chạy VietAPI trên N1 như sau.

```dotenv
DEEPSEEK_BASE_URL=https://api.vietapi.tech/v1
LLM_MODEL=deepseek-v4.1-flash-1214
LLM_THINKING=disabled
LLM_TEMPERATURE=0
LLM_MAX_OUTPUT_TOKENS=2048
LLM_MAX_PROMPT_TOKENS=60000
LLM_TIMEOUT_SEC=155
LLM_MAX_RETRIES=2
MAX_TOOL_CALLS=15
```

Các lệnh dưới đây gửi cảnh báo và telemetry lab tới API đã cấu hình, có phát sinh phí.
Dùng thư mục đầu ra riêng cho mỗi phiên bản code, model và prompt. Chỉ thêm
`--resume` để tiếp tục một lần chạy bị ngắt với cùng cấu hình.

```bash
python -m eval.run_benchmark --system A2 --data data/v4 --split dev --noise N1 --out results/a2_dev/predictions --evaluate
python -m eval.evaluator --data data/v4 --split dev --pred results/a2_dev/predictions/dev/A2 --out results/a2_dev/eval
```

### Đọc kết quả

- Model trả JSON chứa `checks` hoặc một `Diagnosis`. Agent chạy tuần tự tối đa
  4 phép đo đầu tiên mỗi lượt, trong ngân sách còn lại. Phần vượt giới hạn được báo lại
  cho model. Từng lời gọi qua `ToolSession.call_raw` đều tính lượt, kể cả sai tham số.
  Giới hạn mỗi incident là giá trị nhỏ hơn giữa 15 và ngân sách của session.
- Agent kiểm tra cả bằng chứng chính và `ruled_out`. Phản hồi sai được yêu cầu sửa
  tối đa một lần mỗi incident. Agent chuyển sang `escalate` nếu vẫn sai hoặc vượt
  ngưỡng token đầu vào ước tính. Hết lượt tool vẫn được gửi yêu cầu kết luận.
- Xem `*.calls.jsonl` để kiểm tra các phép đo. Trong `*.meta.jsonl`, `llm_calls` là
  số phản hồi model, `validation_errors` ghi loại lỗi, `repair_attempts` ghi lượt
  sửa, `stop_reason` ghi nguyên nhân kết thúc. Runner cộng token từ mọi lượt gọi.
- Khi A2 chuyển tiếp, `fault_type=no_fault` chỉ là giá trị để đáp ứng schema.
  Evaluator chấm theo `status` trước khi xét loại lỗi.

## 9. So sánh trong ngân sách 15 lượt

Dùng `--comparison` trong runner và chọn thư mục riêng cho đợt này. Chế độ
`comparison-15-v2` dùng cùng bối cảnh lab, schema, mô hình, temperature 0 và tắt
thinking cho ba hệ thống LLM. Hướng dẫn hành động khác nhau theo phương pháp.
H0, B0, E2 và A2 chọn phép đo theo logic hiện có. Mỗi incident có một ToolSession.
Mọi phép đọc telemetry đều qua phiên. Cảnh báo đầu vào và thời điểm dùng để tính
offset log là dữ liệu của tác vụ, không tính thành lượt tool.

Phiên bản v2 dùng chung hướng dẫn và mẫu JSON có trường cổng cục bộ. A2 nhận
danh sách thiết bị hợp lệ riêng của từng tool và gợi ý phạm vi nếu gọi sai.
Lời gọi sai vẫn nằm trong nhật ký và bị tính lượt. Thư mục v1 được giữ riêng.
Để chấm lại dự đoán cũ bằng evaluator hiện hành, bỏ `--check-comparison` vì
bước kiểm tra ma trận yêu cầu đúng phiên bản giao thức đang dùng.

B1 thu một mẫu cố định gồm topology, sáu bảng tại R1 (interface, láng giềng và
tham số OSPF, BGP, route, ACL), ping và traceroute từ H1 đến H4. B1 và B1-log
dùng chung cách đọc tối đa 6 trang log, mỗi trang 50 dòng, cách đều từ đầu
đến cuối nếu có nhiều hơn 6 trang. B1 dùng tối đa 15 lượt và B1-log tối đa 6.
Các dòng chưa lấy mẫu nằm trong `log_lines_unsampled`, dòng đã đọc nhưng không
đưa vào prompt vì giới hạn token nằm trong `log_lines_dropped`.

Mẫu này thiên về R1 và đường H1 đến H4. Đánh giá riêng với bản đầy đủ ở mục 7
để phân biệt ảnh hưởng của phạm vi quan sát và khả năng điều tra chủ động.
Không gộp kết quả hai chế độ. `avg_total_reads` tính tổng lượt đã đặt chỗ và
lượt nạp trước khi có số liệu cho cả hai. `unknown_preload` đếm ca thiếu thông tin.
`above_15_total` đếm ca đã biết vượt 15 lượt khi tính cả phần nạp trước.

Ma trận gồm H0, B0, E2, A2, B1, B1-log ở N0, N1, N2. Các hệ thống LLM chạy
ba lần ở N1. Tổng cộng có 24 lượt chạy trên cùng danh sách incident. Ví dụ
kiểm tra một thư mục đã chạy xong mà không gọi LLM:

```bash
python -m eval.evaluator --data data/v5 --split dev --pred results/part6-dev-v5/predictions/dev --check-comparison --out results/part6-dev-v5/evaluation
```

Lệnh trả mã lỗi khi lệch hệ thống, giao thức, ID, số lượt, model, temperature,
thiếu prediction hoặc vi phạm ngân sách. Đây là kiểm tra cấu trúc và khai báo
trong manifest, không chứng minh các phản hồi đến từ API thật. Cần lưu riêng
các đợt giả lập, gắn phiên bản dữ liệu và khóa mã nguồn trước benchmark chính thức.
