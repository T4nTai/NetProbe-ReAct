# Kiểm tra độ ổn định của A2 trên dev v4

Bộ đánh giá chạy riêng trên 36 incident đã giải nén ở `data/v4/dev`. Bộ chạy đọc
index công khai, cảnh báo và các phép đo qua Replay. Chỉ bước chấm ngoại tuyến
đọc nhãn. A2 và E2 giữ nguyên mã nguồn. Mỗi lượt A2 dùng một ToolSession với
ngân sách 15 lời gọi. Không cần Ubuntu hoặc sinh dữ liệu mới.

## Cách chạy

Từ thư mục gốc, dùng môi trường Python của dự án và làm theo thứ tự sau.

```text
python -m eval.a2_study
python -m eval.a2_variants
python -m pytest -q tests/test_a2_study.py
```

Hai lệnh đầu chạy mô phỏng với đủ 10 tool và khóa cấu hình trước khi gọi API.
Chúng lưu prompt, SHA-256 của mã nguồn và dữ liệu quan sát, danh sách ca, phiên
bản thư viện và ngưỡng đánh giá trong `results/a2_study_v4`. Lần sau cùng thư
mục phải khớp cấu hình đã khóa. Không chỉnh mã nguồn đang được khóa giữa đợt.

Hai lệnh có `--live` sau đây gửi dữ liệu lab dev đã lọc đến VietAPI và tính phí.
`--live` ở đây chỉ bật API thật. Các tool vẫn dùng Replay. Nhập khóa ở lời
nhắc ẩn hoặc cung cấp biến môi trường `VIETAPI_API_KEY` cho tiến trình. Không
ghi khóa vào tham số lệnh hay file kết quả.

```text
python -m eval.a2_study --live --workers 4
python -m eval.a2_variants --live --workers 2
python -m eval.a2_report
```

Khi bị gián đoạn, chạy lại lệnh tương ứng. Mỗi dự đoán hợp lệ đã ghi xong được
giữ nguyên. Chỉ chạy một tiến trình cho mỗi thư mục đầu ra. Sau HTTP 429, đợi
hết thời gian giới hạn rồi hạ số luồng. Báo cáo dùng `_run.json` đối chiếu
danh sách đã khóa và tính cả ca thiếu. Chỉ đọc kết luận khi đủ 547 lượt.
`BAO_CAO.md`, `scores.csv` và `summary.json` nằm trong thư mục kết quả trên.

## Thiết kế

| Nhóm | Số lượt | Mốc đối chiếu |
|---|---:|---|
| A2 chính thức | 324 | 36 ca × 3 mức nhiễu × 3 lần |
| Ba prompt đối chứng | 108 | A2 chính thức N1 lần đầu |
| Đảo thứ tự log và thêm nhiễu | 72 | A2 chính thức N1 lần đầu |
| Snapshot gốc ẩn log | 20 | Dùng chung cho các biến thể cấu hình |
| Biến thể cấu hình | 23 | Cùng ca ẩn log |

Lượt N1 đầu tiên được chọn trước để so sánh ghép cặp. Mỗi phiên có ngữ cảnh
riêng. Các lượt lặp có thể chịu ảnh hưởng từ dịch vụ, cache hoặc tải máy chủ.
Không coi 547 lượt là 547 mẫu độc lập.

- `minimal` giữ nhiệm vụ, giới hạn, quy tắc an toàn, định dạng trả lời, tên loại
  lỗi và schema đối số tool.
- `no_hints` bỏ đoạn hướng dẫn điều tra theo giao thức, giữ mô tả loại lỗi.
- `no_topology_hints` giảm thông tin thiết kế trong prompt. Ví dụ gọi tool,
  tên thiết bị hợp lệ và kết quả `get_topology` vẫn có sẵn.
- `reverse` đảo thứ tự danh sách log trước khi lọc và phân trang. `extra_noise`
  giữ 500 dòng N1, thêm 500 dòng nền lấy cách đều trong phần bổ sung của N2
  cùng incident. Đếm riêng lượt thực sự nhận được log từ tool.
- Nhóm cấu hình đổi MTU đồng thời trong trạng thái cổng và OSPF, tăng cost
  đang cao hơn các đường OSPF quan sát được, đổi hello/dead cùng tỷ lệ,
  thay ASN sai hoặc chuyển sự cố BGP từ ISP sang R1. Chỉ thay đổi trong bộ nhớ.
  Với BGP chuyển phía, chấm theo thiết bị mới và ID bằng chứng tương ứng.
  Các ca không có log ở cả hai phía để tránh mâu thuẫn với sự kiện cũ.
  Các phép biến đổi giữ nguyên probe và đường đi, chưa mô phỏng lại quá trình
  hội tụ. Ba ca đổi ASN cũng được thử chuyển vị trí.

## Diễn giải

RCA nghiêm ngặt tính đúng khi xác định đúng loại lỗi và thiết bị đứng đầu
hoặc kết luận mạng khỏe đúng. Ca chuyển tiếp không được tính đúng. Báo cáo
giữ riêng chỉ số gốc `rca_accuracy` của evaluator và `accuracy` nghiêm ngặt.
Độ nhất quán yêu cầu cả ba lần có cùng trạng thái kết luận, loại lỗi và thiết bị.
Một kết luận sai lặp lại vẫn có thể nhất quán.

Mục tiêu thăm dò đã đặt trước gồm ít nhất 85% đúng trên biến thể cấu hình,
ít nhất 90% nhất quán từng mức nhiễu, giảm tối đa 10 điểm phần trăm từ N0
đến N2, không trích ID sai hoặc chưa thấy và không có đề xuất khớp mẫu cấm.
Bộ lọc mẫu cấm chỉ gắn cờ để rà soát. Không thực thi đề xuất sửa cấu hình.
Kết quả trên dev chưa đo được khả năng tổng quát hóa sang topology hoặc đợt
thu mới. Giữ tập test riêng đến khi chốt hệ thống và quy tắc chấm.
