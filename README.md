# Đề tài B2 — ReAct Agent định vị nguyên nhân sự cố mạng

Hệ thống ReAct Agent (xây dựng bằng **LangGraph** + **DeepSeek API**) định vị thiết bị gây lỗi (*root-cause node*) và loại lỗi (*failure type*) trên lab **Containerlab + FRRouting**, kèm bằng chứng kiểm chứng được và khuyến nghị xử lý an toàn.

- Proposal: [Group1_B2_Proposal.pdf](Group1_B2_Proposal.pdf)
- Kế hoạch triển khai & phân công: [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)
- Thiết kế mạng & IP Plan: [docs/network_design.md](docs/network_design.md)
- Data Contract (chuẩn 10 tool & schema): [docs/data_contract.md](docs/data_contract.md)
- Hướng dẫn dùng tools & evaluator: [docs/tools_and_eval.md](docs/tools_and_eval.md)
- [NetProbe Dashboard](demo/README.md) hỗ trợ sơ đồ tương tác, 8 ca mô phỏng, Replay dev v3, H0/E2 và Live trên Ubuntu.

## Cấu trúc thư mục

```text
Big-Project/
├── lab/                # Topology Containerlab, cấu hình FRR chuẩn, scripts deploy/reset
│   ├── configs/
│   └── scripts/
├── datagen/            # Gieo 9 loại lỗi, sinh nhiễu N0/N1/N2, thu thập snapshot/log/probe
│   └── injectors/
├── tools/              # 10 tool chỉ đọc (ReplayBackend & LiveBackend) + schema evidence ID
├── baselines/          # Đối chứng nội bộ (H0, B0, B1, B1-log) & ngoài (E1, E2)
├── agent/              # ReAct Agent đề xuất (A2) với LangGraph + DeepSeek
├── eval/               # Evaluator thống nhất (Accuracy, NIKA, NetOpsBench, Safety) & plots
├── demo/               # Dashboard React + FastAPI cho Mô phỏng, Replay và Live
├── tests/              # Unit tests cho tools, verifier và evaluator
├── data/               # Dataset sinh ra (dev/, test/) - không commit lên git
├── results/            # Kết quả benchmark & biểu đồ - không commit lên git
└── docs/               # Tài liệu kỹ thuật (Data Contract, IP Plan, Design Baseline)
```

## Thiết lập môi trường (Linux)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# Điền DEEPSEEK_API_KEY vào file .env
```

Trên **Windows** (chỉ dùng chế độ Replay, không chạy lab), thay hai dòng đầu bằng:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

## Dataset v4

Archive [b2_dataset_v4.zip](data/releases/b2_dataset_v4.zip) chứa 36 incident
`dev` và 81 incident `test`. Mỗi nhóm trong 8 loại lỗi và nhóm mạng bình thường
có 4 ca dev và 9 ca test. Xem [manifest](data/releases/b2_dataset_v4.manifest.json)
và [SHA-256](data/releases/b2_dataset_v4.zip.sha256) để kiểm tra bản phát hành.

Giải nén vào thư mục riêng để tránh trộn ID ngẫu nhiên của v4 với ID số của v3.
Các lệnh bên dưới chạy từ thư mục gốc trên Windows và Linux.

```bash
python -m zipfile -e data/releases/b2_dataset_v4.zip data/v4
python -m datagen.qa data/v4/dev
python -m datagen.qa data/v4/test
python -m datagen.qa --check-disjoint data/v4
python -m eval.run_benchmark --system H0 --data data/v4 --split dev --noise N0 N1 N2 --out results/v4/predictions --evaluate
```

Runner dùng `data/` khi bỏ qua `--data`. Tập `test` chỉ dùng để chấm chính thức
sau khi chốt hệ thống. So sánh các hệ thống trên cùng phiên bản dữ liệu.

## A2 chính thức và dữ liệu v5

Hệ thống `A2` chỉ dùng [ReActAgent](agent/graph.py) của Nguyễn Tấn An.
Phiên bản `react-verified-v3` dùng LangGraph và bộ kiểm chứng bằng chứng, thiết bị,
cổng và quyền phê duyệt. Kết luận `no_fault` cần [bằng chứng ping trong phiên](docs/data_contract.md#hợp-đồng-của-a2-chính-thức).
Dùng `data/releases/b2_dataset_v5.zip` cho thực nghiệm
chính thức. Giải nén vào `data/v5/` và truyền `--data data/v5` cho runner.
Xem [hướng dẫn chấm điểm](docs/tools_and_eval.md) và [kế hoạch](IMPLEMENTATION_PLAN.md).
Dùng thư mục kết quả mới. Không tiếp tục một lượt chạy từ phiên bản cũ.

## Giải nén Dataset v3 (36 `dev` / 81 `test`)

Bản v3 nằm tại `data/releases/b2_dataset_v3.zip`. Giải nén vào `data/` để dùng
với các lệnh Replay mặc định bên dưới.

Dataset v3 được sinh trực tiếp trên lab Containerlab với nhiễu nền độc lập với nhãn thiết
bị gốc. Cả 117 incident đã qua QA và kiểm tra phân chia dev/test. Thông tin nguồn, kết quả
kiểm tra và checksum nằm trong `data/releases/b2_dataset_v3.manifest.json` và
`data/releases/b2_dataset_v3.zip.sha256`. Archive v2 lưu nhiễu cũ có dấu vết nhãn.

```bash
# Linux / macOS
unzip -o data/releases/b2_dataset_v3.zip -d data/

# Windows PowerShell
Expand-Archive -Force data/releases/b2_dataset_v3.zip -DestinationPath data/

# Kiểm tra toàn vẹn QA (kỳ vọng: 36 dev + 81 test, 0 lỗi, 0 overlap)
python -m datagen.qa data/dev
python -m datagen.qa data/test
python -m datagen.qa --check-disjoint data
```

Archive v3 vẫn có ID theo nhóm lỗi và mẫu cảnh báo cũ. Khi chạy benchmark, runner
xáo trộn thứ tự các ca có ID dạng số, ẩn ID, đường dẫn, mốc thời gian trong cảnh báo
và chuẩn hóa nội dung `degraded_or_alarm` trong đầu vào
chẩn đoán. Hãy sử dụng `ctx.alert` khi xây dựng prompt. File dự đoán vẫn dùng ID gốc.

Pipeline mới cấp ID ngẫu nhiên, thu thập theo thứ tự ID và tạo cảnh báo từ probe.
Để tách biệt với v3, lần sinh dữ liệu mới cần dùng `--out` trỏ đến thư mục riêng,
chẳng hạn `data/tmp/next`. Chạy tiếp bằng `--resume` với cùng thư mục. Pipeline
giữ ID của ca đã lưu, kiểm tra phiên bản bộ sinh cảnh báo và nhiễu, rồi chỉ đưa
incident vào index khi đã xác nhận tác động, thu thập thành công và qua QA.

Bộ sinh nhiễu phiên bản 4 dùng số dòng cố định ở N0/N1/N2, lần lượt là
200/500/5.000. Nếu có hơn 200 sự kiện thu thập, ca đó bị từ chối để tránh cắt mất
bằng chứng. Xem [quy tắc kiểm tra log](docs/data_contract.md) trước khi sinh dữ liệu.
Trước mỗi ca, pipeline kiểm tra ACL sau khi dọn, sức khỏe mạng và file log FRR sau
khi xóa nội dung. Nếu khôi phục sau một ca thất bại, pipeline loại ca đó và reset
lab. Nếu vẫn chưa xác nhận được trạng thái sạch sau reset, toàn bộ lượt sinh sẽ dừng.

## Tools & đánh giá

Mọi hệ thống (H0, B0, B1, B1-log, A2, E1, E2) đọc dữ liệu mạng **chỉ qua 10 tool chỉ đọc** và được chấm bằng **cùng một evaluator**. Hướng dẫn chi tiết và code mẫu: [docs/tools_and_eval.md](docs/tools_and_eval.md).

- `tools/replay_backend.py` / `tools/live_backend.py`: trả lời 10 tool từ incident đã lưu / từ lab thật.
- `tools/network_tools.py`: `ToolSession` cho agent và baseline (giới hạn 15 lần gọi, ghi `runtime_metrics`).
- `eval/evaluator.py`: chấm `prediction.json` (accuracy, localization, NIKA, bằng chứng, an toàn, hiệu quả).

```bash
# Thử 10 tool trên một incident
python -m tools.replay_backend data/dev/inc_0001 --self-test --noise N2

# Chạy E2 trên tập dev và chấm kết quả, không cần API key
python -m eval.run_benchmark --system E2 --split dev --noise N0 N1 N2 --evaluate

# Chấm điểm các prediction.json
python -m eval.evaluator --data data --split dev --pred results/predictions/dev --out results/eval_dev
```

**Chống rò rỉ dữ liệu:** chỉ `eval/` (và test) được đọc `label.json` và `labels_index.json`; `ReplayBackend` chặn cứng hai file này. Mọi tinh chỉnh chỉ làm trên `dev`, **khóa chặt `test`** tới lượt benchmark chính thức.

## Kiểm thử nhanh

```bash
pytest
```

Các test trên dữ liệu thật (`data/dev`) tự skip nếu chưa giải nén dataset.
