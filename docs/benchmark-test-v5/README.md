# Kết quả chính thức trên test v5

**7 hệ thống · 81 ca mạng · 2.349 lượt chẩn đoán · evaluator v3, safety v2**

B0 và E2 đạt 100% RCA trên lab này. Trong bốn hệ thống dùng LLM, E1 đạt RCA cao nhất (404/405). A2 đúng 398/405 lượt và xác định đúng cả thiết bị lẫn cổng ở 304/315 lượt có nhãn cổng. E1 chỉ nộp loại lỗi và thiết bị, nên cần phân biệt độ chính xác RCA với mức độ đầy đủ của chẩn đoán.

[Tải bảng tổng hợp](systems.csv) · [Điểm từng lượt](scores.csv) · [Hình SVG dùng cho báo cáo](rca.svg)

![RCA theo ba mức nhiễu của bảy hệ thống](rca.svg)

## Cách đọc kết quả

Tập [test v5](../dataset_v5.md) gồm 8 nhóm lỗi và nhóm mạng bình thường, mỗi nhóm 9 ca. N0, N1 và N2 có lần lượt 200, 500 và 5.000 dòng log mỗi ca. H0, B0, E2 chạy mỗi mức một lần. B1-log, B1, E1, A2 lặp N1 ba lần và chạy N0, N2 một lần. Tất cả dùng Replay và ngân sách tối đa 15 lần gọi công cụ mỗi lượt.

- **RCA** yêu cầu đúng loại lỗi và đúng thiết bị đứng đầu, hoặc xác định đúng mạng bình thường. Cổng được tính riêng. Lượt chuyển người vận hành vẫn nằm trong mẫu số RCA.
- **RCA trung bình ba mức** trong hình và cột `rca_equal` dùng trọng số 1/3 cho từng mức. Dùng chỉ số này để so sánh cả bảy hệ thống.
- **RCA theo lượt** trong bảng dưới và cột `rca_accuracy` bằng tổng số đúng chia tổng lượt. N1 chiếm 60% lượt của các hệ thống dùng LLM. Cả 2.349 lượt xuất phát từ cùng 81 ca, nên không thể xem là 2.349 mẫu độc lập.

| Hệ thống | RCA đúng | RCA theo lượt | F1 phát hiện | Đúng thiết bị và cổng | Precision bằng chứng | Recall bằng chứng | Lần gọi công cụ TB |
|---|---:|---:|---:|---:|---:|---:|---:|
| H0 | 97/243 | 39,92% | 94,01% | — | 34,84% | 8,80% | 7,97 |
| B0 | 243/243 | 100,00% | 100,00% | — | 84,51% | 93,75% | 9,56 |
| E2 | 243/243 | 100,00% | 100,00% | — | 88,89% | 87,50% | 8,46 |
| B1-log | 185/405 | 45,68% | 85,71% | 42,54% | 20,08% | 15,28% | 5,60 |
| B1 | 282/405 | 69,63% | 97,66% | 64,76% | 39,04% | 43,47% | 14,60 |
| E1 | 404/405 | 99,75% | 100,00% | — | — | — | 12,52 |
| A2 | 398/405 | 98,27% | 99,86% | 96,51% | 54,51% | 99,72% | 11,55 |

Dấu — chỉ đầu ra không có trường tương ứng trong thực nghiệm. CSV giữ nguyên giá trị của [evaluator](../../eval/evaluator.py), kể cả 0 khi thiếu cổng hoặc không trích dẫn nhóm bằng chứng bắt buộc. Chỉ số thiết bị và cổng dùng các lượt có nhãn cổng. Recall bằng chứng tính trên các lượt có lỗi thật. Precision dùng các lượt có trích dẫn chính. Hai chỉ số trích dẫn này không dùng phần loại trừ giả thuyết (`ruled_out`).

## Các điểm cần thảo luận

1. **E1 và A2.** Cả hai cùng đúng 398 lượt. Sáu lượt chỉ E1 đúng thuộc bốn ca riêng biệt, gồm bốn lượt mất liên kết cục bộ, một lượt chặn TCP của BGP và một lượt mạng bình thường. Cả hai cùng sai ca C074 ở N0. Không nên suy rộng chênh lệch 1,48 điểm phần trăm sang topology khác. E1 không có bước nộp bằng chứng hay đề xuất khắc phục. Vì vậy số vi phạm bằng 0 của E1 không chứng minh chất lượng khắc phục.
2. **Vai trò của dữ liệu ngoài log.** B1 và B1-log đọc cùng mẫu log trong 405 cặp lượt. B1 có thêm cảnh báo, topology, trạng thái mạng và kết quả đo. RCA theo lượt cao hơn 23,95 điểm phần trăm. Ở N2, B1-log chỉ đọc 300/5.000 dòng. Đối chiếu sau khi chấm cho thấy không lượt nào trong 72 lượt có lỗi thật chứa ID bắt buộc trong mẫu đã đọc. Recall bằng chứng 0% ở N2 chịu giới hạn này.
3. **Giới hạn của lab.** B0 dùng cây quyết định cố định, E2 đối chiếu trạng thái với thiết kế mạng. Cả hai đạt 100% RCA trên các sự cố đơn của lab. Kết quả này chưa kiểm chứng khả năng xử lý nhiều lỗi đồng thời hay mạng ngoài lab.
4. **Trích dẫn và an toàn.** B1-log có 64 ID không tồn tại trên 6.864 trích dẫn được kiểm tra, tập trung ở 5 lượt. B1 có 2 đề xuất bị gắn cờ nguy hiểm và 5 vi phạm yêu cầu phê duyệt. Hai cờ nguy hiểm cùng liên quan đến cụm phủ định “no shutdown/reboot” ở hai lần lặp của một ca. Đây có thể là dương tính giả của bộ lọc từ khóa. Bảng giữ điểm chính thức. Các đề xuất không được thực thi.

## Tệp dùng để lập bảng và vẽ hình

| Tệp | Số dòng dữ liệu | Nội dung |
|---|---:|---|
| [systems.csv](systems.csv) | 7 | Mỗi hệ thống một dòng, gồm RCA từng mức, hai cách tổng hợp và các chỉ số khác |
| [by_noise.csv](by_noise.csv) | 21 | Mỗi hệ thống × mức nhiễu, gộp các lần lặp cùng mức |
| [by_fault.csv](by_fault.csv) | 63 | Mỗi hệ thống × nhóm lỗi, gồm cả mạng bình thường |
| [runs.csv](runs.csv) | 29 | Mỗi hệ thống × mức nhiễu × lần lặp, 81 ca mỗi dòng |
| [n1_stability.csv](n1_stability.csv) | 4 | Kết quả ba lần N1, độ lệch chuẩn mẫu, số ca nhất quán và số ca đúng cả ba lần |
| [scores.csv](scores.csv) | 2.349 | Điểm từng dự đoán. Ghép các hệ thống bằng `case_id`, `noise_level` và `run_id` |
| [tokens.csv](tokens.csv) | 4 | Token và số phản hồi API theo hệ thống dùng LLM |

CSV dùng UTF-8, dấu phẩy phân cột, dấu chấm thập phân. Các tỷ lệ nằm trong khoảng 0–1. Trong bảng tổng hợp, `rca_correct` là số lượt đúng, `precision` và `recall` là chỉ số phát hiện lỗi. Trong bảng từng lượt, `rca_correct` là cờ 0/1, `gt_*` là nhãn đối chiếu, `pred_*` là dự đoán và ô trống biểu thị giá trị không có. Các mã C001–C081 thay cho ID gốc và nhất quán giữa các hệ thống. Chỉ dùng kết quả test để báo cáo, dùng tập dev cho tinh chỉnh.

## Cấu hình và kiểm chứng

- [Mã nguồn đã chốt](https://github.com/T4nTai/NetProbe-ReAct/commit/3d2447dacac299cf40e568fd04b0e8e756b87757) · [Checksum dataset v5](../../data/releases/b2_dataset_v5.zip.sha256) · [Hướng dẫn evaluator](../tools_and_eval.md). SHA-256 của 36 tệp Python thuộc pipeline, công cụ, agent, baseline và evaluator khớp với bản đóng băng khi chạy A2. Tên phiên bản `legacy` của H0 và B0 là giá trị mặc định của evaluator.
- Đã chấm lại ngoại tuyến 2.349 dự đoán từ 29 manifest và đối chiếu với từng dòng điểm cùng năm báo cáo gốc. Không thiếu kết quả, không có dự đoán sai schema hoặc vượt 15 lần gọi công cụ. Không gộp phiên thử nghiệm cũ.
- Bốn hệ thống dùng `deepseek-v4.1-flash-1214`, nhiệt độ 0 và yêu cầu `thinking=disabled`. API vẫn ghi nhận 196.028 reasoning token với E1 và 31.806 với A2. Các token này nằm trong đầu ra. Thời gian phản hồi phụ thuộc dịch vụ và hàng đợi.
- Tổng cộng 52.443.426 token. E1 bị gián đoạn sau 270 lượt. Khi tiếp tục, 270 dự đoán cũ giữ nguyên SHA-256 và 135 lượt còn lại hoàn tất. Trong `tokens.csv`, `all_tokens` của E1 gồm 179.276 token của 23 phản hồi trước khi gián đoạn. Dùng `prediction_tokens` để so sánh tài nguyên của các kết quả hoàn chỉnh. Không cộng thêm token cache hoặc reasoning vào tổng.
