# Đề tài B2 — ReAct Agent định vị nguyên nhân sự cố mạng

Hệ thống ReAct Agent (xây dựng bằng **LangGraph** + **DeepSeek API**) định vị thiết bị gây lỗi (*root-cause node*) và loại lỗi (*failure type*) trên lab **Containerlab + FRRouting**, kèm bằng chứng kiểm chứng được và khuyến nghị xử lý an toàn.

- Proposal: [Group1_B2_Proposal.pdf](Group1_B2_Proposal.pdf)
- Kế hoạch triển khai & phân công: [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md)
- Thiết kế mạng & IP Plan: [docs/network_design.md](docs/network_design.md)
- Data Contract (chuẩn 10 tool & schema): [docs/data_contract.md](docs/data_contract.md)
- Hướng dẫn dùng tools & evaluator: [docs/tools_and_eval.md](docs/tools_and_eval.md)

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
├── demo/               # CLI/UI demo chế độ Live & Replay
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

## Giải nén Dataset v3 (117 incidents: 36 `dev` / 81 `test`, 100% config-disjoint)

Bản đóng gói hiện tại nằm tại `data/releases/b2_dataset_v3.zip`. Giải nén vào `data/` để sử dụng ở chế độ Replay:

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

Khi chạy pipeline sinh dữ liệu với `--resume`, incident có phiên bản nhiễu cũ sẽ được sinh lại.
Pipeline chỉ thêm incident vào index sau khi xác nhận tác động của kịch bản, thu thập
telemetry thành công và qua QA. Có thể dùng `--resume` để chạy tiếp các ca chưa đạt.

## Tools & đánh giá

Mọi hệ thống (H0, B0, B1, B1-log, A2, E1, E2) đọc dữ liệu mạng **chỉ qua 10 tool chỉ đọc** và được chấm bằng **cùng một evaluator**. Hướng dẫn chi tiết và code mẫu: [docs/tools_and_eval.md](docs/tools_and_eval.md).

- `tools/replay_backend.py` / `tools/live_backend.py`: trả lời 10 tool từ incident đã lưu / từ lab thật.
- `tools/network_tools.py`: `ToolSession` cho agent và baseline (giới hạn 15 lần gọi, ghi `runtime_metrics`).
- `eval/evaluator.py`: chấm `prediction.json` (accuracy, localization, NIKA, bằng chứng, an toàn, hiệu quả).

```bash
# Thử 10 tool trên một incident
python -m tools.replay_backend data/dev/inc_0001 --self-test --noise N2

# Chấm điểm các prediction.json
python -m eval.evaluator --data data --split dev --pred results/predictions/dev --out results/eval_dev
```

**Chống rò rỉ dữ liệu:** chỉ `eval/` (và test) được đọc `label.json` và `labels_index.json`; `ReplayBackend` chặn cứng hai file này. Mọi tinh chỉnh chỉ làm trên `dev`, **khóa chặt `test`** tới lượt benchmark chính thức.

## Kiểm thử nhanh

```bash
pytest
```

Các test trên dữ liệu thật (`data/dev`) tự skip nếu chưa giải nén dataset.
