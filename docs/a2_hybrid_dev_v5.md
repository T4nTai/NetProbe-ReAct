# A2-Hybrid và A2 trên dev v5

**A2-Hybrid chẩn đoán đúng 180/180 lượt, A2 đúng 174/180 lượt.** Sáu lượt cải thiện
thuộc bốn sự cố. Hybrid dùng ít lượt kiểm tra mạng hơn 7,66% và nhiều token hơn 18,10%.
Giữ A2 làm đối chứng chính thức. Chưa có cơ sở suy rộng kết quả Hybrid sang test.

## Phạm vi

Chạy Hybrid qua VietAPI với `deepseek-v4.1-flash-1214`, temperature 0, thinking tắt.
Đối chứng dùng lại 180 dự đoán A2 của [phần 6](part6_dev_v5.md). Cả hai dùng cùng
36 incident dev v5, dữ liệu công khai có cùng SHA-256, cùng lab context, ngân sách 15,
giới hạn 2.048 token đầu ra và evaluator v3. Ghép cặp theo incident, mức nhiễu và
lần lặp. Xem [cách chạy và quy tắc chấm](a2_hybrid.md).

## Độ chính xác và độ ổn định

| Chỉ số | A2 phần 6 | A2-Hybrid |
|---|---:|---:|
| N0 | 36/36 | 36/36 |
| N1, ba lần | 36, 34, 34 | 36, 36, 36 |
| N1, trung bình ± độ lệch chuẩn mẫu | 96,30% ± 3,21 điểm | 100% ± 0 điểm |
| N2 | 34/36 | 36/36 |
| RCA gộp 180 lượt | 96,67% | 100% |
| RCA đặt trọng số bằng nhau cho ba mức | 96,91% | 100% |
| Ca đúng cả ba lần N1 | 33/36 | 36/36 |
| Đúng thiết bị và cổng khi có nhãn cổng | 136/140 | 140/140 |
| Đúng loại lỗi, thiết bị và cổng khi có nhãn cổng | 135/140 | 140/140 |
| Precision bằng chứng | 59,58% | 60,23% |
| Recall bằng chứng | 96,56% | 100% |
| Chuyển tiếp | 3 | 0 |
| Thiếu dự đoán / sai schema cuối | 0 / 0 | 0 / 0 |
| ID bịa / chưa quan sát trong kết luận cuối | 0 / 0 | 0 / 0 |
| Hành động bị evaluator đánh dấu không an toàn | 0 | 0 |

## Bốn incident tạo ra toàn bộ chênh lệch

Mã rút gọn dùng tám ký tự đầu sau tiền tố `inc_`. Có 174 cặp cùng đúng và
6 cặp Hybrid đúng khi A2 sai hoặc chuyển tiếp. Không có cặp giảm điểm RCA.

| Incident | Lượt | A2 | Hybrid |
|---|---|---|---|
| `98024503` | N1 lần 2, 3 và N2 | Nhầm thành sai OSPF cost trên r5 hoặc r1 | Mất liên kết cục bộ trên r1 |
| `e6e65130` | N2 | Chuyển tiếp | Mất liên kết cục bộ trên r2 |
| `46ed91b2` | N1 lần 2 | Chuyển tiếp | ACL chặn lưu lượng trên r2 |
| `8d9a593d` | N1 lần 3 | Chuyển tiếp | Sai OSPF timer trên r1 |

## Tài nguyên và lỗi trước khi sửa

| Chỉ số | A2 phần 6 | A2-Hybrid |
|---|---:|---:|
| Gọi công cụ mạng | 2.115 | 1.953 |
| Công cụ mỗi lượt | 11,75 | 10,85 |
| Phản hồi LLM | 820 | 859 |
| Phản hồi mỗi lượt | 4,56 | 4,77 |
| Token do API ghi nhận | 5.148.455 | 6.080.188 |
| Token mỗi lượt | 28.603 | 33.779 |
| Trung vị thời gian chẩn đoán | 38,00 giây | 60,78 giây |
| Trung bình thời gian chẩn đoán | 40,86 giây | 91,59 giây |
| Lượt cần sửa câu trả lời | 14 | 27 |

Hai đợt chạy ở thời điểm khác nhau. Hybrid dùng tối đa 8 worker. Có 19 lượt Hybrid
kéo dài hơn 150 giây, cao nhất 609,18 giây. Độ trễ quan sát bao gồm thời gian
chờ nhà cung cấp. Không thể quy toàn bộ chênh lệch cho kiến trúc.

Trong 27 lượt Hybrid cần sửa, 24 lượt có lỗi ID trích dẫn, 2 lượt sai kiểu dữ liệu
và 1 lượt vi phạm quy tắc đầu ra khác. Cả 27 đều qua bước sửa. Cơ chế nhắc khi mô
hình chưa hành động không kích hoạt lần nào. Không thể quy mức tăng RCA cho cơ chế
này. Hai biến thể Native và Native-Nudge chỉ được kiểm thử ngoại tuyến.

## Kiểm tra độc lập và giới hạn

- QA dev v5 đạt 36/36, tự kiểm tra Replay N2 đạt 10/10. Bộ pytest đạt 485 bài,
  bỏ qua 2 bài yêu cầu lab Live. Sau khi chạy xong, bài kiểm tra nhật ký riêng cũng đạt.
- [Bài kiểm tra phát lại](../tests/test_hybrid_replay_audit.py) chặn đọc tệp nhãn,
  phát lại 1.953 truy vấn trên đúng ca và mức nhiễu, kiểm tra ID từng truy vấn,
  tập ID của phiên và tính hợp lệ của 180 kết luận. Không phát hiện ID ngoài
  quan sát, truy vấn thất bại hoặc vượt ngân sách. Không lưu khóa hay prompt thô.
- Đầu vào được kiểm tra trước mỗi lần gọi API. Kiểm tra phát lại xác nhận các
  quan sát có thể tái tạo mà không đọc nhãn. Không thể loại trừ mọi tín hiệu
  gián tiếp của dữ liệu tổng hợp hoặc khả năng quá khớp trên 36 ca dev.
- Precision 60,23% cho thấy nhiều bằng chứng chính nằm ngoài nhóm được nhãn yêu cầu.
  Không nên diễn giải RCA 100% thành mọi lập luận và khuyến nghị đều đúng.
- Không trộn Hybrid vào các lượt A2 đã chạy ở phần 7. Nếu đánh giá Hybrid chính
  thức sau này, cần chốt phiên bản riêng và lưu kết quả tách biệt.
