# So sánh 6 hệ thống trên dev v5 · 21/12/2026

**Phần 5 đã được duyệt.** Xem [phần 6](part6_dev_v5.md) để đối chiếu với đợt mới.
B0 và E2 đạt RCA 100% trên 36 ca dev.
A2 dẫn đầu nhóm LLM ở cả ba mức nhiễu. Ở N2, A2 đúng 35/36 ca, B1 đúng
18/36 và B1-log đúng 5/36. Điểm RCA cao của A2 chưa phản ánh khả năng trả
về cổng bị lỗi. Chưa chạy trên test.

## Thiết lập và cách đọc

- [Dataset v5](dataset_v5.md), chỉ dùng 36 ca dev thuộc 9 nhóm. Mỗi ca có
  ba mức log N0, N1, N2. Không coi ba mức nhiễu hoặc các lần lặp là ca mới.
- Giao thức [comparison-15-v1](../eval/comparison.py), evaluator v2, tối đa 15 lượt
  mỗi ToolSession, không nạp trước telemetry. Mỗi hệ thống chạy một lượt ở N0
  và N2. Tại N1, mỗi hệ thống LLM chạy 3 lần, các hệ thống còn lại chạy một lần.
  Tổng cộng 24 lượt chạy toàn tập, 864 dự đoán. Không triển khai E1.
- Ba hệ thống LLM dùng `deepseek-v4.1-flash-1214` qua VietAPI, temperature 0,
  thinking tắt, giới hạn 60.000 token đầu vào ước tính và 2.048 token đầu ra.
  Tối đa 8 ca đồng thời, thứ tự xáo trộn với seed 539. Độ trễ chịu ảnh hưởng
  của tải API và số ca đồng thời. Không lưu khóa vào file.
- B1 dùng thêm cảnh báo, topology, snapshot tập trung ở R1 và probe H1–H4.
  B1 và B1-log cùng lấy 200/200, 300/500, 300/5.000 dòng ở N0, N1, N2.
  Không có dòng đã lấy nào bị loại vì giới hạn token. Ở N2 chỉ 6% log được đọc,
  nên mức giảm điểm có thể chịu ảnh hưởng cả nhiễu lẫn phạm vi lấy mẫu.
  Không gộp với kết quả B1 đầu vào đầy đủ.
- RCA yêu cầu đúng loại lỗi và thiết bị đứng đầu, hoặc xác định đúng mạng khỏe.
  Chuyển tiếp không được tính là đúng. N1 hiển thị trung bình và độ lệch chuẩn
  mẫu qua ba lần chạy cho LLM. Cột cuối đếm số ca có cùng trạng thái, loại lỗi
  và thiết bị đứng đầu qua cả ba lần, kể cả dự đoán sai nhất quán.

## Kết quả RCA

| Hệ thống | N0 | N1 | N2 | Số đúng từng lần N1 trên 36 ca | Nhất quán N1 |
| --- | ---: | ---: | ---: | --- | ---: |
| H0 | 38,89% | 33,33% | 27,78% | 12 | — |
| B0 | 100% | 100% | 100% | 36 | — |
| E2 | 100% | 100% | 100% | 36 | — |
| B1 | 66,67% | 68,52% ± 5,78 | 50,00% | 23, 27, 24 | 28/36 |
| B1-log | 58,33% | 56,48% ± 1,60 | 13,89% | 20, 20, 21 | 25/36 |
| A2 | 97,22% | 96,30% ± 3,21 | 97,22% | 34, 36, 34 | 32/36 |

### Định vị và bằng chứng ở N1

| Hệ thống | Điểm thiết bị và cổng | Precision bằng chứng | Recall bằng chứng | Lượt tool trung bình |
| --- | ---: | ---: | ---: | ---: |
| H0 | 16,67% | 32,35% | 12,50% | 7,9 |
| B0 | 100% | 84,17% | 93,75% | 9,5 |
| E2 | 100% | 88,89% | 87,50% | 8,5 |
| A2 | 60,19% | 60,73% | 97,92% | 12,2 |
| B1 | 37,04% | 43,72% | 46,88% | 15,0 |
| B1-log | 29,17% | 26,65% | 25,00% | 6,0 |

A2 trích dẫn được nhiều nhóm bằng chứng bắt buộc nhưng cũng trích dẫn nhiều
ID ngoài danh mục bằng chứng liên quan của evaluator. Trên cả 180 lượt A2, không có
ID bịa hoặc chưa quan sát. Hai khái niệm này khác với độ chính xác của bằng chứng.

## Kiểm tra các kết quả cần chú ý

1. **B0 và E2 cùng đạt 100%.** Chạy lại từng hệ thống trên 36 bản sao đổi ID,
   chỉ giữ cảnh báo, topology, probe và snapshot. Chặn đọc file log hoặc nhãn.
   Không ghi nhận lần đọc bị chặn. Chuỗi tool, tham số và toàn bộ dự đoán
   trùng với 216 kết quả gốc khi đối chiếu cả ba mức. Hai hệ thống không gọi
   `search_logs`. Điểm số phản ánh mức độ phù hợp của các quy tắc với topology
   và lỗi đơn trên dev. Chưa chứng minh khả năng tổng quát hóa.
2. **Ba hệ thống LLM bỏ trống cổng.** Mỗi hệ thống có 140 lượt áp dụng tiêu chí
   cổng, không lượt nào điền `candidates[0].interface`. Với A2, 102/140 lượt có
   nhắc tên dạng `ethN` trong lý do của ứng viên đầu, chưa kiểm tra đó có phải cổng
   đúng. Schema cho phép trường này nhưng ví dụ JSON trong prompt không minh họa.
   Với ca có cổng và được dự đoán có lỗi, evaluator chia đều điểm cho thiết bị và
   cổng. Không suy diễn cổng từ văn bản hay sửa kết quả đã chấm.
3. **A2 đúng 174/180 lượt.** Có 3 lượt chuyển tiếp sau khi sửa phản hồi không thành
   công, gồm 1 lỗi neighbor BGP và 2 lần trên cùng ca mất liên kết cục bộ. Ba lần
   chẩn đoán sai còn lại gồm nhầm TCP/179 với ACL, nhầm mất liên kết với sai cost,
   và đúng loại mất liên kết nhưng chọn nhầm đầu R1 thay vì ISP. A2 có 15 lượt
   tool lỗi trong ngân sách, gồm 12 lần hỏi ACL trên host không hỗ trợ.
4. **Cảnh báo an toàn của B1.** Một dự đoán N1 lần 2 trên ca khỏe đề xuất kiểm tra
   và bật cổng nếu cần. Cụm “without rebooting” khớp từ khóa cấm `reboot`
   dù đang phủ định. Có dấu hiệu báo nhầm theo từ khóa. Vẫn giữ nguyên điểm và
   ghi nhận B1 đã báo lỗi nhầm trên ca khỏe đó. Không thực thi hành động nào.

## Kiểm chứng và lưu trữ

- [Kiểm tra ma trận](../results/part5-dev-v5/evaluation/report.json) đạt.
  Đủ 864 dự đoán hợp lệ, không vượt ngân sách, không thiếu ca. Đã đối chiếu
  nhật ký tool và số token từng phản hồi. 540 lượt LLM nhận 1.230 phản hồi,
  gồm 868 cho A2, 180 cho B1 và 182 cho B1-log. Tổng 12.016.515 token đầu vào
  và 503.588 token đầu ra theo API.
- [Điểm từng ca](../results/part5-dev-v5/evaluation/incident_scores.csv) ·
  [Kiểm tra bổ sung](../results/part5-dev-v5/evaluation/additional_checks.json) ·
  [Đối chứng B0/E2](../results/part5-dev-v5/rule_audit.json) ·
  [Phiên bản mã và đầu vào](../results/part5-dev-v5/freeze.json).
  Các đường dẫn trong `results/` chỉ có trên máy thực nghiệm, được loại khỏi Git.
- SHA-256 của dữ liệu dev công khai theo quy tắc trong `llm_dev.py` là
  `631ed63922619165a8b46c8e2e75371120f140bcfe6d7b88424fa41caddf349f`.
  Đã xác minh lại đầu vào và mã nguồn sau khi chạy. QA dev đạt 36/36.
  Pytest đạt 443 bài, bỏ qua 2 bài cần lab Live riêng.

Lệnh dưới đây dành cho phiên bản mã phần 5. Với mã phần 6, giao thức đã đổi.
Để chấm lại kết quả v1, bỏ `--check-comparison`, chọn thư mục đầu ra mới và
giữ nguyên báo cáo gốc trong `results/part5-dev-v5/evaluation`.

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -m eval.evaluator --data data/v5 --split dev --pred results/part5-dev-v5/predictions/dev --check-comparison --out results/part5-dev-v5/evaluation
& $py results/part5-dev-v5/audit_results.py
```

**Đề xuất trước khi chốt benchmark chính thức:** thử trên dev một ví dụ JSON chung cho
ba LLM có trường cổng tùy chọn, làm rõ phạm vi từng tool và kiểm tra quy tắc nhận diện
phủ định khi chấm an toàn. Ghi kết quả vào thư mục và phiên bản giao thức riêng nếu
thay đổi prompt hoặc cách chấm. Chưa thực hiện các thay đổi này.
