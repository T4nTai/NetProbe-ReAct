# Thử nghiệm A2-Hybrid trên dev v5

A2-Hybrid kết hợp quy trình điều tra của [A2](../agent/a2_react.py) với ba ý tưởng
từ phiên bản của Nguyễn Tấn An ở [4f19fb0](https://github.com/T4nTai/NetProbe-ReAct/commit/4f19fb0).
Agent gọi hàm theo schema, nhận lời nhắc khi chưa hành động và loại trừ các giả thuyết
bằng quan sát. Nhánh này giữ tên `A2` cho bản đối chứng và giữ nguyên ma trận sáu hệ
thống của thí nghiệm chính thức.

## Từ cảnh báo đến kết luận

1. [A2Hybrid](../agent/a2_hybrid.py) nhận cảnh báo đã lọc và một `ToolSession`.
   Bản so sánh thêm cùng `LAB_CONTEXT` như A2 phần 6. Agent chưa có bất kỳ kết quả
   truy vấn nào khi bắt đầu.
2. [Prompt](../agent/a2_hybrid_prompt.py) yêu cầu đưa ra 2–3 giả thuyết hợp lý và
   chọn phép kiểm tra giúp phân biệt chúng. Lịch sử gửi tới mô hình chỉ chứa cảnh báo,
   hướng dẫn, các yêu cầu và phản hồi đã lọc trong phiên.
3. [Bộ kết nối](../agent/a2_native_tools.py) dùng schema công cụ của dự án và bộ
   chuyển đổi LangChain cho `Diagnosis`. SDK OpenAI gửi trường `tools` qua cùng giao
   thức API như phần 6. Mỗi phản hồi công cụ giữ đúng `tool_call_id`. Tối đa 4 truy vấn
   mỗi lượt, 15 truy vấn mỗi incident. Tham số lỗi vẫn tốn lượt. Yêu cầu vượt giới hạn
   nhận phản hồi đã bỏ qua. Chỉ 10 công cụ mạng chỉ đọc được thực thi.
4. Có tối đa 2 lời nhắc khi mô hình không gọi hàm. Mỗi incident giới hạn 25 phản hồi
   LLM. Khi hết lượt kiểm tra, agent chỉ cung cấp hàm `submit_diagnosis`.
5. Mô hình phải gửi kết luận riêng. Trộn kết luận với truy vấn sẽ huỷ cả lô.
   Hàm này không đọc telemetry và không tốn ngân sách công cụ mạng. Kiểm tra schema,
   ID bằng chứng chính và loại trừ, yêu cầu duyệt hành động, tối đa 3 ứng viên và cặp
   thiết bị–cổng theo topology. Cho sửa một lần rồi chuyển tiếp (`escalate`) khi vẫn sai.
   ID hợp lệ chỉ chứng minh quyền truy cập quan sát. Mức hỗ trợ cho kết luận cần đánh
   giá thêm bằng precision và recall.
6. Với máy chủ chỉ hỗ trợ JSON, chọn `A2Hybrid(native=False)` khi tạo agent.
   Không tự chuyển giao thức giữa incident. Thí nghiệm dưới đây dùng native xuyên suốt.

## Tái lập

Dùng môi trường Python của dự án và giải nén phần dev của archive v5 vào
`data/v5/dev`. Kiểm tra `data/v5/dev/index.json` tồn tại. Chạy ở thư mục gốc của
worktree. Lệnh không có `--run` chỉ kiểm tra dữ liệu, tạo manifest và đếm số lượt thiếu.

```powershell
python -m pytest -q tests/test_a2_hybrid.py tests/test_hybrid_dev.py tests/test_a2_react.py
python -m eval.hybrid_dev
python -m eval.hybrid_dev --run --pilot
python -m eval.hybrid_dev --run --workers 8
python -m eval.hybrid_report --baseline results/part6-dev-v5
```

Hai lệnh có `--run` gọi API có phí khi còn lượt thiếu. Nhập khóa qua lời nhắc ẩn.
Không đưa khóa vào dòng lệnh. Chỉ chạy một tiến trình cho mỗi biến thể. Chạy lại
cùng lệnh sẽ bỏ qua các dự đoán đã hoàn thành. Tệp `freeze.json` cố định mã nguồn
chẩn đoán, dữ liệu công khai và cấu hình. Nếu chúng thay đổi, dùng một thư mục
thử nghiệm riêng để tránh trộn các phiên bản.

Mô hình `deepseek-v4.1-flash-1214`, nhiệt độ 0, tắt thinking, giới hạn đầu ra 2.048
token, giới hạn đầu vào ước tính 60.000 token. Mỗi biến thể có 36 ca × 5 lượt,
gồm N0 một lần, N1 ba lần, N2 một lần. Tùy chọn `--variant A2-Native` hoặc
`--variant A2-Native-Nudge` trên hai module cho phép tách ảnh hưởng của lời nhắc
và hướng dẫn chọn giả thuyết trong thí nghiệm sau. Cả hai vẫn dùng kiểm tra đầu ra
của Hybrid. Chúng không cô lập riêng mọi thay đổi so với A2 cũ.

## Đọc báo cáo

Đối chứng cần `freeze.json` và `predictions/dev/A2` từ phần 6, gồm cả metadata.
[Trình so sánh](../eval/hybrid_report.py) dùng evaluator của dự án, từ chối báo cáo
khi thiếu lượt, ghép cùng incident, mức nhiễu và lần lặp. Kết quả cục bộ nằm ở
`results/hybrid-dev-v5/A2-Hybrid-comparison.json`. Chỉ evaluator đọc nhãn để chấm.
Cả dự đoán và tệp nhật ký đều nằm ngoài Git.

- RCA đúng cần đúng loại lỗi và thiết bị đầu tiên hoặc nhận diện đúng ca khỏe.
  Chuyển tiếp tính là sai. Điểm tổng trên 180 lượt cho N1 trọng số 3/5.
  Điểm cân bằng lấy trung bình của ba mức nhiễu.
- Độ ổn định N1 đếm incident có cùng trạng thái, loại lỗi và thiết bị top 1 ở cả
  ba lần. Báo cáo riêng số ca đúng cả ba lần để phân biệt ổn định và chính xác.
- Độ lệch chuẩn N1 dùng độ lệch chuẩn mẫu của ba tỷ lệ trên 36 ca. Các lượt lặp
  chia sẻ dữ liệu với nhau. Không xem 180 lượt là 180 sự cố độc lập.
- Số token và độ trễ tính theo lượt hoàn tất. Độ trễ chịu ảnh hưởng của thời điểm
  gọi API và số worker. A2 đối chứng là kết quả lịch sử.
