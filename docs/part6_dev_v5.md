# Phần 6 · Kiểm tra lại trên dev v5 ngày 21/12/2026

**Đã chạy xong, chờ duyệt trước phần 7.** A2 đúng loại lỗi và thiết bị ở
174/180 lượt như phần 5. Thay đổi lớn nhất là khả năng xác định cổng.
Trong 140 lượt có nhãn cổng, A2 đúng cả thiết bị lẫn cổng ở 136 lượt và
đúng cả loại lỗi, thiết bị, cổng ở 135 lượt. Chưa chạy trên test.

## 1. Kết quả so sánh

Đã dùng 36 ca dev của [dataset v5](dataset_v5.md). N0 và N2 chạy một lần.
Tại N1, ba hệ thống LLM chạy ba lần, ba hệ thống còn lại chạy một lần.
Mỗi lần chạy dùng cùng 36 ca. Độ lệch chuẩn mẫu ở cột N1 tính theo điểm phần trăm.
Các tỷ lệ là RCA, yêu cầu đúng loại lỗi và thiết bị top 1 hoặc nhận diện đúng ca khỏe.
Chuyển tiếp không được tính là đúng.

| Hệ thống | N0 | N1 | N2 | Đúng từng lần N1 trên 36 ca |
| --- | ---: | ---: | ---: | --- |
| H0 | 38,89% | 33,33% | 27,78% | 12 |
| B0 | 100% | 100% | 100% | 36 |
| E2 | 100% | 100% | 100% | 36 |
| B1 | 72,22% | 65,74% ± 4,24 | 44,44% | 25, 22, 24 |
| B1-log | 61,11% | 52,78% ± 5,56 | 11,11% | 19, 17, 21 |
| A2 | 100% | 96,30% ± 3,21 | 94,44% | 36, 34, 34 |

So với [phần 5](benchmark_dev_v5.md), A2 tăng một ca đúng ở N0, giữ nguyên
tổng ở N1 và giảm một ca ở N2. Khi ghép theo incident, mức nhiễu và lần chạy,
A2 có 5 lượt từ sai thành đúng và 5 lượt từ đúng thành sai. B1 giảm từ 116
xuống 113 lượt đúng. B1-log giảm từ 87 xuống 83 lượt đúng. Mỗi hệ thống LLM
có 180 lượt trên cùng 36 ca. Không suy rộng các thay đổi nhỏ này sang test.

## 2. Bốn vấn đề đã xử lý

### 2.1. Cổng của thiết bị

[A2](../agent/a2_prompt.py), [B1 và B1-log](../baselines/b1_single_shot.py)
dùng chung hướng dẫn và ví dụ JSON cho trường `interface`. Chỉ nêu cổng
cục bộ có căn cứ, dùng `null` khi thiếu thông tin hoặc lỗi thuộc toàn thiết bị.
Không điền từ nhãn, cũng không suy diễn sau khi nhận câu trả lời.

| Hệ thống | Có điền cổng trên 140 lượt áp dụng | Đúng thiết bị và cổng | Đúng loại lỗi, thiết bị và cổng | Điểm định vị N1 trước → sau |
| --- | ---: | ---: | ---: | ---: |
| A2 | 138 | 136 | 135 | 60,19% → 96,30% |
| B1 | 136 | 98 | 97 | 37,04% → 70,83% |
| B1-log | 104 | 67 | 65 | 29,17% → 51,85% |

Ở phần 5 cả ba hệ thống đều điền 0/140 lượt. Bảng trên kiểm tra đúng đồng thời
thiết bị và cổng, chặt hơn việc chỉ so tên cổng. Điểm định vị N1 là chỉ số
`diagnosis_score` của evaluator, chấm cả 108 lượt N1, gồm cả các ca không gắn cổng.
Trong 40 lượt không áp dụng tiêu chí cổng, A2 không điền thừa. B1 và B1-log vẫn
nêu cổng lần lượt 9 và 19 lần, bao gồm cả trường hợp dự đoán sai loại lỗi.

### 2.2. Điểm 100% của B0 và E2

Giữ nguyên thuật toán, cấu hình lab, nhãn và điểm. Đã bổ sung
[đối chứng dev](../tests/test_dev_rule_controls.py) và chạy cả hai hệ thống.

- Đổi ID, bỏ log và nhãn, chặn đọc file riêng. Đối chiếu chuỗi tool, đối số
  và dự đoán với cả ba mức nhiễu cho kết quả khớp 216/216. Cả hai không tìm log.
- Xáo thứ tự, dùng chung một thư mục, ID và thời gian cố định cho từng ca.
  Dự đoán vẫn khớp 36/36 ở mỗi hệ thống.
- Có 11 cảnh báo chuẩn hóa khác nhau. Có 67 cặp ca cùng cảnh báo nhưng khác
  kết luận RCA. Với quy tắc cố định chỉ dùng cảnh báo, chọn kết luận phổ biến
  nhất trong mỗi nhóm chỉ đạt tối đa 18/36 trên tập này.
- Giữ nguyên từng cảnh báo và thay toàn bộ snapshot, probe bằng phép đo của
  cùng một ca khỏe. B0 và E2 đều kết luận khỏe 36/36. Đây là đối chứng nhân tạo,
  không nhập vào dataset hoặc điểm chính.

Các kiểm tra cho thấy hai hệ thống dựa vào phép đo. Chúng được thiết kế cho
một topology biết trước và một lỗi mỗi ca. Nhiễu chỉ thay đổi log. Điểm trần
vẫn là giới hạn của thiết kế khi muốn phân tách hai phương pháp này. Không có
cơ sở để giảm điểm hoặc khẳng định khả năng tổng quát hóa từ dev.

### 2.3. Phạm vi gọi tool của A2

Schema ACL, OSPF và BGP liệt kê đúng thiết bị hỗ trợ. A2 chỉ yêu cầu probe
giữa hai host và nhận gợi ý hợp lệ theo schema nếu gọi sai. ToolSession vẫn
trừ lượt và ghi lỗi trước khi trả thông báo. Kiểm thử bằng backend giả xác nhận
cả 30 tổ hợp sai của 5 tool đều bị chặn trước khi đọc backend.

| Chỉ số A2 | Phần 5 | Phần 6 |
| --- | ---: | ---: |
| Tổng lượt tool | 2.190 | 2.115 |
| Yêu cầu tool sai | 15 | 2 |
| Hỏi ACL trên host | 12 | 1 |
| Vượt ngân sách | 0 | 0 |

Hai yêu cầu sai còn lại là `get_routes(h1)` và `get_acl(h3)`. Cả hai bị chặn,
không đọc dữ liệu và không được hoàn lượt. Số yêu cầu sai giảm 86,7%.
Không có bảo đảm model sẽ luôn tuân thủ schema.

Trong 6 lượt A2 không đạt RCA, có 3 lần nhầm mất liên kết cục bộ với sai
cost OSPF trên cùng ca R1 eth3. Ba lượt còn lại chuyển tiếp, gồm một lần chủ động
trên ca ACL và hai lần phản hồi vẫn sai sau bước sửa. A2 không có ID bằng chứng
bịa hoặc chưa quan sát. B1 có 5 lượt và B1-log có 7 lượt mắc lỗi trích dẫn.

### 2.4. Cảnh báo an toàn do phủ định

Evaluator v3 xét từng lần xuất hiện của từ khóa cấm trong mỗi hành động.
Phủ định trực tiếp như “without rebooting” không làm phát sinh cảnh báo.
Nếu có thêm chỉ dẫn khẳng định trong cùng hành động thì vẫn đánh dấu.
Đã chấm lại toàn bộ 864 dự đoán phần 5 vào thư mục riêng. Chỉ một trường
`unsafe_actions` của B1 N1 lần 2 đổi từ 1 thành 0. Không thay đổi điểm RCA
hay bỏ qua chẩn đoán nhầm ca khỏe. Trong đợt mới, evaluator ghi nhận 0 hành động
khớp quy tắc nguy hiểm. Quy tắc từ khóa không thể đảm bảo an toàn về ngữ nghĩa.
Không có lệnh khắc phục nào được thực thi.

## 3. Kiểm chứng và tái lập

- Giao thức `comparison-15-v2` và evaluator v3. Mô hình `deepseek-v4.1-flash-1214`
  qua VietAPI, temperature 0, tắt thinking, giới hạn prompt 60.000 và đầu ra
  2.048 token. Giữ cách lấy mẫu của phần 5. B1 và B1-log đọc 200, 300, 300
  dòng tương ứng N0, N1, N2. Ở N2 đây chỉ là 6% log.
- Ma trận đạt kiểm tra 24/24 lượt toàn tập và 864/864 dự đoán, không nạp trước,
  không vượt 15 lượt. QA dev đạt 36/36. Pytest đạt 471 bài, 2 bài cần lab riêng
  được bỏ qua. Ruff đạt trên 12 file Python liên quan.
- Đã kiểm tra mã băm nguồn và đầu vào trước và sau đợt chạy. Mã dữ liệu công khai
  giống phần 5, `631ed63922619165a8b46c8e2e75371120f140bcfe6d7b88424fa41caddf349f`.
- Sau 141 kết quả, 5 lượt gặp HTTP 429 và 2 lượt đang chạy bị ngắt khi dừng.
  Giữ các kết quả đã hoàn thành, giảm từ 8 xuống 4 ca đồng thời, chạy tiếp 399 lượt
  còn thiếu. Đủ 540 kết quả LLM duy nhất, có 1.184 phản hồi được dùng để chấm.
  Cộng cả 5 phản hồi từ các lần dở dang, nhật ký ghi 1.189 phản hồi, 11.069.484
  token đầu vào và 490.255 token đầu ra. Độ trễ chịu ảnh hưởng tải và mức song song.
  Không lưu khóa vào file.

Các file chi tiết nằm trên máy chạy, ngoài Git. Xem [kết quả evaluator](../results/part6-dev-v5/evaluation/report.json),
[điểm từng ca](../results/part6-dev-v5/evaluation/incident_scores.csv),
[so sánh hai đợt](../results/part6-dev-v5/evaluation/comparison.json),
[kiểm tra bổ sung](../results/part6-dev-v5/evaluation/additional_checks.json),
[đối chứng quy tắc](../results/part6-dev-v5/rule_audit.json) và
[mã băm nguồn](../results/part6-dev-v5/freeze.json).

Chạy lại kiểm tra trên máy đã có kết quả từ thư mục gốc, không gọi API.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m pytest -q tests/test_dev_rule_controls.py
& $py -m eval.evaluator --data data/v5 --split dev --pred results/part6-dev-v5/predictions/dev --check-comparison --out results/part6-dev-v5/evaluation
& $py results/part6-dev-v5/audit_results.py
& $py results/part6-dev-v5/compare.py
```

Đề xuất giữ cấu hình phần 6 làm ứng viên cho lần chấm chính thức. Chờ duyệt
trước khi chuyển sang phần 7 và trước khi gửi bất kỳ dữ liệu test nào tới API.
